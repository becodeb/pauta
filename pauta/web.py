"""Flask application: routes, sessions, CSRF, security headers."""
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import shutil
import time
import urllib.parse
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from flask import (Flask, Response, abort, g, jsonify, make_response, redirect, render_template, request,
                   send_file)
from markupsafe import Markup, escape

from . import api as apimod, composer, drafts as draftmod, i18n, logs, media as mediamod
from .config import CONSENT_VERSION, Config
from .db import DB
from .publisher import ACTIVE, Publisher, SchedulerThread
from .tiktok import Http, ReauthRequired, TikTok, TikTokError

log = logging.getLogger("pauta.web")

SESSION_COOKIE = "pauta_sid"
STATE_COOKIE = "pauta_oauth"
LANG_COOKIE = "pauta_lang"
TZ_COOKIE = "pauta_tz"
SESSION_TTL = 7 * 24 * 3600
STATE_TTL = 600
MUSIC_URL = "https://www.tiktok.com/legal/page/global/music-usage-confirmation/en"
BRANDED_URL = "https://www.tiktok.com/legal/page/global/bc-policy/en"
REQUIRED_SCOPES = {"user.info.basic", "video.publish"}
UPLOAD_EXTRA = 4 * 1024 * 1024  # multipart overhead on top of the media cap
VERIFY_RE = re.compile(r"^tiktok[A-Za-z0-9._-]{1,120}\.txt$")


def sha(value):
    return hashlib.sha256(value.encode()).hexdigest()


def safe_next(value):
    if value and value.startswith("/") and not value.startswith("//") and "\\" not in value:
        return value
    return "/"


