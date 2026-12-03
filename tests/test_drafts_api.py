import json
import os
import re

from tests.helpers import Base, T0, make_mp4
from tests.test_media import FakeConn, FakeResp


class FakeFetcher:
    def __init__(self, body=None, ctype="video/mp4"):
        self.body, self.ctype, self.urls = body if body is not None else make_mp4(4), ctype, []

    def open(self, url):
        from pauta import media as M
        M.resolve_public(M.parse_remote_url(url).hostname, 443, lambda h, p, type=0: [(2, 1, 6, "", ("93.184.216.34", p))])
        self.urls.append(url)
        resp = FakeResp(200, {"Content-Type": self.ctype, "Content-Length": str(len(self.body))}, self.body)
        return resp, FakeConn(resp)


class ApiBase(Base):
    def setUp(self):
        super().setUp()
        self.ctx.fetcher = FakeFetcher()
        self.alice = self.login(self.new_client(), "alice")
        self.token = self.make_token(self.alice)

    def make_token(self, client, name="claude"):
        r = self.post("/account/tokens", {"name": name}, client=client)
        self.assertEqual(r.status_code, 200)
        return re.search(r'id="new-token">([^<]+)<', r.get_data(as_text=True)).group(1)

    def api(self, method, path, token=None, body=None):
        headers = {"Authorization": "Bearer " + (token or self.token)}
        kw = {"json": body} if body is not None else {}
        return self.app.test_client().open(path, method=method, headers=headers, **kw)

    def draft(self, **over):
        body = {"video_url": "https://media.example.com/ep1.mp4", "caption": "Episodio 1 #becode",
                "suggested_privacy": "PUBLIC_TO_EVERYONE", "allow_comment": True, "aigc": True,
                "schedule_at": "2026-12-08T18:30", "tz": "America/Argentina/Buenos_Aires"}
        body.update(over)
        return self.api("POST", "/api/v1/drafts", body=body)


class TokenTests(ApiBase):
    def test_token_is_shown_once_and_stored_hashed(self):
        self.assertTrue(self.token.startswith("pauta_"))
        row = self.ctx.db.one("SELECT * FROM api_tokens")
        self.assertNotIn(self.token, json.dumps(dict(row)))
        self.assertEqual(row["token_hash"], __import__("hashlib").sha256(self.token.encode()).hexdigest())
        self.assertNotIn(self.token, self.alice.get("/account").get_data(as_text=True))

    def test_bad_or_missing_token_is_401(self):
        c = self.app.test_client()
        self.assertEqual(c.get("/api/v1/drafts").status_code, 401)
        self.assertEqual(self.api("GET", "/api/v1/drafts", token="pauta_nope").status_code, 401)
        self.assertEqual(c.get("/api/v1/drafts", headers={"Authorization": "Basic abc"}).status_code, 401)

    def test_session_cookie_does_not_authenticate_the_api(self):
        self.assertEqual(self.alice.get("/api/v1/drafts").status_code, 401)

    def test_revoked_token_stops_working(self):
        tid = self.ctx.db.one("SELECT id FROM api_tokens")["id"]
        self.assertEqual(self.post("/account/tokens/%d/revoke" % tid, client=self.alice).status_code, 303)
        self.assertEqual(self.api("GET", "/api/v1/drafts").status_code, 401)

    def test_cannot_revoke_someone_elses_token(self):
        bob = self.login(self.new_client(), "bob")
        tid = self.ctx.db.one("SELECT id FROM api_tokens")["id"]
        self.post("/account/tokens/%d/revoke" % tid, client=bob)
        self.assertEqual(self.api("GET", "/api/v1/drafts").status_code, 200)

    def test_token_creation_needs_csrf_and_a_name(self):
        self.assertEqual(self.alice.post("/account/tokens", data={"name": "x"}).status_code, 403)
        n = self.ctx.db.one("SELECT COUNT(*) AS n FROM api_tokens")["n"]
        self.post("/account/tokens", {"name": "  "}, client=self.alice)
        self.assertEqual(self.ctx.db.one("SELECT COUNT(*) AS n FROM api_tokens")["n"], n)

    def test_last_use_is_recorded(self):
        self.api("GET", "/api/v1/drafts")
        self.assertEqual(self.ctx.db.one("SELECT last_used_at FROM api_tokens")["last_used_at"], T0)


