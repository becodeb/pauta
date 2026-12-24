"""Publishing engine and scheduler.

State machine of a post:  scheduled -> publishing -> processing -> published
                                 ^____ retry (backoff) ___|          \\-> failed
                          scheduled -> cancelled

Idempotency: a post is claimed with a single conditional UPDATE (scheduled -> publishing), so the web
thread ("publish now") and the scheduler thread can never both send it. Once the Direct Post request is on
the wire its outcome is recorded with the TikTok publish_id; if the process dies in between, the stale
`publishing` row is *failed* with `unknown_outcome` instead of being retried, because retrying could post
the video twice. Retries are only made when TikTok (or our own preparation) definitely did not accept a post.
"""
import fcntl
import json
import logging
import os
import threading
import time

from . import composer, media as mediamod
from .config import Config
from .tiktok import ReauthRequired, TikTokError

log = logging.getLogger("pauta.publisher")

BACKOFF_MINUTES = (1, 5, 15, 60, 180, 360)
MAX_ATTEMPTS = len(BACKOFF_MINUTES) + 1
STALE_PUBLISHING = 600
STATUS_TIMEOUT = 3 * 3600
RETRYABLE_FAIL = {"internal", "video_pull_failed"}
ACTIVE = ("scheduled", "publishing", "processing")


