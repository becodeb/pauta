"""Post settings validation: the Content Sharing Guidelines rules, enforced server side.

Everything the browser enforces for convenience (disabled buttons, hidden options) is re-checked here,
against creator info fetched from TikTok, because the form can be tampered with.
"""
import datetime as dt
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

MAX_CAPTION = 2200  # UTF-16 code units (Direct Post reference)
PRIVACY = ("PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY")
MIN_LEAD = 120      # seconds between "now" and the earliest scheduled time
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def utf16_len(text):
    return len(text.encode("utf-16-le")) // 2


def valid_tz(name):
    try:
        ZoneInfo(name)
        return name
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def parse_local(value, tz_name):
    """'2026-12-24T18:30' in `tz_name` -> epoch seconds (UTC) or None."""
    tz = valid_tz(tz_name) or "UTC"
    try:
        naive = dt.datetime.fromisoformat(value.strip())
    except (ValueError, AttributeError):
        return None
    if naive.tzinfo is not None:
        return int(naive.timestamp())
    return int(naive.replace(tzinfo=ZoneInfo(tz)).timestamp())


def can_only_self_only(creator):
    opts = creator.get("privacy_level_options") or []
    return bool(opts) and set(opts) == {"SELF_ONLY"}


def validate(form, creator, media, now, tz_name="UTC", latest=None):
    """Returns (settings, mode, scheduled_at, errors).

    `errors` is a list of i18n key suffixes (composer.err.<code>). `mode` is 'now' or 'scheduled'.
    `latest` is the last epoch second a scheduled post may run (media retention).
    """
    errors = []
    caption = _CTRL.sub("", form.get("caption", "")).strip()
    if utf16_len(caption) > MAX_CAPTION:
        errors.append("caption_too_long")

    privacy = form.get("privacy", "")
    if privacy not in (creator.get("privacy_level_options") or []):
        errors.append("privacy_invalid")

    flags = {}
    for field, key in (("allow_comment", "comment_disabled"), ("allow_duet", "duet_disabled"),
                       ("allow_stitch", "stitch_disabled")):
        wanted = form.get(field) == "1"
        if wanted and creator.get(key):
            errors.append("interaction_disabled")
        flags[key.replace("_disabled", "")] = (not wanted) or bool(creator.get(key))

    commercial = form.get("commercial") == "1"
    organic = commercial and form.get("brand_organic") == "1"
    branded = commercial and form.get("brand_content") == "1"
    if commercial and not (organic or branded):
        errors.append("commercial_need")
    if branded and privacy == "SELF_ONLY":
        errors.append("branded_private")

    if form.get("consent") != "1":
        errors.append("consent_required")

    limit = creator.get("max_video_post_duration_sec")
    if limit and media["duration"] and media["duration"] > limit:
        errors.append("too_long")

    action = form.get("action")
    mode, scheduled_at = "now", int(now)
    if action == "schedule":
        mode = "scheduled"
        raw = (form.get("schedule_at") or "").strip()
        if not raw:
            errors.append("schedule_required")
        else:
            ts = parse_local(raw, form.get("tz") or tz_name)
            if ts is None:
                errors.append("schedule_invalid")
            elif ts < now + MIN_LEAD:
                errors.append("schedule_past")
            elif latest is not None and ts > latest:
                errors.append("schedule_too_far")
            else:
                scheduled_at = ts
    elif action != "now":
        errors.append("action_invalid")

    settings = {
        "caption": caption,
        "privacy_level": privacy,
        "disable_comment": flags["comment"],
        "disable_duet": flags["duet"],
        "disable_stitch": flags["stitch"],
        "brand_organic_toggle": bool(organic),
        "brand_content_toggle": bool(branded),
        "is_aigc": form.get("aigc") == "1",
    }
    return settings, mode, scheduled_at, errors


def recheck(settings, creator, media):
    """Run before the actual publish: creator info may have changed since the post was composed."""
    errors = []
    if settings["privacy_level"] not in (creator.get("privacy_level_options") or []):
        errors.append("privacy_invalid")
    if settings["brand_content_toggle"] and settings["privacy_level"] == "SELF_ONLY":
        errors.append("branded_private")
    limit = creator.get("max_video_post_duration_sec")
    if limit and media["duration"] and media["duration"] > limit:
        errors.append("too_long")
    return errors


def post_info(settings, cover_ms=0):
    """Direct Post `post_info` object, exactly the settings the user saw and consented to."""
    info = {
        "title": settings["caption"],
        "privacy_level": settings["privacy_level"],
        "disable_comment": settings["disable_comment"],
        "disable_duet": settings["disable_duet"],
        "disable_stitch": settings["disable_stitch"],
        "brand_content_toggle": settings["brand_content_toggle"],
        "brand_organic_toggle": settings["brand_organic_toggle"],
        "is_aigc": settings["is_aigc"],
    }
    if cover_ms:
        info["video_cover_timestamp_ms"] = int(cover_ms)
    return info
