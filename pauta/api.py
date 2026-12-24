"""Personal-token JSON API.

Deliberate rule: a token can only *prepare* work. It creates drafts (importing the video by URL), lists the
user's own drafts and posts, and deletes their own drafts. It can never confirm, schedule or publish: TikTok
requires the creator's consent in the posting UX, so that step exists only in the web composer, behind a
browser session and CSRF token. The three "action" routes below answer 403 on purpose, so a client that
tries gets an explicit explanation instead of a 404.
"""
import json
import logging
import os

from flask import g, jsonify, request

from . import drafts, media as mediamod

log = logging.getLogger("pauta.api")

IMPORT_STATUS = {"too_large": 413, "url_unreachable": 502}


def serialize(p, base_url):
    s = json.loads(p["settings"])
    out = {
        "id": p["id"], "status": p["status"], "source": p["source"], "caption": s.get("caption", ""),
        "video": {"id": p["media_id"], "filename": p["filename"]},
        "created_at": p["created_at"], "updated_at": p["updated_at"], "fail_reason": p["fail_reason"],
    }
    if p["status"] == "draft":
        out.update(suggested_privacy=s.get("suggested_privacy") or None, schedule_at=s.get("schedule_at") or None,
                   tz=s.get("tz"), review_url="%s/drafts#draft-%d" % (base_url, p["id"]))
    else:
        out.update(privacy=s.get("privacy_level"), scheduled_at=p["scheduled_at"], tiktok_status=p["tiktok_status"],
                   consent_at=p["consent_at"] or None)
    return out


def register(app, ctx, add_media):
    db, cfg, clock = ctx.db, ctx.cfg, ctx.clock

    def fail(status, code, message=""):
        return jsonify(error=code, message=message or code), status

    @app.before_request
    def api_auth():
        if not request.path.startswith("/api/"):
            return None
        g.api_user = None
        header = request.headers.get("Authorization", "")
        if header[:7].lower() == "bearer ":
            g.api_user = drafts.lookup_token(db, header[7:].strip(), int(clock()))
        if not g.api_user:
            resp = jsonify(error="unauthorized", message="Missing or invalid API token.")
            resp.status_code = 401
            resp.headers["WWW-Authenticate"] = 'Bearer realm="pauta"'
            return resp
        return None

    def own_row(post_id):
        return db.one("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id"
                      " WHERE p.id=? AND p.user_id=?", (post_id, g.api_user["id"]))

    @app.post("/api/v1/drafts")
    def api_create_draft():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return fail(400, "invalid_json", "Send a JSON object.")
        uid, now = g.api_user["id"], int(clock())
        url = data.get("video_url")
        if not isinstance(url, str) or not url:
            return fail(400, "video_url_required", "video_url must be an https URL.")
        settings, when, errors = drafts.parse(data, now)
        if errors:
            return jsonify(error="invalid_fields", fields=errors, message="Some fields are invalid."), 400
        if drafts.count_open(db, uid) >= drafts.MAX_OPEN_DRAFTS:
            return fail(409, "too_many_drafts", "Confirm or delete some drafts first.")
        used = db.one("SELECT COUNT(*) AS n FROM media WHERE user_id=? AND deleted_at IS NULL", (uid,))["n"]
        limit = cfg.video_limit(uid)
        if limit is not None and used >= limit:
            return fail(409, "media_limit", "The account already stores the maximum number of videos.")
        if cfg.disk_low():
            return fail(507, "disk_low", "The server is low on disk space; try again later.")
        mid = mediamod.new_id()
        try:
            path, mime, size, name = mediamod.import_from_url(cfg, uid, mid, url, fetcher=ctx.fetcher)
        except mediamod.MediaError as err:
            return fail(IMPORT_STATUS.get(err.code, 422), "media_" + err.code, "Could not import the video.")
        try:
            add_media(uid, mid, path, mime, size, name, "api")
            post_id = drafts.create(db, uid, mid, settings, when, now)
        except Exception:
            mediamod.delete_file(path)
            db.x("DELETE FROM media WHERE id=?", (mid,))
            raise
        log.info("draft created", extra={"fields": {"post": post_id, "user": uid, "via": "api"}})
        return jsonify(serialize(own_row(post_id), cfg.base_url)), 201

    @app.get("/api/v1/drafts")
    def api_list_drafts():
        rows = db.q("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id"
                    " WHERE p.user_id=? AND p.status='draft' ORDER BY p.id", (g.api_user["id"],))
        return jsonify(drafts=[serialize(r, cfg.base_url) for r in rows])

    @app.get("/api/v1/posts")
    def api_list_posts():
        status = request.args.get("status")
        try:
            limit = max(1, min(100, int(request.args.get("limit", 50))))
        except ValueError:
            return fail(400, "invalid_limit")
        sql = ("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id WHERE p.user_id=?")
        args = [g.api_user["id"]]
        if status:
            sql += " AND p.status=?"
            args.append(status)
        rows = db.q(sql + " ORDER BY p.id DESC LIMIT ?", args + [limit])
        return jsonify(posts=[serialize(r, cfg.base_url) for r in rows])

    @app.get("/api/v1/posts/<int:post_id>")
    def api_get_post(post_id):
        p = own_row(post_id)
        if not p:
            return fail(404, "not_found")
        return jsonify(serialize(p, cfg.base_url))

    @app.delete("/api/v1/drafts/<int:post_id>")
    def api_delete_draft(post_id):
        p = own_row(post_id)
        if not p:
            return fail(404, "not_found")
        if p["status"] != "draft":
            return fail(409, "not_a_draft", "Only drafts can be deleted through the API.")
        drafts.discard(db, g.api_user["id"], post_id, int(clock()))
        return jsonify(deleted=True)

    @app.route("/api/v1/drafts/<int:post_id>/<any(confirm,schedule,publish):action>", methods=["POST", "PUT", "PATCH"])
    @app.route("/api/v1/posts/<int:post_id>/<any(confirm,schedule,publish):action>", methods=["POST", "PUT", "PATCH"])
    def api_forbidden(post_id, action):
        return fail(403, "consent_required",
                    "Confirming, scheduling and publishing need the creator's consent in the Pauta web composer; "
                    "the API can only create drafts.")
