"""One process, several threads: the scheduler thread and uploads share the process and the SQLite file.

Do not raise `workers`: a file lock under DATA_DIR already keeps the scheduler to a single process, but the
in-process token-refresh lock assumes one process.
"""
import os

bind = "0.0.0.0:%s" % (os.environ.get("PORT") or "8080")
workers = 1
worker_class = "gthread"
threads = 8
timeout = 600           # large uploads / imports run inside a request
graceful_timeout = 30
accesslog = "-"
access_log_format = '{"ts":"%(t)s","method":"%(m)s","path":"%(U)s","status":%(s)s,"ms":%(L)s}'  # %(U)s: no query string
errorlog = "-"
