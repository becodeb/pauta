"""Minimal TikTok Login Kit + Content Posting API client (standard library only).

Tokens live in the `users` table. They are refreshed on demand (with refresh-token rotation) and are
never written to logs.
"""
import json
import os
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("pauta.tiktok")

API = "https://open.tiktokapis.com"
AUTH_URL = "https://www.tiktok.com/v2/auth/authorize/"
SCOPES = "user.info.basic,video.upload,video.publish"
REFRESH_MARGIN = 300

TRANSIENT_CODES = {"rate_limit_exceeded", "internal_error", "spam_risk_too_many_posts", "reached_active_user_cap",
                   "network_error"}


CHUNK_SIZE = 10 * 1024 * 1024


class TikTokError(Exception):
    def __init__(self, code, message="", status=None, ambiguous=False):
        super().__init__(code)
        self.code, self.message, self.status, self.ambiguous = code, message, status, ambiguous

    @property
    def transient(self):
        return self.code in TRANSIENT_CODES or (self.status or 0) >= 500


class ReauthRequired(TikTokError):
    def __init__(self):
        super().__init__("reauth_required")


class Http:
    """urllib wrapper: request(...) -> (status, parsed_json_or_{}); network failures raise TikTokError('network_error')."""

    def request(self, method, url, headers=None, json_body=None, form=None, timeout=30):
        data = None
        headers = dict(headers or {})
        if json_body is not None:
            data = json.dumps(json_body).encode()
            headers["Content-Type"] = "application/json; charset=UTF-8"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                status, raw = r.status, r.read()
        except urllib.error.HTTPError as err:
            status, raw = err.code, err.read()
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise TikTokError("network_error", type(err).__name__, ambiguous=True)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        return status, body if isinstance(body, dict) else {}

    def put_bytes(self, url, data, headers, timeout=300):
        """PUT one upload chunk; returns the HTTP status. Network failures raise TikTokError('network_error')."""
        req = urllib.request.Request(url, data=data, headers=headers, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status
        except urllib.error.HTTPError as err:
            return err.code
        except (urllib.error.URLError, TimeoutError, OSError) as err:
            raise TikTokError("network_error", type(err).__name__)


class TikTok:
    def __init__(self, cfg, http, db, clock=time.time):
        self.cfg, self.http, self.db, self.clock = cfg, http, db, clock
        self.refresh_lock = threading.Lock()

    # ---------------------------------------------------------------- login
    def authorize_url(self, state):
        q = {"client_key": self.cfg.client_key, "scope": SCOPES, "response_type": "code",
             "redirect_uri": self.cfg.redirect_uri, "state": state}
        return AUTH_URL + "?" + urllib.parse.urlencode(q)

    def _token_request(self, extra):
        form = {"client_key": self.cfg.client_key, "client_secret": self.cfg.client_secret}
        form.update(extra)
        status, r = self.http.request("POST", API + "/v2/oauth/token/", form=form)
        if "access_token" not in r:
            raise TikTokError(r.get("error") or "token_exchange_failed", r.get("error_description", ""), status)
        return r

    def exchange_code(self, code):
        return self._token_request({"code": code, "grant_type": "authorization_code",
                                    "redirect_uri": self.cfg.redirect_uri})

    def user_info(self, access_token):
        url = API + "/v2/user/info/?fields=open_id,display_name,avatar_url"
        status, r = self.http.request("GET", url, headers={"Authorization": "Bearer " + access_token})
        err = r.get("error") or {}
        if err.get("code", "ok") != "ok" or status >= 400:
            raise TikTokError(err.get("code") or "user_info_failed", err.get("message", ""), status)
        return (r.get("data") or {}).get("user") or {}

    # ---------------------------------------------------------------- tokens
    def store_tokens(self, user_id, r):
        """Persist a token response; a rotated refresh_token replaces the old one."""
        now = int(self.clock())
        self.db.x(
            "UPDATE users SET access_token=?, refresh_token=COALESCE(?, refresh_token), access_expires_at=?,"
            " refresh_expires_at=CASE WHEN ? IS NULL THEN refresh_expires_at ELSE ? END, scope=COALESCE(?, scope),"
            " needs_reauth=0 WHERE id=?",
            (r["access_token"], r.get("refresh_token"), now + int(r.get("expires_in") or 0),
             r.get("refresh_token"), now + int(r.get("refresh_expires_in") or 0), r.get("scope"), user_id))

    def access_token(self, user_id, force=False):
        with self.refresh_lock:
            u = self.db.one("SELECT * FROM users WHERE id=?", (user_id,))
            if not u or u["needs_reauth"] or not u["refresh_token"]:
                raise ReauthRequired()
            now = self.clock()
            if not force and u["access_token"] and u["access_expires_at"] - now > REFRESH_MARGIN:
                return u["access_token"]
            if u["refresh_expires_at"] and u["refresh_expires_at"] < now:
                self.db.x("UPDATE users SET needs_reauth=1 WHERE id=?", (user_id,))
                raise ReauthRequired()
            try:
                r = self._token_request({"grant_type": "refresh_token", "refresh_token": u["refresh_token"]})
            except TikTokError as err:
                if err.code in ("invalid_grant", "invalid_request") and not err.transient:
                    self.db.x("UPDATE users SET needs_reauth=1 WHERE id=?", (user_id,))
                    raise ReauthRequired()
                raise
            self.store_tokens(user_id, r)
            return r["access_token"]

    # ---------------------------------------------------------------- API calls
    def call(self, user_id, path, body, _retry=True, ambiguous_on_network=False):
        token = self.access_token(user_id)
        try:
            status, r = self.http.request("POST", API + path, headers={"Authorization": "Bearer " + token}, json_body=body)
        except TikTokError as err:
            err.ambiguous = err.ambiguous and ambiguous_on_network
            raise
        err = r.get("error") or {}
        code = err.get("code") or ("ok" if status < 400 else "http_%d" % status)
        if code == "access_token_invalid" and _retry:
            self.access_token(user_id, force=True)
            return self.call(user_id, path, body, _retry=False, ambiguous_on_network=ambiguous_on_network)
        if code == "access_token_invalid" or code == "scope_not_authorized":
            self.db.x("UPDATE users SET needs_reauth=1 WHERE id=?", (user_id,))
            raise ReauthRequired()
        if code != "ok":
            log.warning("tiktok error", extra={"fields": {"path": path, "code": code, "http": status}})
            raise TikTokError(code, err.get("message", ""), status)
        return r.get("data") or {}

    def creator_info(self, user_id):
        return self.call(user_id, "/v2/post/publish/creator_info/query/", {})

    def direct_post(self, user_id, post_info, video_url):
        """Direct Post via PULL_FROM_URL. A network failure here is ambiguous: TikTok may have accepted it."""
        return self.call(user_id, "/v2/post/publish/video/init/", {
            "post_info": post_info,
            "source_info": {"source": "PULL_FROM_URL", "video_url": video_url}}, ambiguous_on_network=True)

    def upload_post(self, user_id, post_info, path, chunk_size=CHUNK_SIZE):
        """Direct Post via FILE_UPLOAD: no domain verification needed. Chunks follow TikTok's media transfer
        guide (5-64 MB each, the last one absorbs the remainder; a file under the chunk size goes in one piece)."""
        size = os.path.getsize(path)
        count = max(1, size // chunk_size)
        data = self.call(user_id, "/v2/post/publish/video/init/", {
            "post_info": post_info,
            "source_info": {"source": "FILE_UPLOAD", "video_size": size,
                            "chunk_size": chunk_size if count > 1 else size, "total_chunk_count": count}},
            ambiguous_on_network=True)
        upload_url = data.get("upload_url")
        if not upload_url:
            raise TikTokError("upload_url_missing")
        with open(path, "rb") as f:
            for i in range(count):
                start = i * chunk_size
                end = size if i == count - 1 else start + chunk_size
                f.seek(start)
                chunk = f.read(end - start)
                status = self.http.put_bytes(upload_url, chunk, {
                    "Content-Type": "video/mp4", "Content-Length": str(len(chunk)),
                    "Content-Range": "bytes %d-%d/%d" % (start, end - 1, size)})
                if status >= 400:
                    raise TikTokError("upload_failed", "chunk %d HTTP %d" % (i, status), status)
        return data

    def post_status(self, user_id, publish_id):
        return self.call(user_id, "/v2/post/publish/status/fetch/", {"publish_id": publish_id})

    def revoke(self, user_id):
        """Best effort: revoke the user's access token at TikTok. Returns True when TikTok accepted it."""
        u = self.db.one("SELECT access_token FROM users WHERE id=?", (user_id,))
        if not u or not u["access_token"]:
            return False
        try:
            status, r = self.http.request("POST", API + "/v2/oauth/revoke/", form={
                "client_key": self.cfg.client_key, "client_secret": self.cfg.client_secret,
                "token": u["access_token"]})
        except TikTokError:
            return False
        return status < 400 and not r.get("error")