def create_app(cfg=None, http=None, fetcher=None, clock=time.time):
    cfg = cfg or Config.from_env()
    logs.setup()
    cfg.ensure_secret()
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = cfg.media_max_bytes + UPLOAD_EXTRA
    db = DB(cfg.db_path)
    tt = TikTok(cfg, http or Http(), db, clock)
    pub = Publisher(cfg, db, tt, clock)
    app.pauta = SimpleNamespace(cfg=cfg, db=db, tiktok=tt, publisher=pub, clock=clock, scheduler=None, fetcher=fetcher)
    os.makedirs(cfg.media_dir, mode=0o700, exist_ok=True)
    if cfg.run_scheduler:
        app.pauta.scheduler = SchedulerThread(pub, cfg.data_dir)
        app.pauta.scheduler.start()

    # ------------------------------------------------------------------ request plumbing
    @app.before_request
    def load_session():
        g.t0 = time.monotonic()
        g.user = g.sess = None
        g.lang = i18n.pick_language(request.cookies.get(LANG_COOKIE), request.headers.get("Accept-Language"))
        token = request.cookies.get(SESSION_COOKIE)
        if token:
            row = db.one("SELECT s.csrf, s.flash, s.token_hash, u.* FROM sessions s JOIN users u ON u.id=s.user_id"
                         " WHERE s.token_hash=? AND s.expires_at>?", (sha(token), int(clock())))
            if row:
                g.sess = row
                g.user = row
        tz = request.cookies.get(TZ_COOKIE) or (g.user["tz"] if g.user else "") or "UTC"
        g.tz = composer.valid_tz(tz) or "UTC"

    @app.before_request
    def csrf_protect():
        if request.method not in ("POST", "PUT", "PATCH", "DELETE") or request.path.startswith("/api/"):
            return None  # /api/ is bearer-token only: browser cookies are never read there, so there is nothing to forge
        origin = request.headers.get("Origin")
        if origin and origin not in (cfg.base_url, request.host_url.rstrip("/")):
            abort(403)
        sent = request.form.get("csrf", "")
        if not g.sess or not hmac.compare_digest(sent, g.sess["csrf"]):
            abort(403)
        return None

    @app.after_request
    def headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        resp.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' https: data:; media-src 'self' blob:; style-src 'self'; "
            "script-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
        if cfg.secure_cookies:
            resp.headers.setdefault("Strict-Transport-Security", "max-age=15552000")
        if resp.mimetype == "text/html":
            resp.headers["Cache-Control"] = "no-store"
        path = request.path
        if path != "/healthz" and not path.startswith("/static/"):
            log.info("request", extra={"fields": {
                "method": request.method, "path": path if not path.startswith("/m/") else "/m/<signed>",
                "status": resp.status_code, "ms": int((time.monotonic() - g.t0) * 1000) if "t0" in g else 0,
                "user": g.user["id"] if getattr(g, "user", None) else None}})
        return resp

    def cookie_kw(max_age, http_only=True):
        return dict(max_age=max_age, httponly=http_only, secure=cfg.secure_cookies, samesite="Lax", path="/")

    # ------------------------------------------------------------------ template helpers
    def t(key, **kw):
        return i18n.translate(g.lang, key, **kw)

    def th(key, **kw):
        safe = {k: escape(v) for k, v in kw.items()}
        return Markup(i18n.translate(g.lang, key, **safe))

    def fmt_ts(ts, tz=None):
        if not ts:
            return ""
        zone = ZoneInfo(tz or g.tz)
        return datetime.fromtimestamp(ts, zone).strftime("%Y-%m-%d %H:%M")

    def short_ts(ts, tz, with_zone=False):
        d = datetime.fromtimestamp(ts, ZoneInfo(tz))
        day = i18n.translate(g.lang, "approve.day." + str(d.weekday()))
        return d.strftime(day + " %d/%m %H:%M") + (" (" + tz + ")" if with_zone else "")

    def reason_text(code):
        key = "err." + str(code)
        text = i18n.translate(g.lang, key)
        return i18n.translate(g.lang, "err.generic", reason=code) if text == key else text

    def has_key(key):
        return key in i18n.ES

    static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    asset_versions = {}

    def asset(name):
        """/static/<name>?v=<content hash>: browsers keep static files for hours, so a changed file
        needs a new URL to reach phones that already loaded the old one."""
        if name not in asset_versions:
            try:
                with open(os.path.join(static_dir, name), "rb") as f:
                    asset_versions[name] = hashlib.sha256(f.read()).hexdigest()[:10]
            except OSError:
                asset_versions[name] = "0"
        return "/static/%s?v=%s" % (name, asset_versions[name])

    @app.context_processor
    def inject():
        flash = None
        if g.get("sess") is not None and g.sess["flash"]:
            flash = json.loads(g.sess["flash"])
            db.x("UPDATE sessions SET flash=NULL WHERE token_hash=?", (g.sess["token_hash"],))
        pending = 0
        if g.user:
            pending = draftmod.count_open(db, g.user["id"])
        return dict(pending=pending, t=t, th=th, lang=g.lang, user=g.user, csrf=g.sess["csrf"] if g.sess else "", fmt_ts=fmt_ts,
                    tz=g.tz, cfg=cfg, flash=flash, reason_text=reason_text, other_lang="en" if g.lang == "es" else "es",
                    tz_label=Markup('<span data-tz-label>%s</span>' % escape(g.tz)), music_url=MUSIC_URL, branded_url=BRANDED_URL, json=json, has_key=has_key, asset=asset)

    def flash(kind, key, **args):
        if g.sess:
            db.x("UPDATE sessions SET flash=? WHERE token_hash=?",
                 (json.dumps({"kind": kind, "key": key, "args": args}), g.sess["token_hash"]))

    def login_required(fn):
        def wrapper(*a, **kw):
            if not g.user:
                return redirect("/", 303)
            return fn(*a, **kw)
        wrapper.__name__ = fn.__name__
        return wrapper

    def page(template, status=200, **ctx):
        return make_response(render_template(template, **ctx), status)

    def error_page(status, key):
        return page("error.html", status, status_code=status, message_key=key)

    def api_error(status, code):
        return jsonify(error=code, message=code), status

    @app.errorhandler(403)
    def e403(_):
        return error_page(403, "err.csrf")

    @app.errorhandler(404)
    def e404(_):
        return api_error(404, "not_found") if request.path.startswith("/api/") else error_page(404, "err.404")

    @app.errorhandler(405)
    def e405(err):
        return api_error(405, "method_not_allowed") if request.path.startswith("/api/") else err

    @app.errorhandler(413)
    def e413(_):
        return api_error(413, "too_large") if request.path.startswith("/api/") else error_page(413, "err.413")

    @app.errorhandler(500)
    def e500(_):
        return api_error(500, "server_error") if request.path.startswith("/api/") else error_page(500, "err.500")

    # ------------------------------------------------------------------ public pages
    @app.get("/")
    def landing():
        if g.user:
            return redirect("/dashboard")
        err = request.args.get("e", "")
        return page("landing.html", err_key=err if err.startswith("login.") and has_key(err) else None)

    @app.get("/terms")
    def terms():
        return page("legal.html", doc="terms")

    @app.get("/privacy")
    def privacy():
        return page("legal.html", doc="privacy")

    @app.get("/terminos")
    def terminos():
        return redirect("/terms", 301)

    @app.get("/privacidad")
    def privacidad():
        return redirect("/privacy", 301)

    @app.get("/healthz")
    def healthz():
        try:
            db.one("SELECT 1")
        except Exception:
            return Response("db error", 503, mimetype="text/plain")
        return Response("ok", mimetype="text/plain")

    @app.get("/lang/<code>")
    def set_lang(code):
        resp = redirect(safe_next(request.args.get("next")), 303)
        if code in i18n.LANGS:
            resp.set_cookie(LANG_COOKIE, code, **cookie_kw(365 * 24 * 3600, http_only=False))
        return resp

    @app.get("/<name>")
    def verification_file(name):
        """TikTok URL-prefix/domain verification files dropped into $DATA_DIR/verify/."""
        if not VERIFY_RE.match(name):
            abort(404)
        path = os.path.join(cfg.data_dir, "verify", name)
        if not os.path.isfile(path):
            abort(404)
        return send_file(path, mimetype="text/plain")

    # ------------------------------------------------------------------ login
    @app.get("/login")
    def login():
        if not cfg.client_key or not cfg.client_secret:
            return redirect("/?e=login.notconfigured", 303)
        state = secrets.token_urlsafe(24)
        now = int(clock())
        db.x("INSERT INTO oauth_states(state_hash, expires_at) VALUES(?,?)", (sha(state), now + STATE_TTL))
        resp = redirect(tt.authorize_url(state), 302)
        resp.set_cookie(STATE_COOKIE, state, **cookie_kw(STATE_TTL))
        return resp

    def login_fail(key):
        resp = redirect("/?e=" + key, 303)
        resp.delete_cookie(STATE_COOKIE, path="/")
        return resp

    @app.get("/callback")
    def callback():
        state = request.args.get("state", "")
        cookie_state = request.cookies.get(STATE_COOKIE, "")
        valid = bool(state) and bool(cookie_state) and hmac.compare_digest(state, cookie_state)
        consumed = valid and db.x("DELETE FROM oauth_states WHERE state_hash=? AND expires_at>=?",
                                  (sha(state), int(clock()))) == 1
        if not consumed:
            return login_fail("login.state")
        code = request.args.get("code", "")
        if request.args.get("error") or not code:
            return login_fail("login.cancelled")
        try:
            tok = tt.exchange_code(code)
            granted = set((tok.get("scope") or "").split(","))
            if not REQUIRED_SCOPES <= granted:
                return login_fail("login.scope")
            info = {}
            try:
                info = tt.user_info(tok["access_token"])
            except TikTokError:
                pass
        except TikTokError as err:
            log.warning("login failed", extra={"fields": {"tt_error": err.code}})
            return login_fail("login.failed")
        open_id = tok.get("open_id") or info.get("open_id")
        if not open_id:
            return login_fail("login.failed")
        now = int(clock())
        db.x("INSERT INTO users(open_id, display_name, avatar_url, created_at, last_login_at) VALUES(?,?,?,?,?)"
             " ON CONFLICT(open_id) DO UPDATE SET display_name=CASE WHEN excluded.display_name<>''"
             " THEN excluded.display_name ELSE display_name END, avatar_url=CASE WHEN excluded.avatar_url<>''"
             " THEN excluded.avatar_url ELSE avatar_url END, last_login_at=excluded.last_login_at",
             (open_id, info.get("display_name") or "", info.get("avatar_url") or "", now, now))
        user = db.one("SELECT id FROM users WHERE open_id=?", (open_id,))
        tt.store_tokens(user["id"], tok)
        token = secrets.token_urlsafe(32)
        db.x("INSERT INTO sessions(token_hash, user_id, csrf, created_at, expires_at) VALUES(?,?,?,?,?)",
             (sha(token), user["id"], secrets.token_urlsafe(24), now, now + SESSION_TTL))
        log.info("login", extra={"fields": {"user": user["id"]}})
        resp = redirect("/dashboard", 303)
        resp.set_cookie(SESSION_COOKIE, token, **cookie_kw(SESSION_TTL))
        resp.delete_cookie(STATE_COOKIE, path="/")
        return resp

    @app.post("/logout")
    @login_required
    def logout():
        db.x("DELETE FROM sessions WHERE token_hash=?", (g.sess["token_hash"],))
        resp = redirect("/", 303)
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    # ------------------------------------------------------------------ dashboard & media
    def own_media(media_id):
        m = db.one("SELECT * FROM media WHERE id=? AND user_id=? AND deleted_at IS NULL", (media_id, g.user["id"]))
        if not m:
            abort(404)
        return m

    def own_post(post_id):
        p = db.one("SELECT p.*, m.filename, m.duration FROM posts p JOIN media m ON m.id=p.media_id"
                   " WHERE p.id=? AND p.user_id=?", (post_id, g.user["id"]))
        if not p:
            abort(404)
        return p

    def has_draft(media_id):
        return db.one("SELECT id FROM posts WHERE media_id=? AND status='draft'", (media_id,))

    def active_post(media_id):
        return db.one("SELECT id FROM posts WHERE media_id=? AND status IN ('scheduled','publishing','processing')",
                      (media_id,))

    @app.get("/dashboard")
    @login_required
    def dashboard():
        uid = g.user["id"]
        videos = db.q("SELECT * FROM media WHERE user_id=? AND deleted_at IS NULL AND id NOT IN"
                      " (SELECT media_id FROM posts WHERE status IN ('draft','scheduled','publishing','processing'))"
                      " ORDER BY created_at DESC", (uid,))
        upcoming = db.q("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id WHERE p.user_id=?"
                        " AND p.status IN ('scheduled','publishing','processing') ORDER BY p.scheduled_at", (uid,))
        history = db.q("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id WHERE p.user_id=?"
                       " AND p.status IN ('published','failed','cancelled') ORDER BY p.updated_at DESC LIMIT 50", (uid,))
        count = db.one("SELECT COUNT(*) AS n FROM media WHERE user_id=? AND deleted_at IS NULL", (uid,))["n"]
        return page("dashboard.html", videos=videos, upcoming=upcoming, history=history,
                    at_limit=cfg.video_limit(uid) is not None and count >= cfg.video_limit(uid), mb=cfg.media_max_mb)

    def add_media(user_id, media_id, path, mime, size, filename, source):
        now = int(clock())
        duration = mediamod.mp4_duration(path) if mime in ("video/mp4", "video/quicktime") else None
        db.x("INSERT INTO media(id,user_id,filename,mime,size,duration,source,path,created_at,expires_at)"
             " VALUES(?,?,?,?,?,?,?,?,?,?)",
             (media_id, user_id, filename, mime, size, duration, source, path, now, now + cfg.media_ttl_days * 86400))

    def media_slot_available():
        n = db.one("SELECT COUNT(*) AS n FROM media WHERE user_id=? AND deleted_at IS NULL", (g.user["id"],))["n"]
        limit = cfg.video_limit(g.user["id"])
        return (limit is None or n < limit) and not cfg.disk_low()

    @app.post("/videos/upload")
    @login_required
    def upload():
        if not media_slot_available():
            flash("bad", "media.err.limit")
            return redirect("/dashboard", 303)
        f = request.files.get("video")
        if not f or not f.filename:
            flash("bad", "media.err.no_file")
            return redirect("/dashboard", 303)
        mid = mediamod.new_id()
        try:
            path, mime, size = mediamod.save_stream(cfg, g.user["id"], mid, f.stream, cfg.media_max_bytes)
        except mediamod.MediaError as err:
            flash("bad", "media.err." + err.code)
            return redirect("/dashboard", 303)
        add_media(g.user["id"], mid, path, mime, size, os.path.basename(f.filename)[:120], "upload")
        flash("ok", "media.uploaded")
        return redirect("/videos/" + mid, 303)

    @app.post("/videos/import")
    @login_required
    def import_url():
        if not media_slot_available():
            flash("bad", "media.err.limit")
            return redirect("/dashboard", 303)
        mid = mediamod.new_id()
        try:
            path, mime, size, name = mediamod.import_from_url(cfg, g.user["id"], mid, request.form.get("url", ""),
                                                              fetcher=fetcher)
        except mediamod.MediaError as err:
            flash("bad", "media.err." + err.code)
            return redirect("/dashboard", 303)
        add_media(g.user["id"], mid, path, mime, size, name, "url")
        flash("ok", "media.uploaded")
        return redirect("/videos/" + mid, 303)

    @app.get("/videos/<media_id>/preview")
    @login_required
    def preview(media_id):
        m = own_media(media_id)
        if not m["path"] or not os.path.exists(m["path"]):
            abort(404)
        resp = send_file(m["path"], mimetype=m["mime"], conditional=True)
        resp.headers["Cache-Control"] = "private, no-store"
        return resp

    @app.post("/videos/<media_id>/delete")
    @login_required
    def delete_video(media_id):
        m = own_media(media_id)
        if active_post(media_id):
            flash("bad", "media.busy")
            return redirect("/dashboard", 303)
        db.x("DELETE FROM posts WHERE media_id=? AND user_id=? AND status='draft'", (media_id, g.user["id"]))
        mediamod.delete_file(m["path"])
        if db.one("SELECT 1 FROM posts WHERE media_id=?", (media_id,)):
            db.x("UPDATE media SET deleted_at=?, path=NULL WHERE id=?", (int(clock()), media_id))
        else:
            db.x("DELETE FROM media WHERE id=?", (media_id,))
        flash("ok", "media.deleted")
        return redirect("/dashboard", 303)

    @app.get("/m/<media_id>/<int:expiry>/<sig>.mp4")
    def signed_media(media_id, expiry, sig):
        if not mediamod.verify_signed(cfg.secret_key, media_id, expiry, sig, now=clock()):
            abort(404)
        m = db.one("SELECT * FROM media WHERE id=? AND deleted_at IS NULL", (media_id,))
        if not m or not m["path"] or not os.path.exists(m["path"]):
            abort(404)
        resp = send_file(m["path"], mimetype=m["mime"], conditional=True)
        resp.headers["Cache-Control"] = "private, no-store"
        resp.headers["X-Robots-Tag"] = "noindex"
        return resp

    # ------------------------------------------------------------------ composer
    def composer_context(m, form=None, errors=()):
        ctx = dict(media=m, form=form or {}, errors=list(errors), creator=None, cant_post=None, busy=None,
                   reconnect=False, latest=m["expires_at"] - 3600, max_caption=composer.MAX_CAPTION)
        busy = active_post(m["id"])
        if busy:
            ctx["busy"] = busy["id"]
            return ctx
        try:
            ctx["creator"] = tt.creator_info(g.user["id"])
        except ReauthRequired:
            ctx["reconnect"] = True
        except TikTokError as err:
            ctx["cant_post"] = err.code
        return ctx

    def composer_page(m, form=None, errors=(), status=200):
        ctx = composer_context(m, form, errors)
        creator = ctx["creator"]
        ctx["self_only"] = bool(creator) and composer.can_only_self_only(creator)
        return page("composer.html", status, **ctx)

    @app.get("/videos/<media_id>")
    @login_required
    def compose(media_id):
        m = own_media(media_id)
        if has_draft(media_id):
            return redirect("/drafts#draft-%d" % has_draft(media_id)["id"], 303)
        return composer_page(m)

    @app.post("/videos/<media_id>/post")
    @login_required
    def create_post(media_id):
        m = own_media(media_id)
        if has_draft(media_id):
            return redirect("/drafts#draft-%d" % has_draft(media_id)["id"], 303)
        ctx = composer_context(m, request.form)
        if ctx["busy"] or not ctx["creator"]:
            return page("composer.html", 409, self_only=False, **ctx)
        now = int(clock())
        settings, mode, when, errors = composer.validate(
            request.form, ctx["creator"], m, now, g.tz, latest=m["expires_at"] - 3600)
        if errors:
            ctx.update(errors=errors, self_only=composer.can_only_self_only(ctx["creator"]))
            return page("composer.html", 400, **ctx)
        tz = composer.valid_tz(request.form.get("tz", "")) or g.tz
        settings["creator_username"] = ctx["creator"].get("creator_username", "")
        settings["creator_nickname"] = ctx["creator"].get("creator_nickname", "")
        with db.tx() as conn:
            if conn.execute("SELECT 1 FROM posts WHERE media_id=? AND status IN ('scheduled','publishing','processing')",
                            (media_id,)).fetchone():
                busy = True
            else:
                busy = False
                post_id = conn.execute(
                    "INSERT INTO posts(user_id,media_id,status,mode,settings,tz,scheduled_at,next_attempt_at,"
                    "consent_at,consent_version,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                    (g.user["id"], media_id, "scheduled", mode, json.dumps(settings), tz, when, when, now,
                     CONSENT_VERSION, now, now)).lastrowid
        if busy:
            return composer_page(m, request.form, errors=("busy",), status=409)
        db.x("UPDATE users SET tz=? WHERE id=?", (tz, g.user["id"]))
        log.info("post created", extra={"fields": {"post": post_id, "mode": mode, "user": g.user["id"]}})
        if mode == "now":
            pub.process_post(post_id)
            return redirect("/posts/%d" % post_id, 303)
        flash("ok", "post.created.scheduled", when=fmt_ts(when, tz) + " (" + tz + ")")
        return redirect("/posts/%d" % post_id, 303)

    # ------------------------------------------------------------------ posts
    @app.get("/posts/<int:post_id>")
    @login_required
    def post_status(post_id):
        p = own_post(post_id)
        if p["status"] == "draft":
            return redirect("/drafts#draft-%d" % post_id, 303)
        if p["status"] == "processing":
            pub.poll_post(post_id, min_interval=10)
            p = own_post(post_id)
        settings = json.loads(p["settings"])
        ids = json.loads(p["post_ids"]) if p["post_ids"] else []
        return page("post.html", post=p, settings=settings, post_ids=ids,
                    active=p["status"] in ACTIVE and p["status"] != "scheduled")

    @app.post("/posts/<int:post_id>/cancel")
    @login_required
    def cancel_post(post_id):
        own_post(post_id)
        n = db.x("UPDATE posts SET status='cancelled', updated_at=? WHERE id=? AND user_id=? AND status='scheduled'",
                 (int(clock()), post_id, g.user["id"]))
        flash("ok" if n else "bad", "post.cancelled.flash" if n else "post.cant_cancel")
        return redirect("/dashboard", 303)

    # ------------------------------------------------------------------ drafts ("Pendientes de confirmar")
    def draft_media(p):
        return {"id": p["media_id"], "filename": p["filename"], "duration": p["duration"],
                "expires_at": p["expires_at"]}

    def draft_form(s):
        form = {"caption": s.get("caption", ""), "schedule_at": s.get("schedule_at", "")}
        if cfg.draft_prefill_toggles:
            for key in ("allow_comment", "allow_duet", "allow_stitch", "aigc", "commercial", "brand_organic",
                        "brand_content"):
                if s.get(key):
                    form[key] = "1"
        return form

    def draft_suggestion(s):
        inter = [t(k) for k, f in (("composer.allow_comment", "allow_comment"), ("composer.allow_duet", "allow_duet"),
                                   ("composer.allow_stitch", "allow_stitch")) if s.get(f)]
        com = [t(k) for k, f in (("composer.disclosure.organic", "brand_organic"),
                                 ("composer.disclosure.branded", "brand_content")) if s.get(f)]
        if s.get("commercial") and not com:
            com = [t("composer.disclosure.toggle")]
        return {"privacy": s.get("suggested_privacy") or "", "interactions": ", ".join(inter),
                "commercial": ", ".join(com), "aigc": bool(s.get("aigc"))}

    def pending_rows():
        return db.q("SELECT p.*, m.filename, m.duration, m.expires_at FROM posts p JOIN media m ON m.id=p.media_id"
                    " WHERE p.user_id=? AND p.status='draft' ORDER BY p.created_at, p.id", (g.user["id"],))

    def drafts_page(forms=None, errors=None, status=200):
        rows = pending_rows()
        creator, cant_post, reconnect = None, None, False
        if rows:
            try:
                creator = tt.creator_info(g.user["id"])
            except ReauthRequired:
                reconnect = True
            except TikTokError as err:
                cant_post = err.code
        items = []
        for p in rows:
            s = json.loads(p["settings"])
            items.append(dict(id=p["id"], filename=p["filename"], media=draft_media(p), suggestion=draft_suggestion(s),
                              form=(forms or {}).get(p["id"]) or draft_form(s), errors=(errors or {}).get(p["id"], []),
                              source=p["source"], created_at=p["created_at"]))
        return page("drafts.html", status, items=items, creator=creator, cant_post=cant_post, reconnect=reconnect,
                    self_only=bool(creator) and composer.can_only_self_only(creator), max_caption=composer.MAX_CAPTION)

    @app.get("/drafts")
    @login_required
    def drafts_view():
        return drafts_page()

    def draft_row(post_id):
        return db.one("SELECT p.*, m.filename, m.duration, m.expires_at FROM posts p JOIN media m ON m.id=p.media_id"
                      " WHERE p.id=? AND p.user_id=?", (post_id, g.user["id"]))

    def schedule_draft(p, creator, form):
        """Shared by the full confirm form and the quick approval: validate `form` with the composer rules and turn the
        draft into a scheduled post, recording consent. Returns ("ok", (when, tz)), ("errors", [codes]) or ("gone", None)."""
        now = int(clock())
        form = dict(form, action="schedule")  # a draft can only be confirmed *as a schedule*
        settings, mode, when, errors = composer.validate(form, creator, draft_media(p), now, g.tz,
                                                         latest=p["expires_at"] - 3600)
        if errors:
            return "errors", errors
        tz = composer.valid_tz(form.get("tz", "")) or g.tz
        settings["creator_username"] = creator.get("creator_username", "")
        settings["creator_nickname"] = creator.get("creator_nickname", "")
        with db.tx() as conn:
            busy = conn.execute("SELECT 1 FROM posts WHERE media_id=? AND status IN ('scheduled','publishing','processing')",
                                (p["media_id"],)).fetchone()
            done = 0 if busy else conn.execute(
                "UPDATE posts SET status='scheduled', mode='scheduled', settings=?, tz=?, scheduled_at=?,"
                " next_attempt_at=?, consent_at=?, consent_version=?, updated_at=? WHERE id=? AND user_id=?"
                " AND status='draft'", (json.dumps(settings), tz, when, when, now, CONSENT_VERSION, now, p["id"],
                                        g.user["id"])).rowcount
        if done != 1:
            return "gone", None
        log.info("draft confirmed", extra={"fields": {"post": p["id"], "user": g.user["id"]}})
        return "ok", (when, tz)

    @app.post("/drafts/<int:post_id>/confirm")
    @login_required
    def confirm_draft(post_id):
        p = draft_row(post_id)
        if not p:
            abort(404)
        if p["status"] != "draft":
            flash("bad", "draft.gone")
            return redirect("/drafts", 303)
        try:
            creator = tt.creator_info(g.user["id"])
        except (ReauthRequired, TikTokError):
            return drafts_page(status=409)
        outcome, detail = schedule_draft(p, creator, request.form.to_dict())
        if outcome == "errors":
            return drafts_page({post_id: request.form}, {post_id: detail}, status=400)
        if outcome == "gone":
            flash("bad", "draft.gone")
            return redirect("/drafts", 303)
        when, tz = detail
        db.x("UPDATE users SET tz=? WHERE id=?", (tz, g.user["id"]))
        flash("ok", "post.created.scheduled", when=fmt_ts(when, tz) + " (" + tz + ")")
        return redirect("/posts/%d" % post_id, 303)

    @app.post("/drafts/<int:post_id>/delete")
    @login_required
    def discard_draft(post_id):
        ok = draftmod.discard(db, g.user["id"], post_id, int(clock()))
        flash("ok" if ok else "bad", "draft.discarded" if ok else "draft.gone")
        return redirect("/drafts", 303)

    # ------------------------------------------------------------------ quick approval
    @app.get("/approve")
    @login_required
    def approve_view():
        rows = db.q("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id"
                    " WHERE p.user_id=? AND p.status='draft' ORDER BY (p.scheduled_at=0), p.scheduled_at, p.id",
                    (g.user["id"],))
        creator, cant_post, reconnect = None, None, False
        if rows:
            try:
                creator = tt.creator_info(g.user["id"])  # once for the whole page
            except ReauthRequired:
                reconnect = True
            except TikTokError as err:
                cant_post = err.code
        zones = {p["tz"] for p in rows if p["scheduled_at"]}
        mixed = len(zones) > 1  # one zone is stated once in the header; several are stated per row
        items = []
        for p in rows:
            s = json.loads(p["settings"])
            items.append(dict(id=p["id"], media_id=p["media_id"], caption=s.get("caption", ""), aigc=bool(s.get("aigc")),
                              comment=bool(s.get("allow_comment")),
                              when=short_ts(p["scheduled_at"], p["tz"], mixed) if p["scheduled_at"] else ""))
        # Opt-in per account (ONE_TAP_USERS): one "Approve + Public" button and the draft's comment choice
        # pre-checked. Everyone else picks the privacy level in the row, with nothing pre-selected.
        one_tap = (g.user["id"] in cfg.one_tap_users and bool(creator)
                   and "PUBLIC_TO_EVERYONE" in (creator.get("privacy_level_options") or []))
        return page("approve.html", items=items, row_tz=zones.pop() if len(zones) == 1 else "", creator=creator, cant_post=cant_post, reconnect=reconnect,
                    self_only=bool(creator) and composer.can_only_self_only(creator), one_tap=one_tap)

    @app.get("/watch")
    @login_required
    def watch_view():
        """Every video that has not aired yet (pending approval or scheduled), one below the other."""
        rows = db.q("SELECT p.*, m.filename FROM posts p JOIN media m ON m.id=p.media_id"
                    " WHERE p.user_id=? AND p.status IN ('draft','scheduled','publishing','processing')"
                    " AND m.deleted_at IS NULL ORDER BY (p.scheduled_at=0), p.scheduled_at, p.id", (g.user["id"],))
        one_tap, comment_ok = False, False
        if g.user["id"] in cfg.one_tap_users and any(p["status"] == "draft" for p in rows):
            try:
                creator = tt.creator_info(g.user["id"])
                one_tap = "PUBLIC_TO_EVERYONE" in (creator.get("privacy_level_options") or [])
                comment_ok = not creator.get("comment_disabled")
            except TikTokError:  # includes ReauthRequired: approving falls back to the quick list
                one_tap = False
        items = []
        for p in rows:
            s = json.loads(p["settings"])
            items.append(dict(id=p["id"], media_id=p["media_id"], caption=s.get("caption", ""),
                              draft=p["status"] == "draft", aigc=bool(s.get("aigc")),
                              comment=bool(s.get("allow_comment")),
                              when=short_ts(p["scheduled_at"], p["tz"]) if p["scheduled_at"] else ""))
        return page("watch.html", items=items, one_tap=one_tap, comment_ok=comment_ok)

    @app.post("/approve/<int:post_id>")
    @login_required
    def approve_draft(post_id):
        """Approve one draft with the draft's own stored time. The tap is the consent: `consent=1` is required."""
        def fail(status, message):
            return jsonify(ok=False, message=message), status

        p = draft_row(post_id)
        if not p:
            return fail(404, t("draft.gone"))
        if p["status"] != "draft":
            return fail(409, t("draft.gone"))
        try:
            creator = tt.creator_info(g.user["id"])
        except ReauthRequired:
            return fail(409, t("composer.reconnect"))
        except TikTokError as err:
            return fail(409, t("composer.cant_post", reason=reason_text(err.code)))
        s = json.loads(p["settings"])
        form = {k: request.form.get(k, "") for k in ("privacy", "allow_comment", "allow_duet", "allow_stitch", "aigc",
                                                     "consent")}
        # Caption, time and zone are the draft's own; branded content is only handled in the full draft.
        form.update(caption=s.get("caption", ""), schedule_at=s.get("schedule_at", ""), tz=p["tz"])
        outcome, detail = schedule_draft(p, creator, form)
        if outcome == "errors":
            return fail(400, " ".join([t("composer.nothing_sent")] + [t("composer.err." + e) for e in detail]).strip())
        if outcome == "gone":
            return fail(409, t("draft.gone"))
        when, tz = detail
        return jsonify(ok=True, when=fmt_ts(when, tz) + " (" + tz + ")")

    # ------------------------------------------------------------------ account
    @app.get("/account")
    @login_required
    def account():
        uid = g.user["id"]
        videos = db.one("SELECT COUNT(*) AS n FROM media WHERE user_id=? AND deleted_at IS NULL", (uid,))["n"]
        posts = db.one("SELECT COUNT(*) AS n FROM posts WHERE user_id=?", (uid,))["n"]
        return account_page(videos, posts)

    def account_page(videos=None, posts=None, new_token=None, status=200):
        uid = g.user["id"]
        if videos is None:
            videos = db.one("SELECT COUNT(*) AS n FROM media WHERE user_id=? AND deleted_at IS NULL", (uid,))["n"]
            posts = db.one("SELECT COUNT(*) AS n FROM posts WHERE user_id=?", (uid,))["n"]
        tokens = db.q("SELECT id, name, prefix, created_at, last_used_at FROM api_tokens WHERE user_id=? ORDER BY id", (uid,))
        return page("account.html", status, n_videos=videos, n_posts=posts, tokens=tokens, new_token=new_token)

    @app.post("/account/tokens")
    @login_required
    def create_token():
        name = " ".join(request.form.get("name", "").split())[:60]
        if not name:
            flash("bad", "tok.need_name")
            return redirect("/account", 303)
        n = db.one("SELECT COUNT(*) AS n FROM api_tokens WHERE user_id=?", (g.user["id"],))["n"]
        if n >= draftmod.MAX_TOKENS:
            flash("bad", "tok.limit")
            return redirect("/account", 303)
        raw = draftmod.create_token(db, g.user["id"], name, int(clock()))
        log.info("api token created", extra={"fields": {"user": g.user["id"]}})
        return account_page(new_token=raw)  # rendered once; only the hash is stored

    @app.post("/account/tokens/<int:token_id>/revoke")
    @login_required
    def revoke_token(token_id):
        n = db.x("DELETE FROM api_tokens WHERE id=? AND user_id=?", (token_id, g.user["id"]))
        flash("ok" if n else "bad", "tok.revoked" if n else "tok.not_found")
        return redirect("/account", 303)

    @app.get("/account/export")
    @login_required
    def export():
        uid = g.user["id"]
        u = g.user
        data = {
            "profile": {"open_id": u["open_id"], "display_name": u["display_name"], "avatar_url": u["avatar_url"],
                        "created_at": u["created_at"], "last_login_at": u["last_login_at"], "time_zone": u["tz"]},
            "videos": [dict(r) for r in db.q(
                "SELECT id, filename, mime, size, duration, source, created_at, expires_at, deleted_at FROM media"
                " WHERE user_id=?", (uid,))],
            "posts": [dict(r, settings=json.loads(r["settings"])) for r in db.q(
                "SELECT id, media_id, status, mode, settings, tz, scheduled_at, attempts, consent_at,"
                " consent_version, source, publish_id, tiktok_status, fail_reason, published_at, created_at FROM posts"
                " WHERE user_id=?", (uid,))],
            "api_tokens": [dict(r) for r in db.q(
                "SELECT name, prefix, created_at, last_used_at FROM api_tokens WHERE user_id=?", (uid,))],
        }
        resp = jsonify(data)
        resp.headers["Content-Disposition"] = 'attachment; filename="pauta-data.json"'
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.post("/account/delete")
    @login_required
    def delete_account():
        if request.form.get("confirm") != "1":
            flash("bad", "acct.need_confirm")
            return redirect("/account", 303)
        uid = g.user["id"]
        revoked = tt.revoke(uid)
        shutil.rmtree(mediamod.user_dir(cfg, uid), ignore_errors=True)
        with db.tx() as conn:
            conn.execute("DELETE FROM api_tokens WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM posts WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM media WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
            conn.execute("DELETE FROM users WHERE id=?", (uid,))
        log.info("account deleted", extra={"fields": {"user": uid, "revoked": revoked}})
        g.user = g.sess = None
        resp = page("deleted.html", revoked=revoked)
        resp.delete_cookie(SESSION_COOKIE, path="/")
        return resp

    apimod.register(app, app.pauta, add_media)
    return app
