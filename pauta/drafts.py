"""Drafts: posts prepared for a person (usually through the API) that nobody has confirmed yet.

A draft carries a caption, *suggestions* and a proposed time. It has no consent (`consent_at` = 0) and its
status is `draft`, which the scheduler never selects. Only the creator, in the composer card of the
"Pendientes de confirmar" page, can turn it into a `scheduled` post (see web.py `confirm_draft`).
"""
import datetime as dt
import hashlib
import json
import secrets
from zoneinfo import ZoneInfo

from . import composer, media as mediamod

MAX_OPEN_DRAFTS = 50
MAX_TOKENS = 10
TOKEN_PREFIX = "pauta_"
OPEN_STATUSES = ("scheduled", "publishing", "processing")


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def _flag(data, key, errors):
    value = data.get(key, False)
    if value is None:
        return False
    if not isinstance(value, bool):
        errors.append(key + "_invalid")
        return False
    return value


def parse(data, now):
    """Validate the JSON body of a draft. Returns (draft_settings, scheduled_at, errors)."""
    errors = []
    caption = data.get("caption", "")
    if not isinstance(caption, str):
        errors.append("caption_invalid")
        caption = ""
    caption = composer._CTRL.sub("", caption).strip()
    if composer.utf16_len(caption) > composer.MAX_CAPTION:
        errors.append("caption_too_long")
    privacy = data.get("suggested_privacy")
    if privacy in ("", None):
        privacy = ""
    elif privacy not in composer.PRIVACY:
        errors.append("suggested_privacy_invalid")
        privacy = ""
    tz = data.get("tz") or "UTC"
    if not isinstance(tz, str) or not composer.valid_tz(tz):
        errors.append("tz_invalid")
        tz = "UTC"
    settings = {
        "caption": caption,
        "suggested_privacy": privacy,
        "allow_comment": _flag(data, "allow_comment", errors),
        "allow_duet": _flag(data, "allow_duet", errors),
        "allow_stitch": _flag(data, "allow_stitch", errors),
        "commercial": _flag(data, "commercial", errors),
        "brand_organic": _flag(data, "brand_organic", errors),
        "brand_content": _flag(data, "brand_content", errors),
        "aigc": _flag(data, "aigc", errors),
        "schedule_at": "",
        "tz": tz,
    }
    when = 0
    raw = data.get("schedule_at")
    if raw not in (None, ""):
        ts = composer.parse_local(raw, tz) if isinstance(raw, str) else None
        if ts is None:
            errors.append("schedule_at_invalid")
        else:
            when = ts
            settings["schedule_at"] = dt.datetime.fromtimestamp(ts, ZoneInfo(tz)).strftime("%Y-%m-%dT%H:%M")
    return settings, when, errors


def create(db, user_id, media_id, settings, when, now, source="api"):
    return db.insert(
        "INSERT INTO posts(user_id,media_id,status,mode,settings,tz,scheduled_at,next_attempt_at,consent_at,"
        "consent_version,source,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (user_id, media_id, "draft", "scheduled", json.dumps(settings), settings["tz"], when, when, 0, "", source,
         now, now))


def count_open(db, user_id):
    return db.one("SELECT COUNT(*) AS n FROM posts WHERE user_id=? AND status='draft'", (user_id,))["n"]


def discard(db, user_id, post_id, now):
    """Delete a draft the user owns, and its media when nothing else uses it. True when a draft was removed."""
    p = db.one("SELECT media_id FROM posts WHERE id=? AND user_id=? AND status='draft'", (post_id, user_id))
    if not p:
        return False
    if db.x("DELETE FROM posts WHERE id=? AND user_id=? AND status='draft'", (post_id, user_id)) != 1:
        return False
    if not db.one("SELECT 1 FROM posts WHERE media_id=?", (p["media_id"],)):
        m = db.one("SELECT path FROM media WHERE id=? AND user_id=?", (p["media_id"], user_id))
        if m:
            mediamod.delete_file(m["path"])
            db.x("DELETE FROM media WHERE id=?", (p["media_id"],))
    return True


# ---------------------------------------------------------------- API tokens
def create_token(db, user_id, name, now):
    """Returns the raw token, which exists nowhere else: only its SHA-256 is stored."""
    raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
    db.x("INSERT INTO api_tokens(user_id,token_hash,prefix,name,created_at) VALUES(?,?,?,?,?)",
         (user_id, sha(raw), raw[:10], name, now))
    return raw


def lookup_token(db, raw, now):
    if not raw or not raw.startswith(TOKEN_PREFIX) or len(raw) > 200:
        return None
    row = db.one("SELECT t.id AS token_id, u.* FROM api_tokens t JOIN users u ON u.id=t.user_id WHERE t.token_hash=?",
                 (sha(raw),))
    if row:
        db.x("UPDATE api_tokens SET last_used_at=? WHERE id=?", (now, row["token_id"]))
    return row
