"""SQLite access: one connection per thread, WAL, explicit epoch-second (UTC) timestamps."""
import os
import sqlite3
import threading

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  open_id TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL DEFAULT '',
  avatar_url TEXT NOT NULL DEFAULT '',
  access_token TEXT,
  refresh_token TEXT,
  access_expires_at INTEGER NOT NULL DEFAULT 0,
  refresh_expires_at INTEGER NOT NULL DEFAULT 0,
  scope TEXT NOT NULL DEFAULT '',
  needs_reauth INTEGER NOT NULL DEFAULT 0,
  tz TEXT NOT NULL DEFAULT 'UTC',
  created_at INTEGER NOT NULL,
  last_login_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  csrf TEXT NOT NULL,
  flash TEXT,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS oauth_states(
  state_hash TEXT PRIMARY KEY,
  expires_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS media(
  id TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  filename TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL,
  duration REAL,
  source TEXT NOT NULL,
  path TEXT,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  deleted_at INTEGER
);
CREATE INDEX IF NOT EXISTS media_user ON media(user_id);
CREATE TABLE IF NOT EXISTS posts(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  media_id TEXT NOT NULL REFERENCES media(id),
  status TEXT NOT NULL,
  mode TEXT NOT NULL,
  settings TEXT NOT NULL,
  tz TEXT NOT NULL DEFAULT 'UTC',
  scheduled_at INTEGER NOT NULL,
  next_attempt_at INTEGER NOT NULL,
  attempts INTEGER NOT NULL DEFAULT 0,
  consent_at INTEGER NOT NULL,          -- 0 while the post is a draft nobody confirmed yet
  consent_version TEXT NOT NULL,
  source TEXT NOT NULL DEFAULT 'web',   -- 'web' or 'api' (who created the row)
  publish_id TEXT,
  tiktok_status TEXT,
  fail_reason TEXT,
  post_ids TEXT,
  sent_at INTEGER,
  last_polled_at INTEGER,
  published_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS posts_due ON posts(status, next_attempt_at);
CREATE INDEX IF NOT EXISTS posts_user ON posts(user_id);
CREATE TABLE IF NOT EXISTS api_tokens(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  token_hash TEXT NOT NULL UNIQUE,
  prefix TEXT NOT NULL,
  name TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  last_used_at INTEGER
);
CREATE INDEX IF NOT EXISTS api_tokens_user ON api_tokens(user_id);
"""


class DB:
    def __init__(self, path):
        self.path = path
        self.local = threading.local()
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self.conn().executescript(SCHEMA)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    def conn(self):
        c = getattr(self.local, "c", None)
        if c is None:
            c = sqlite3.connect(self.path, isolation_level=None, timeout=10)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA busy_timeout=10000")
            self.local.c = c
        return c

    def close(self):
        c = getattr(self.local, "c", None)
        if c is not None:
            c.close()
            self.local.c = None

    def q(self, sql, args=()):
        return self.conn().execute(sql, args).fetchall()

    def one(self, sql, args=()):
        return self.conn().execute(sql, args).fetchone()

    def x(self, sql, args=()):
        """Execute a write; returns the number of affected rows."""
        return self.conn().execute(sql, args).rowcount

    def insert(self, sql, args=()):
        return self.conn().execute(sql, args).lastrowid

    def tx(self):
        return _Tx(self.conn())


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