class Publisher:
    def __init__(self, cfg, db, tiktok, clock=time.time):
        self.cfg, self.db, self.tt, self.clock = cfg, db, tiktok, clock

    # ---------------------------------------------------------------- helpers
    def _backoff(self, attempts):
        return BACKOFF_MINUTES[min(max(attempts, 1), len(BACKOFF_MINUTES)) - 1] * 60

    def _finish(self, post_id, status, reason=None, **cols):
        sets = ["status=?", "fail_reason=?", "updated_at=?"]
        args = [status, reason, int(self.clock())]
        for k, v in cols.items():
            sets.append("%s=?" % k)
            args.append(v)
        args.append(post_id)
        self.db.x("UPDATE posts SET %s WHERE id=?" % ",".join(sets), args)

    def _retry_or_fail(self, post_id, attempts, reason):
        now = int(self.clock())
        if attempts >= MAX_ATTEMPTS:
            self._finish(post_id, "failed", reason)
            log.warning("post failed after retries", extra={"fields": {"post": post_id, "reason": reason}})
            return "failed"
        self._finish(post_id, "scheduled", reason, next_attempt_at=now + self._backoff(attempts))
        log.info("post will retry", extra={"fields": {"post": post_id, "reason": reason, "attempt": attempts}})
        return "retry"

    def media_deletable(self, media_id):
        return not self.db.one("SELECT 1 FROM posts WHERE media_id=? AND status IN ('scheduled','publishing','processing')",
                               (media_id,))

    def delete_media(self, media_id):
        m = self.db.one("SELECT * FROM media WHERE id=?", (media_id,))
        if not m:
            return
        mediamod.delete_file(m["path"])
        self.db.x("UPDATE media SET deleted_at=?, path=NULL WHERE id=?", (int(self.clock()), media_id))

    # ---------------------------------------------------------------- publish
    def process_post(self, post_id):
        """Send one due post to TikTok. Returns the resulting status, or None when it was not claimable."""
        now = int(self.clock())
        claimed = self.db.x(
            "UPDATE posts SET status='publishing', updated_at=?, attempts=attempts+1"
            " WHERE id=? AND status='scheduled' AND next_attempt_at<=?", (now, post_id, now))
        if claimed != 1:
            return None
        post = self.db.one("SELECT * FROM posts WHERE id=?", (post_id,))
        if post["user_id"] in self.cfg.paused_users:
            # Paused account: put it back untouched (consent and settings kept), nothing reaches TikTok.
            self.db.x("UPDATE posts SET status='scheduled', attempts=attempts-1 WHERE id=?", (post_id,))
            return None
        settings = json.loads(post["settings"])
        m = self.db.one("SELECT * FROM media WHERE id=? AND user_id=?", (post["media_id"], post["user_id"]))
        if not m or m["deleted_at"] or not m["path"] or not os.path.exists(m["path"]):
            self._finish(post_id, "failed", "media_missing")
            return "failed"
        sent = False
        try:
            creator = self.tt.creator_info(post["user_id"])
            problems = composer.recheck(settings, creator, m)
            if problems:
                self._finish(post_id, "failed", problems[0])
                return "failed"
            settings["creator_username"] = creator.get("creator_username", "")
            self.db.x("UPDATE posts SET settings=? WHERE id=?", (json.dumps(settings), post_id))
            url = self.cfg.base_url + mediamod.signed_path(self.cfg.secret_key, m["id"], now=self.clock())
            sent = True
            if self.cfg.video_source == "file_upload":
                data = self.tt.upload_post(post["user_id"], composer.post_info(settings), m["path"])
            else:
                data = self.tt.direct_post(post["user_id"], composer.post_info(settings), url)
        except ReauthRequired:
            self._finish(post_id, "failed", "reauth_required")
            return "failed"
        except TikTokError as err:
            if sent and err.ambiguous:
                self._finish(post_id, "failed", "unknown_outcome")
                return "failed"
            if err.transient:
                return self._retry_or_fail(post_id, post["attempts"], err.code)
            self._finish(post_id, "failed", err.code)
            return "failed"
        publish_id = data.get("publish_id")
        if not publish_id:
            self._finish(post_id, "failed", "unknown_outcome")
            return "failed"
        self.db.x("UPDATE posts SET status='processing', publish_id=?, tiktok_status='PROCESSING_DOWNLOAD', sent_at=?,"
                  " fail_reason=NULL, updated_at=? WHERE id=? AND status='publishing'",
                  (publish_id, now, now, post_id))
        log.info("post sent", extra={"fields": {"post": post_id}})
        return "processing"

    # ---------------------------------------------------------------- status
    def poll_post(self, post_id, min_interval=0):
        post = self.db.one("SELECT * FROM posts WHERE id=?", (post_id,))
        if not post or post["status"] != "processing" or not post["publish_id"]:
            return post["status"] if post else None
        now = int(self.clock())
        if post["last_polled_at"] and now - post["last_polled_at"] < min_interval:
            return "processing"
        if post["sent_at"] and now - post["sent_at"] > STATUS_TIMEOUT:
            self._finish(post_id, "failed", "status_timeout")
            return "failed"
        try:
            data = self.tt.post_status(post["user_id"], post["publish_id"])
        except ReauthRequired:
            self._finish(post_id, "failed", "reauth_required")
            return "failed"
        except TikTokError as err:
            if err.transient:
                self.db.x("UPDATE posts SET last_polled_at=? WHERE id=?", (now, post_id))
                return "processing"
            self._finish(post_id, "failed", err.code)
            return "failed"
        status = data.get("status") or "PROCESSING_DOWNLOAD"
        self.db.x("UPDATE posts SET tiktok_status=?, last_polled_at=?, updated_at=? WHERE id=? AND status='processing'",
                  (status, now, now, post_id))
        if status == "PUBLISH_COMPLETE":
            ids = [str(i) for i in (data.get("publicaly_available_post_id") or [])]
            self._finish(post_id, "published", None, published_at=now, post_ids=json.dumps(ids))
            if self.media_deletable(post["media_id"]):
                self.delete_media(post["media_id"])
            return "published"
        if status == "FAILED":
            reason = data.get("fail_reason") or "failed"
            if reason in RETRYABLE_FAIL:
                return self._retry_or_fail(post_id, post["attempts"], reason)
            self._finish(post_id, "failed", reason)
            return "failed"
        return "processing"

    # ---------------------------------------------------------------- housekeeping
    def expire_media(self):
        now = int(self.clock())
        for m in self.db.q("SELECT id FROM media WHERE deleted_at IS NULL AND expires_at<?", (now,)):
            if self.media_deletable(m["id"]):
                # a draft nobody confirmed in time has no video left to post
                self.db.x("UPDATE posts SET status='cancelled', fail_reason='media_expired', updated_at=?"
                          " WHERE media_id=? AND status='draft'", (now, m["id"]))
                self.delete_media(m["id"])
                log.info("media expired", extra={"fields": {"media": m["id"]}})

    def purge_auth(self):
        now = int(self.clock())
        self.db.x("DELETE FROM sessions WHERE expires_at<?", (now,))
        self.db.x("DELETE FROM oauth_states WHERE expires_at<?", (now,))

    def fail_stale(self):
        cutoff = int(self.clock()) - STALE_PUBLISHING
        for p in self.db.q("SELECT id FROM posts WHERE status='publishing' AND updated_at<?", (cutoff,)):
            self._finish(p["id"], "failed", "unknown_outcome")
            log.warning("stale publishing post failed", extra={"fields": {"post": p["id"]}})

    def tick(self):
        """One scheduler pass. Safe to call from any thread; every step is idempotent."""
        now = int(self.clock())
        self.fail_stale()
        paused = sorted(self.cfg.paused_users)
        skip = " AND user_id NOT IN (%s)" % ",".join("?" * len(paused)) if paused else ""
        for p in self.db.q("SELECT id FROM posts WHERE status='scheduled' AND next_attempt_at<=?" + skip +
                           " ORDER BY next_attempt_at LIMIT 25", (now, *paused)):
            try:
                self.process_post(p["id"])
            except Exception:
                log.exception("process_post crashed", extra={"fields": {"post": p["id"]}})
        for p in self.db.q("SELECT id FROM posts WHERE status='processing' LIMIT 50"):
            try:
                self.poll_post(p["id"], min_interval=30)
            except Exception:
                log.exception("poll_post crashed", extra={"fields": {"post": p["id"]}})
        self.expire_media()
        self.purge_auth()


class SchedulerThread(threading.Thread):
    """Runs Publisher.tick() every `interval` seconds. A file lock keeps it to one process per DATA_DIR."""

    def __init__(self, publisher, data_dir, interval=60):
        super().__init__(name="pauta-scheduler", daemon=True)
        self.publisher, self.interval = publisher, interval
        self.stop = threading.Event()
        self.lock_path = os.path.join(data_dir, "scheduler.lock")

    def run(self):
        os.makedirs(os.path.dirname(self.lock_path), exist_ok=True)
        lock = open(self.lock_path, "w")
        waiting = False
        # Keep trying: during a redeploy the old container still holds the lock for a while, and giving up
        # once would leave the new one without a scheduler until the next restart.
        while not self.stop.is_set():
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if not waiting:
                    log.info("another process owns the scheduler lock; retrying every interval")
                    waiting = True
                self.stop.wait(self.interval)
        else:
            return
        log.info("scheduler started")
        while not self.stop.is_set():
            try:
                self.publisher.tick()
            except Exception:
                log.exception("scheduler tick failed")
            self.stop.wait(self.interval)
