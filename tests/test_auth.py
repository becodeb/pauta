import urllib.parse

from tests.helpers import Base


class AuthTests(Base):
    def start(self):
        r = self.c.get("/login")
        self.assertEqual(r.status_code, 302)
        loc = r.headers["Location"]
        self.assertTrue(loc.startswith("https://www.tiktok.com/v2/auth/authorize/"))
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(loc).query)
        self.assertEqual(q["scope"], ["user.info.basic,video.upload,video.publish"])
        self.assertEqual(q["redirect_uri"], ["https://pauta.test/callback"])
        self.assertEqual(q["client_key"], ["ck"])
        self.assertGreaterEqual(len(q["state"][0]), 24)
        return q["state"][0]

    def test_state_is_random_per_login(self):
        self.assertNotEqual(self.start(), self.start())

    def test_successful_login_sets_hardened_cookie_and_stores_tokens(self):
        state = self.start()
        r = self.c.get("/callback", query_string={"state": state, "code": "code-alice"})
        self.assertEqual((r.status_code, r.headers["Location"]), (303, "/dashboard"))
        cookie = [h for h in r.headers.getlist("Set-Cookie") if h.startswith("pauta_sid=")][0]
        for part in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(part, cookie)
        u = self.ctx.db.one("SELECT * FROM users WHERE open_id='alice'")
        self.assertEqual(u["display_name"], "Ana")
        self.assertTrue(u["access_token"].startswith("AT-") and u["refresh_token"].startswith("RT-"))
        self.assertEqual(self.c.get("/dashboard").status_code, 200)

    def test_missing_forged_and_mismatched_state_rejected(self):
        state = self.start()
        for params in ({"code": "code-x"}, {"state": "forged", "code": "code-x"}):
            r = self.c.get("/callback", query_string=params)
            self.assertIn("login.state", r.headers["Location"])
        # state from another browser: cookie does not match
        other = self.new_client()
        r = other.get("/callback", query_string={"state": state, "code": "code-x"})
        self.assertIn("login.state", r.headers["Location"])
        self.assertEqual(self.ctx.db.q("SELECT * FROM users"), [])
        self.assertEqual(self.http.of("/v2/oauth/token/"), [])

    def test_state_is_single_use(self):
        state = self.start()
        self.assertEqual(self.c.get("/callback", query_string={"state": state, "code": "code-a"}).status_code, 303)
        r = self.c.get("/callback", query_string={"state": state, "code": "code-a"})
        self.assertIn("login.state", r.headers["Location"])

    def test_state_expires(self):
        state = self.start()
        self.clock.advance(601)
        r = self.c.get("/callback", query_string={"state": state, "code": "code-a"})
        self.assertIn("login.state", r.headers["Location"])

    def test_user_denies_access(self):
        state = self.start()
        r = self.c.get("/callback", query_string={"state": state, "error": "access_denied"})
        self.assertIn("login.cancelled", r.headers["Location"])
        self.assertEqual(self.ctx.db.q("SELECT * FROM users"), [])

    def test_missing_scope_rejected(self):
        self.http.scope = "user.info.basic"
        state = self.start()
        r = self.c.get("/callback", query_string={"state": state, "code": "code-a"})
        self.assertIn("login.scope", r.headers["Location"])
        self.assertEqual(self.ctx.db.q("SELECT * FROM users"), [])

    def test_relogin_keeps_one_user_and_rotates_session(self):
        self.login()
        first = self.c.get_cookie("pauta_sid").value
        self.login()
        self.assertEqual(len(self.ctx.db.q("SELECT * FROM users")), 1)
        self.assertNotEqual(first, self.c.get_cookie("pauta_sid").value)

    def test_login_error_message_is_whitelisted(self):
        html = self.c.get("/?e=login.state").get_data(as_text=True)
        self.assertIn('role="alert"', html)
        html = self.c.get("/?e=<script>").get_data(as_text=True)
        self.assertNotIn("<script>", html)

    def test_logout_ends_session(self):
        self.login()
        self.post("/logout")
        self.assertEqual(self.c.get("/dashboard").status_code, 303)

    def test_dashboard_requires_login(self):
        r = self.c.get("/dashboard")
        self.assertEqual((r.status_code, r.headers["Location"]), (303, "/"))

    def test_login_without_credentials_configured(self):
        self.cfg.client_key = ""
        r = self.c.get("/login")
        self.assertIn("login.notconfigured", r.headers["Location"])


class TokenTests(Base):
    def test_refresh_rotates_refresh_token(self):
        self.login()
        uid = self.user_id()
        old = self.ctx.db.one("SELECT * FROM users WHERE id=?", (uid,))
        self.clock.advance(86400 - 100)  # inside the refresh margin
        token = self.ctx.tiktok.access_token(uid)
        new = self.ctx.db.one("SELECT * FROM users WHERE id=?", (uid,))
        self.assertNotEqual(new["refresh_token"], old["refresh_token"])
        self.assertEqual(token, new["access_token"])
        self.assertGreater(new["access_expires_at"], self.clock())

    def test_valid_token_is_not_refreshed(self):
        self.login()
        n = len(self.http.of("/v2/oauth/token/"))
        self.ctx.tiktok.access_token(self.user_id())
        self.assertEqual(len(self.http.of("/v2/oauth/token/")), n)

    def test_invalid_grant_marks_reauth(self):
        from pauta.tiktok import ReauthRequired
        self.login()
        self.clock.advance(86400)
        self.http.refresh_error = "invalid_grant"
        with self.assertRaises(ReauthRequired):
            self.ctx.tiktok.access_token(self.user_id())
        self.assertEqual(self.ctx.db.one("SELECT needs_reauth FROM users")[0], 1)