class DraftApiTests(ApiBase):
    def test_create_list_and_get_a_draft(self):
        r = self.draft()
        self.assertEqual(r.status_code, 201, r.data)
        d = r.get_json()
        self.assertEqual((d["status"], d["suggested_privacy"], d["schedule_at"]), ("draft", "PUBLIC_TO_EVERYONE", "2026-12-08T18:30"))
        self.assertTrue(d["review_url"].startswith("https://pauta.test/drafts#draft-"))
        self.assertEqual(self.ctx.fetcher.urls, ["https://media.example.com/ep1.mp4"])
        self.assertEqual(len(self.api("GET", "/api/v1/drafts").get_json()["drafts"]), 1)
        self.assertEqual(self.api("GET", "/api/v1/posts/%d" % d["id"]).get_json()["caption"], "Episodio 1 #becode")
        row = self.ctx.db.one("SELECT * FROM posts")
        self.assertEqual((row["status"], row["consent_at"], row["source"]), ("draft", 0, "api"))
        self.assertTrue(os.path.exists(self.ctx.db.one("SELECT path FROM media")["path"]))

    def test_invalid_fields_create_nothing(self):
        for over in ({"caption": "x" * 2201}, {"suggested_privacy": "EVERYONE"}, {"schedule_at": "mañana"},
                     {"tz": "Mars/Base"}, {"allow_comment": "yes"}, {"video_url": ""}):
            r = self.draft(**over)
            self.assertEqual(r.status_code, 400, over)
        self.assertEqual(self.ctx.db.q("SELECT * FROM posts"), [])
        self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [])

    def test_ssrf_guard_applies_to_the_api(self):
        self.ctx.fetcher = None  # use the real fetcher: it must refuse before any connection
        for url in ("https://127.0.0.1/a.mp4", "https://localhost/a.mp4", "http://media.example.com/a.mp4",
                    "https://169.254.169.254/latest"):
            r = self.draft(video_url=url)
            self.assertEqual(r.status_code, 422, url)
        self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [])

    def test_non_video_body_is_rejected(self):
        self.ctx.fetcher = FakeFetcher(body=b"<html>nope</html>")
        self.assertEqual(self.draft().status_code, 422)
        self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [])

    def test_drafts_are_private_per_user(self):
        d = self.draft().get_json()
        bob = self.login(self.new_client(), "bob")
        tok = self.make_token(bob, "b")
        self.assertEqual(self.api("GET", "/api/v1/drafts", token=tok).get_json()["drafts"], [])
        self.assertEqual(self.api("GET", "/api/v1/posts/%d" % d["id"], token=tok).status_code, 404)
        self.assertEqual(self.api("DELETE", "/api/v1/drafts/%d" % d["id"], token=tok).status_code, 404)
        self.assertEqual(bob.get("/drafts").get_data(as_text=True).count("draft-form-"), 0)
        r = self.post("/drafts/%d/confirm" % d["id"], self.good_form(action="schedule", schedule_at="2026-12-10T10:00"), client=bob)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.post("/drafts/%d/delete" % d["id"], client=bob).status_code, 303)
        self.assertEqual(self.ctx.db.one("SELECT status FROM posts")["status"], "draft")

    def test_delete_own_draft_removes_the_media(self):
        d = self.draft().get_json()
        path = self.ctx.db.one("SELECT path FROM media")["path"]
        self.assertEqual(self.api("DELETE", "/api/v1/drafts/%d" % d["id"]).status_code, 200)
        self.assertEqual(self.ctx.db.q("SELECT * FROM posts"), [])
        self.assertFalse(os.path.exists(path))

    def test_only_drafts_can_be_deleted_through_the_api(self):
        mid = self.upload(client=self.alice)
        pid = self.add_post(mid)
        r = self.api("DELETE", "/api/v1/drafts/%d" % pid)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.post_row(pid)["status"], "scheduled")

    def test_open_draft_cap(self):
        from pauta import drafts
        old = drafts.MAX_OPEN_DRAFTS
        drafts.MAX_OPEN_DRAFTS = 1
        self.addCleanup(setattr, drafts, "MAX_OPEN_DRAFTS", old)
        self.assertEqual(self.draft().status_code, 201)
        self.assertEqual(self.draft().status_code, 409)

    def test_api_errors_are_json(self):
        r = self.api("GET", "/api/v1/nothing")
        self.assertEqual((r.status_code, r.get_json()["error"]), (404, "not_found"))
        self.assertEqual(self.api("PUT", "/api/v1/drafts").status_code, 405)


class ApiCannotConsentTests(ApiBase):
    """The deliberate rule: a token can prepare, never confirm, schedule or publish."""

    def setUp(self):
        super().setUp()
        self.d = self.draft().get_json()

    def assert_still_draft(self):
        row = self.ctx.db.one("SELECT * FROM posts WHERE id=?", (self.d["id"],))
        self.assertEqual((row["status"], row["consent_at"]), ("draft", 0))
        self.assertEqual(self.http.of("video/init/"), [])

    def test_action_routes_answer_403_with_explanation(self):
        for base in ("drafts", "posts"):
            for action in ("confirm", "schedule", "publish"):
                for method in ("POST", "PUT", "PATCH"):
                    r = self.api(method, "/api/v1/%s/%d/%s" % (base, self.d["id"], action),
                                 body={"privacy": "SELF_ONLY", "consent": "1"})
                    self.assertEqual(r.status_code, 403, (base, action, method))
                    self.assertEqual(r.get_json()["error"], "consent_required")
        self.assert_still_draft()

    def test_no_api_field_can_smuggle_a_schedule_or_consent(self):
        r = self.draft(status="scheduled", consent_at=T0, consent="1", action="schedule", privacy="SELF_ONLY")
        self.assertEqual(r.status_code, 201)
        row = self.ctx.db.one("SELECT * FROM posts WHERE id=?", (r.get_json()["id"],))
        self.assertEqual((row["status"], row["consent_at"]), ("draft", 0))
        self.assertNotIn("privacy_level", json.loads(row["settings"]))

    def test_web_confirm_needs_a_browser_session_not_a_token(self):
        c = self.app.test_client()
        r = c.post("/drafts/%d/confirm" % self.d["id"], data=self.good_form(action="schedule"),
                   headers={"Authorization": "Bearer " + self.token})
        self.assertEqual(r.status_code, 403)
        self.assert_still_draft()

    def test_scheduler_never_publishes_a_draft(self):
        self.ctx.db.x("UPDATE posts SET scheduled_at=?, next_attempt_at=?", (T0 - 100, T0 - 100))
        self.clock.advance(3600)
        self.ctx.publisher.tick()
        self.assertEqual(self.ctx.publisher.process_post(self.d["id"]), None)
        self.assert_still_draft()
