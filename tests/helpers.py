import calendar
import io
import os
import re
import shutil
import struct
import tempfile
import unittest
import urllib.parse

from pauta import media as mediamod
from pauta.config import Config
from pauta.tiktok import TikTokError
from pauta.web import create_app

T0 = calendar.timegm((2026, 12, 3, 12, 0, 0))

CREATOR = {
    "creator_nickname": "Ana", "creator_username": "ana.videos", "creator_avatar_url": "https://p16.example/a.jpg",
    "privacy_level_options": ["PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"],
    "comment_disabled": False, "duet_disabled": True, "stitch_disabled": False, "max_video_post_duration_sec": 600,
}


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def make_mp4(seconds=5, timescale=1000, pad=0):
    ftyp = struct.pack(">I4s", 24, b"ftyp") + b"mp42" + b"\x00\x00\x00\x00" + b"mp42isom"
    mvhd_body = b"\x00\x00\x00\x00" + b"\x00" * 8 + struct.pack(">II", timescale, int(seconds * timescale)) + b"\x00" * 80
    mvhd = struct.pack(">I4s", 8 + len(mvhd_body), b"mvhd") + mvhd_body
    moov = struct.pack(">I4s", 8 + len(mvhd), b"moov") + mvhd
    return ftyp + moov + b"\x00" * pad


class FakeHttp:
    """Stands in for TikTok. Records every call; behaviour is tweaked through attributes."""

    def __init__(self):
        self.calls = []
        self.creator = dict(CREATOR)
        self.init_error = None          # (code, http_status)
        self.init_network_error = False
        self.status_data = {"status": "PROCESSING_DOWNLOAD"}
        self.refresh_error = None
        self.revoke_ok = True
        self.scope = "user.info.basic,video.upload,video.publish"
        self.counter = 0
        self.publish_seq = 0

    def request(self, method, url, headers=None, json_body=None, form=None, timeout=30):
        self.calls.append((method, url, headers, json_body, form))
        self.counter += 1
        if url.endswith("/v2/oauth/token/"):
            if form["grant_type"] == "authorization_code":
                return 200, {"access_token": "AT-%d" % self.counter, "refresh_token": "RT-%d" % self.counter,
                             "expires_in": 86400, "refresh_expires_in": 31536000,
                             "open_id": form["code"].replace("code-", ""), "scope": self.scope}
            if self.refresh_error:
                return 400, {"error": self.refresh_error}
            return 200, {"access_token": "AT-%d" % self.counter, "refresh_token": "RT-%d" % self.counter,
                         "expires_in": 86400, "refresh_expires_in": 31536000, "scope": self.scope}
        if "/v2/user/info/" in url:
            return 200, {"data": {"user": {"open_id": "x", "display_name": "Ana", "avatar_url": "https://p16.example/a.jpg"}},
                         "error": {"code": "ok"}}
        if url.endswith("/oauth/revoke/"):
            return (200, {}) if self.revoke_ok else (400, {"error": "x"})
        if url.endswith("creator_info/query/"):
            if isinstance(self.creator, tuple):
                return self.creator[1], {"error": {"code": self.creator[0]}}
            return 200, {"data": self.creator, "error": {"code": "ok"}}
        if url.endswith("video/init/"):
            if self.init_network_error:
                raise TikTokError("network_error", "Timeout", ambiguous=True)
            if self.init_error:
                return self.init_error[1], {"error": {"code": self.init_error[0], "message": "m"}}
            self.publish_seq += 1
            data = {"publish_id": "v_pub_%d" % self.publish_seq}
            if json_body["source_info"]["source"] == "FILE_UPLOAD":
                data["upload_url"] = "https://open-upload.example/upload/%d" % self.publish_seq
            return 200, {"data": data, "error": {"code": "ok"}}
        if url.endswith("status/fetch/"):
            return 200, {"data": self.status_data, "error": {"code": "ok"}}
        raise AssertionError("unexpected url " + url)

    def put_bytes(self, url, data, headers, timeout=300):
        self.calls.append(("PUT", url, headers, len(data), None))
        return getattr(self, "put_status", 201)

    def of(self, suffix):
        return [c for c in self.calls if c[1].endswith(suffix)]


class Base(unittest.TestCase):
    base_url = "https://pauta.test"

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.clock = Clock()
        self.http = FakeHttp()
        self.cfg = Config(client_key="ck", client_secret="cs", base_url=self.base_url, secret_key="s3cret-key",
                          data_dir=self.tmp, run_scheduler=False, media_max_mb=1, max_videos_per_user=3,
                          min_free_mb=0)
        self.app = create_app(self.cfg, http=self.http, clock=self.clock)
        self.ctx = self.app.pauta
        self.addCleanup(self.ctx.db.close)
        self.c = self.app.test_client()

    # ---- helpers
    def new_client(self):
        return self.app.test_client()

    def login(self, client=None, open_id="alice"):
        c = client or self.c
        r = c.get("/login")
        self.assertEqual(r.status_code, 302)
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(r.headers["Location"]).query)
        r = c.get("/callback", query_string={"state": q["state"][0], "code": "code-" + open_id})
        self.assertEqual(r.status_code, 303, r.data)
        return c

    def csrf(self, client=None):
        c = client or self.c
        html = c.get("/dashboard").get_data(as_text=True)
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def post(self, path, data=None, client=None, **kw):
        c = client or self.c
        d = dict(data or {})
        d.setdefault("csrf", self.csrf(c))
        return c.post(path, data=d, **kw)

    def upload(self, client=None, data=None, name="clip.mp4"):
        c = client or self.c
        body = data if data is not None else make_mp4(5)
        r = self.post("/videos/upload", {"video": (io.BytesIO(body), name)}, client=c,
                      content_type="multipart/form-data")
        self.assertEqual(r.status_code, 303, r.data)
        return r.headers["Location"].rsplit("/", 1)[-1]

    def good_form(self, **over):
        form = {"caption": "hello #pauta", "privacy": "SELF_ONLY", "consent": "1", "action": "now", "tz": "UTC"}
        form.update(over)
        return form

    def user_id(self, open_id="alice"):
        return self.ctx.db.one("SELECT id FROM users WHERE open_id=?", (open_id,))["id"]

    def add_post(self, media_id, status="scheduled", when=None, user="alice", settings=None, **cols):
        import json
        now = int(self.clock())
        s = {"caption": "c", "privacy_level": "SELF_ONLY", "disable_comment": True, "disable_duet": True,
             "disable_stitch": True, "brand_organic_toggle": False, "brand_content_toggle": False, "is_aigc": False}
        s.update(settings or {})
        when = now if when is None else when
        return self.ctx.db.insert(
            "INSERT INTO posts(user_id,media_id,status,mode,settings,tz,scheduled_at,next_attempt_at,consent_at,"
            "consent_version,created_at,updated_at,attempts) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (self.user_id(user), media_id, status, "scheduled", json.dumps(s), "UTC", when, when, now, "v", now, now,
             cols.get("attempts", 0)))

    def post_row(self, post_id):
        return self.ctx.db.one("SELECT * FROM posts WHERE id=?", (post_id,))
