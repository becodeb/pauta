"""Structured (JSON lines) logging. Callers pass context via `extra={"fields": {...}}`; never tokens."""
import json
import logging
import sys
import time

_SENSITIVE_SUFFIX = ("token", "secret", "password", "authorization", "cookie", "sig")


class JsonFormatter(logging.Formatter):
    def format(self, record):
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(record.created)),
               "level": record.levelname.lower(), "logger": record.name, "msg": record.getMessage()}
        for k, v in (getattr(record, "fields", None) or {}).items():
            out[k] = "[redacted]" if k.lower().endswith(_SENSITIVE_SUFFIX) else v
        if record.exc_info:
            out["exc"] = record.exc_info[0].__name__  # type only: messages can echo request data
        return json.dumps(out, ensure_ascii=False)


def setup(level="INFO"):
    root = logging.getLogger()
    if any(getattr(h, "_pauta", False) for h in root.handlers):
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(JsonFormatter())
    handler._pauta = True
    root.addHandler(handler)
    root.setLevel(level)
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
