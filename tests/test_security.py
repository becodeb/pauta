import io
import json

from tests.helpers import Base, make_mp4


class CsrfTests(Base):
    def test_post_without_token_is_rejected(self):
        self.login()
        for path in ("/logout", "/videos/upload", "/videos/import", "/account/delete"):
            r = self.c.post(path, data={})
            self.assertEqual(r.status_code, 403, path)
        self.assertEqual(self.c.get("/dashboard").status_code, 200)  # still logged in

    def test_wrong_token_is_rejected(self):
        self.login()
        r = self.c.post("/logout", data={"csrf": "nope"})
        self.assertEqual(r.status_code, 403)

    def test_token_from_another_session_is_rejected(self):
        self.login()
        bob = self.login(self.new_client(), "bob")
        stolen = self.csrf(bob)
        self.assertEqual(self.c.post("/logout", data={"csrf": stolen}).status_code, 403)

    def test_foreign_origin_is_rejected_even_with_valid_token(self):
        self.login()
        r = self.c.post("/logout", data={"csrf": self.csrf()}, headers={"Origin": "https://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_own_origin_and_valid_token_pass(self):
        self.login()
        r = self.c.post("/logout", data={"csrf": self.csrf()}, headers={"Origin": "https://pauta.test"})
        self.assertEqual(r.status_code, 303)

    def test_anonymous_post_is_rejected(self):
        self.assertEqual(self.c.post("/logout", data={"csrf": "x"}).status_code, 403)

    def test_security_headers(self):
        r = self.c.get("/")
        self.assertIn("frame-ancestors 'none'", r.headers["Content-Security-Policy"])
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
        self.assertIn("Strict-Transport-Security", r.headers)


class IsolationTests(Base):
    def setUp(self):
        super().setUp()
        self.alice = self.login(self.new_client(), "alice")
        self.bob = self.login(self.new_client(), "bob")
        self.mid = self.upload(client=self.alice)

    def test_other_user_cannot_see_or_use_video(self):
        for method, path in (("get", "/videos/%s"), ("get", "/videos/%s/preview")):
            self.assertEqual(getattr(self.bob, method)(path % self.mid).status_code, 404, path)
        r = self.post("/videos/%s/post" % self.mid, self.good_form(), client=self.bob)
        self.assertEqual(r.status_code, 404)
        r = self.post("/videos/%s/delete" % self.mid, client=self.bob)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.alice.get("/videos/%s" % self.mid).status_code, 200)
        self.assertEqual(self.ctx.db.q("SELECT * FROM posts"), [])

    def test_other_user_cannot_see_or_cancel_post(self):
        r = self.post("/videos/%s/post" % self.mid, self.good_form(action="schedule", schedule_at="2026-12-05T10:00"),
                      client=self.alice)
        pid = int(r.headers["Location"].rsplit("/", 1)[-1])
        self.assertEqual(self.bob.get("/posts/%d" % pid).status_code, 404)
        self.assertEqual(self.post("/posts/%d/cancel" % pid, client=self.bob).status_code, 404)
        self.assertEqual(self.post_row(pid)["status"], "scheduled")

    def test_dashboard_and_export_only_show_own_data(self):
        self.assertIn("clip.mp4", self.alice.get("/dashboard").get_data(as_text=True))
        self.assertNotIn("clip.mp4", self.bob.get("/dashboard").get_data(as_text=True))
        data = json.loads(self.bob.get("/account/export").data)
        self.assertEqual((data["videos"], data["posts"]), ([], []))
        self.assertEqual(data["profile"]["open_id"], "bob")
        mine = json.loads(self.alice.get("/account/export").data)
        self.assertEqual(len(mine["videos"]), 1)
        self.assertNotIn("access_token", json.dumps(mine))

    def test_files_live_in_per_user_directories(self):
        row = self.ctx.db.one("SELECT * FROM media WHERE id=?", (self.mid,))
        self.assertIn("/media/%d/" % self.user_id("alice"), row["path"])


class AccountDeletionTests(Base):
    def test_delete_removes_everything_and_revokes(self):
        alice = self.login(self.new_client(), "alice")
        bob = self.login(self.new_client(), "bob")
        mid = self.upload(client=alice)
        bmid = self.upload(client=bob, name="b.mp4")
        self.post("/videos/%s/post" % mid, self.good_form(action="schedule", schedule_at="2026-12-05T10:00"), client=alice)
        path = self.ctx.db.one("SELECT path FROM media WHERE id=?", (mid,))["path"]
        r = self.post("/account/delete", {"confirm": "1"}, client=alice)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(len(self.http.of("/v2/oauth/revoke/")), 1)
        revoke_form = self.http.of("/v2/oauth/revoke/")[0][4]
        self.assertTrue(revoke_form["token"].startswith("AT-"))
        self.assertEqual(self.ctx.db.q("SELECT * FROM users WHERE open_id='alice'"), [])
        self.assertEqual(self.ctx.db.q("SELECT * FROM media WHERE user_id=?", (1,)), [])
        self.assertEqual(self.ctx.db.q("SELECT * FROM posts"), [])
        self.assertEqual(self.ctx.db.q("SELECT * FROM sessions WHERE user_id=1"), [])
        import os
        self.assertFalse(os.path.exists(path))
        self.assertEqual(alice.get("/dashboard").status_code, 303)
        # bob untouched
        self.assertEqual(bob.get("/videos/%s" % bmid).status_code, 200)

    def test_delete_needs_confirmation(self):
        self.login()
        r = self.post("/account/delete", {})
        self.assertEqual(r.status_code, 303)
        self.assertEqual(len(self.ctx.db.q("SELECT * FROM users")), 1)
        self.assertEqual(self.http.of("/v2/oauth/revoke/"), [])

    def test_delete_still_works_when_revoke_fails(self):
        self.login()
        self.http.revoke_ok = False
        r = self.post("/account/delete", {"confirm": "1"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(self.ctx.db.q("SELECT * FROM users"), [])

    def test_deleted_user_can_sign_in_again_as_new_user(self):
        self.login()
        self.post("/account/delete", {"confirm": "1"})
        self.login()
        self.assertEqual(len(self.ctx.db.q("SELECT * FROM users")), 1)


class LogHygieneTests(Base):
    def test_tokens_are_never_logged(self):
        import logging
        stream = io.StringIO()
        from pauta.logs import JsonFormatter
        h = logging.StreamHandler(stream)
        h.setFormatter(JsonFormatter())
        root = logging.getLogger()
        old = root.level
        root.addHandler(h)
        root.setLevel(logging.DEBUG)
        self.addCleanup(lambda: (root.removeHandler(h), root.setLevel(old)))
        self.login()
        mid = self.upload()
        self.post("/videos/%s/post" % mid, self.good_form())
        out = stream.getvalue()
        self.assertIn('"msg": "login"', out)
        for secret in ("AT-", "RT-", "cs", "code-alice", "s3cret-key"):
            if secret == "cs":
                self.assertNotIn('"cs"', out)
            else:
                self.assertNotIn(secret, out)

    def test_formatter_redacts_sensitive_fields(self):
        import logging
        from pauta.logs import JsonFormatter
        rec = logging.LogRecord("x", logging.INFO, "f", 1, "m", None, None)
        rec.fields = {"access_token": "abc", "post": 3}
        out = json.loads(JsonFormatter().format(rec))
        self.assertEqual(out["access_token"], "[redacted]")
        self.assertEqual(out["post"], 3)


class HealthAndLegalTests(Base):
    def test_healthz(self):
        r = self.c.get("/healthz")
        self.assertEqual((r.status_code, r.data), (200, b"ok"))

    def test_legal_pages_served_in_both_languages(self):
        for path, es, en in (("/terms", "Términos del servicio", "Terms of Service"),
                             ("/privacy", "Política de privacidad", "Privacy Policy")):
            html = self.c.get(path).get_data(as_text=True)
            self.assertIn(es, html)
            self.assertIn("becodestudio@gmail.com", html)
            self.assertIn("be/code", html)
            html = self.c.get(path, headers={"Accept-Language": "en-GB,en;q=0.8"}).get_data(as_text=True)
            self.assertIn(en, html)
        priv = self.c.get("/privacy").get_data(as_text=True)
        for needle in ("open_id", "tokens", "No vendemos", "cookies de seguimiento"):
            self.assertIn(needle, priv)
        self.assertEqual(self.c.get("/privacidad").status_code, 301)
        self.assertEqual(self.c.get("/terminos").status_code, 301)

    def test_legal_pages_are_public_and_do_not_say_draft(self):
        for path in ("/terms", "/privacy"):
            html = self.c.get(path).get_data(as_text=True).lower()
            self.assertNotIn("borrador", html)
            self.assertNotIn("draft", html)

    def test_landing_mentions_not_affiliated_and_has_login(self):
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn('href="/login"', html)
        self.assertIn("TikTok", html)
        self.assertIn("afiliada", html)

    def test_landing_explains_product_faq_and_support(self):
        html = self.c.get("/").get_data(as_text=True)
        self.assertIn("Vos confirmás cada post", html)
        self.assertIn("Preguntas frecuentes", html)
        self.assertIn('href="mailto:', html)
        self.assertIn('href="https://github.com/becodeb/pauta"', html)
        self.assertNotIn("{days}", html)
        self.assertNotIn("{email}", html)
        en = self.c.get("/", headers={"Accept-Language": "en"}).get_data(as_text=True)
        self.assertIn("You confirm every post", en)

    def test_verification_file_served_only_when_present(self):
        import os
        os.makedirs(os.path.join(self.tmp, "verify"))
        with open(os.path.join(self.tmp, "verify", "tiktokABC123.txt"), "w") as f:
            f.write("tiktok-developers-site-verification=abc")
        r = self.c.get("/tiktokABC123.txt")
        self.assertEqual(r.data, b"tiktok-developers-site-verification=abc")
        r.close()
        self.assertEqual(self.c.get("/tiktokNOPE.txt").status_code, 404)
        self.assertEqual(self.c.get("/secret_key").status_code, 404)
        self.assertEqual(self.c.get("/..%2fpauta.sqlite3").status_code, 404)
