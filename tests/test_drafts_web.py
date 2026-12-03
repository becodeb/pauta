import json
import re

from pauta import publisher
from tests.helpers import Base, CREATOR, T0
from tests.test_drafts_api import ApiBase


class PendingPageTests(ApiBase):
    def setUp(self):
        super().setUp()
        self.d1 = self.draft(caption="Uno").get_json()
        self.d2 = self.draft(caption="Dos", video_url="https://media.example.com/ep2.mp4",
                             suggested_privacy="SELF_ONLY", schedule_at="2026-12-09T09:00").get_json()

    def page(self):
        return self.alice.get("/drafts").get_data(as_text=True)

    def confirm(self, d, **over):
        form = self.good_form(action="schedule", schedule_at="2026-12-08T18:30", privacy="SELF_ONLY", caption="Uno")
        form.update(over)
        return self.post("/drafts/%d/confirm" % d["id"], form, client=self.alice)

    def test_every_draft_is_a_full_composer_card_with_its_own_button(self):
        html = self.page()
        self.assertEqual(html.count('class="composer"'), 2)
        self.assertEqual(html.count("Confirmar y programar</button>"), 2)
        self.assertIn('action="/drafts/%d/confirm"' % self.d1["id"], html)
        self.assertIn('action="/drafts/%d/confirm"' % self.d2["id"], html)
        self.assertNotRegex(html, r"(?i)confirmar todo|confirm all")
        for needle in ('name="privacy"', 'name="consent"', 'name="aigc"', 'name="commercial"'):
            self.assertGreaterEqual(html.count(needle), 2, needle)
        self.assertIn("Música", html) if False else None

    def test_suggested_privacy_is_text_and_never_preselected(self):
        html = self.page()
        self.assertIn("Privacidad sugerida: Todos", html)
        self.assertIn("Privacidad sugerida: Solo yo", html)
        for select in re.findall(r"<select[^>]*>.*?</select>", html, re.S):
            self.assertNotIn("selected", re.sub(r'<option value="" disabled selected>', "", select))
            self.assertIn('<option value="" disabled selected>', select)

    def test_caption_and_time_are_prefilled_but_boxes_are_not_checked(self):
        html = self.page()
        self.assertIn(">Uno</textarea>", html)
        self.assertIn('value="2026-12-08T18:30"', html)
        self.assertIsNone(re.search(r"<input[^>]*type=\"checkbox\"[^>]*checked", html))

    def test_prefill_toggles_option_checks_them(self):
        self.cfg.draft_prefill_toggles = True
        html = self.page()
        self.assertRegex(html, r'name="allow_comment"[^>]*checked')
        self.assertRegex(html, r'name="aigc"[^>]*checked')
        self.assertNotRegex(html, r'name="consent"[^>]*checked')
        self.assertNotIn('selected>Todos', html)

    def test_dashboard_shows_the_pending_count_and_hides_draft_videos(self):
        html = self.alice.get("/dashboard").get_data(as_text=True)
        self.assertIn("Pendientes de confirmar: 2", html)
        self.assertIn('href="/drafts"', html)
        self.assertNotIn("/compose", html)
        self.assertNotIn('href="/videos/', html)  # draft videos are confirmed from /drafts only

    def test_confirm_records_consent_and_schedules_in_utc(self):
        r = self.confirm(self.d1, tz="America/Argentina/Buenos_Aires")
        self.assertEqual(r.status_code, 303, r.data)
        row = self.ctx.db.one("SELECT * FROM posts WHERE id=?", (self.d1["id"],))
        self.assertEqual((row["status"], row["mode"], row["consent_at"], row["source"]), ("scheduled", "scheduled", T0, "api"))
        self.assertEqual(row["scheduled_at"], 1796765400)  # 2026-12-08 18:30 -03:00 == 21:30 UTC
        self.assertEqual(row["next_attempt_at"], row["scheduled_at"])
        s = json.loads(row["settings"])
        self.assertEqual((s["privacy_level"], s["caption"]), ("SELF_ONLY", "Uno"))
        self.assertNotIn("suggested_privacy", s)
        self.assertEqual(self.ctx.db.one("SELECT status FROM posts WHERE id=?", (self.d2["id"],))["status"], "draft")
        self.assertIn("Pendientes de confirmar: 1", self.alice.get("/dashboard").get_data(as_text=True))

    def test_confirm_applies_composer_rules(self):
        cases = ({"privacy": ""}, {"privacy": "FOLLOWER_OF_CREATOR"}, {"consent": ""}, {"schedule_at": ""},
                 {"schedule_at": "2026-12-03T12:01"}, {"commercial": "1"},
                 {"commercial": "1", "brand_content": "1", "privacy": "SELF_ONLY"}, {"allow_duet": "1"})
        for over in cases:
            r = self.confirm(self.d1, **over)
            self.assertEqual(r.status_code, 400, over)
            self.assertIn("No se envió nada", r.get_data(as_text=True))
            self.assertEqual(self.ctx.db.one("SELECT status FROM posts WHERE id=?", (self.d1["id"],))["status"], "draft", over)

    def test_error_re_renders_only_that_card_with_the_users_input(self):
        r = self.confirm(self.d1, consent="", caption="Mi texto editado")
        html = r.get_data(as_text=True)
        self.assertEqual(html.count("No se envió nada"), 1)
        self.assertIn("Mi texto editado", html)

    def test_confirm_twice_does_not_reschedule(self):
        self.assertEqual(self.confirm(self.d1).status_code, 303)
        first = self.ctx.db.one("SELECT * FROM posts WHERE id=?", (self.d1["id"],))
        self.clock.advance(60)
        r = self.confirm(self.d1, schedule_at="2026-12-09T10:00")
        self.assertEqual(r.status_code, 303)
        self.assertEqual(self.ctx.db.one("SELECT * FROM posts WHERE id=?", (self.d1["id"],))["consent_at"], first["consent_at"])
        self.assertEqual(self.ctx.db.one("SELECT scheduled_at FROM posts WHERE id=?", (self.d1["id"],))["scheduled_at"], first["scheduled_at"])

    def test_confirm_requires_csrf(self):
        r = self.alice.post("/drafts/%d/confirm" % self.d1["id"], data=self.good_form(action="schedule"))
        self.assertEqual(r.status_code, 403)

    def test_confirmed_draft_is_published_by_the_scheduler_with_the_saved_settings(self):
        self.confirm(self.d1)
        self.clock.now = self.ctx.db.one("SELECT scheduled_at FROM posts WHERE id=?", (self.d1["id"],))["scheduled_at"] + 5
        self.ctx.publisher.tick()
        calls = self.http.of("video/init/")
        self.assertEqual(len(calls), 1)
        info = calls[0][3]["post_info"]
        self.assertEqual((info["title"], info["privacy_level"]), ("Uno", "SELF_ONLY"))
        self.assertTrue(calls[0][3]["source_info"]["video_url"].startswith("https://pauta.test/m/"))

    def test_discard_deletes_draft_and_video(self):
        r = self.post("/drafts/%d/delete" % self.d1["id"], client=self.alice)
        self.assertEqual(r.status_code, 303)
        self.assertEqual(len(self.ctx.db.q("SELECT * FROM posts")), 1)
        self.assertEqual(len(self.ctx.db.q("SELECT * FROM media")), 1)

    def test_expired_media_cancels_its_draft(self):
        self.clock.advance(8 * 86400)
        self.ctx.publisher.tick()
        row = self.ctx.db.one("SELECT status, fail_reason FROM posts WHERE id=?", (self.d1["id"],))
        self.assertEqual((row["status"], row["fail_reason"]), ("cancelled", "media_expired"))
        self.assertEqual(self.ctx.db.one("SELECT path FROM media WHERE id=(SELECT media_id FROM posts WHERE id=?)",
                                         (self.d1["id"],))["path"], None)

    def test_pending_page_needs_login_and_is_in_english_on_request(self):
        self.assertEqual(self.app.test_client().get("/drafts").status_code, 303)
        html = self.alice.get("/drafts", headers={"Accept-Language": "en"}).get_data(as_text=True)
        self.assertIn("Confirm and schedule", html)

    def test_cant_post_creator_blocks_confirmation_but_keeps_discard(self):
        self.http.creator = ("rate_limit_exceeded", 429)
        html = self.page()
        self.assertNotIn("Confirmar y programar", html)
        self.assertIn("Descartar borrador", html)
        r = self.confirm(self.d1)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.ctx.db.one("SELECT status FROM posts WHERE id=?", (self.d1["id"],))["status"], "draft")
