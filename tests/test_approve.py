import json
import re

from tests.helpers import T0
from tests.test_drafts_api import ApiBase


class ApproveTests(ApiBase):
    def setUp(self):
        super().setUp()
        self.d1 = self.draft(caption="Uno").get_json()
        self.d2 = self.draft(caption="Dos", video_url="https://media.example.com/ep2.mp4",
                             schedule_at="2026-12-07T09:00").get_json()

    def page(self, client=None, **kw):
        return (client or self.alice).get("/approve", **kw).get_data(as_text=True)

    def approve(self, d, client=None, **over):
        form = {"privacy": "SELF_ONLY", "consent": "1"}
        form.update(over)
        return self.post("/approve/%d" % d["id"], form, client=client or self.alice)

    def status(self, d):
        return self.ctx.db.one("SELECT status FROM posts WHERE id=?", (d["id"],))["status"]

    def test_lists_only_my_pending_drafts_ordered_by_time(self):
        bob = self.login(self.new_client(), "bob")
        bob_token = self.make_token(bob)
        self.ctx.fetcher.urls = []
        other = self.api("POST", "/api/v1/drafts", token=bob_token,
                         body={"video_url": "https://media.example.com/b.mp4", "caption": "De Bob"}).get_json()
        done = self.draft(caption="Ya programado", video_url="https://media.example.com/ep3.mp4").get_json()
        self.assertEqual(self.approve(done).status_code, 200)
        html = self.page()
        self.assertEqual(html.count('class="arow"'), 2)
        self.assertIn("Uno", html)
        self.assertNotIn("De Bob", html)
        self.assertNotIn("Ya programado", html)
        self.assertLess(html.index("Dos"), html.index("Uno"))  # 07/12 09:00 comes before 08/12 18:30
        self.assertIn("mar 08/12 18:30", html)
        self.assertEqual(html.count("Horarios en America/Argentina/Buenos_Aires"), 1)  # the zone is stated once
        self.assertEqual(self.status(other), "draft")

    def test_header_shows_creator_and_music_sentence_before_any_button(self):
        html = self.page()
        self.assertIn("Ana", html)
        self.assertIn("@ana.videos", html)
        self.assertIn("Confirmación de uso de música", html)
        self.assertLess(html.index("Confirmación de uso de música"), html.index("data-approve"))
        self.assertEqual(html.count("Confirmación de uso de música"), 1)
        self.assertIn("Music Usage Confirmation", self.page(headers={"Accept-Language": "en"}))

    def test_creator_info_is_fetched_once_per_page(self):
        self.http.calls.clear()
        self.page()
        self.assertEqual(len(self.http.of("creator_info/query/")), 1)

    def test_no_privacy_is_preselected_and_buttons_start_disabled(self):
        html = self.page()
        self.assertEqual(html.count('aria-pressed="true"'), 0)
        self.assertEqual(html.count('aria-pressed="false"'), 6)  # 3 options x 2 rows
        self.assertEqual(len(re.findall(r'data-approve disabled', html)), 2)
        checked = re.findall(r'<input[^>]*type="checkbox"[^>]*\bchecked', html)
        self.assertEqual(len(checked), 2)  # only "AI-generated", carried from each draft
        self.assertTrue(all('name="aigc"' in c for c in checked))
        self.assertRegex(html, r'name="allow_duet" disabled')  # creator_info disables duet
        self.assertIn("puede tardar unos minutos", html)  # TikTok's processing-time notice

    def test_ai_generated_is_prechecked_only_when_the_draft_says_so(self):
        self.draft(caption="Sin IA", video_url="https://media.example.com/ep4.mp4", aigc=False)
        rows = self.page().split('class="arow"')[1:]
        sin = next(r for r in rows if "Sin IA" in r)
        self.assertNotRegex(sin, r'name="aigc"[^>]*\bchecked')
        self.assertRegex(next(r for r in rows if "Uno" in r), r'name="aigc"[^>]*\bchecked')

    def one_tap_on(self):
        uid = self.ctx.db.one("SELECT user_id FROM posts WHERE id=?", (self.d1["id"],))["user_id"]
        self.cfg.one_tap_users = frozenset({uid})

    def test_one_tap_account_gets_one_approve_public_button_and_comments_prechecked(self):
        self.one_tap_on()
        html = self.page()
        self.assertEqual(html.count("Aprobar + Público"), 2 + 1)  # one button per row, plus the consent sentence
        self.assertEqual(html.count('data-privacy="PUBLIC_TO_EVERYONE"'), 2)  # only the buttons, no chips
        self.assertNotIn('class="chip"', html)
        self.assertNotIn("data-approve disabled", html)
        self.assertEqual(len(re.findall(r'name="allow_comment"[^>]*\bchecked', html)), 2)
        self.assertNotRegex(html, r'name="allow_(duet|stitch)"[^>]*\bchecked')
        self.assertEqual(html.count("Otra privacidad"), 2)
        self.assertIn("Confirmación de uso de música", html)

    def test_one_tap_prechecks_comments_even_when_the_draft_does_not_suggest_them(self):
        self.one_tap_on()
        self.draft(caption="Sin sugerencia", video_url="https://media.example.com/ep5.mp4", allow_comment=False)
        html = self.page()
        self.assertEqual(len(re.findall(r'name="allow_comment"[^>]*\bchecked', html)), 3)

    def test_scripts_carry_a_content_version(self):
        html = self.page()
        self.assertRegex(html, r'src="/static/approve\.js\?v=[0-9a-f]{10}"')
        self.assertRegex(html, r'href="/static/pauta\.css\?v=[0-9a-f]{10}"')

    def test_other_accounts_keep_the_privacy_choice_with_nothing_preselected(self):
        html = self.page()
        self.assertNotIn("Aprobar + Público", html)
        self.assertNotRegex(html, r'name="allow_comment"[^>]*\bchecked')

    def test_one_tap_approval_posts_public_with_comments(self):
        self.one_tap_on()
        res = self.approve(self.d1, privacy="PUBLIC_TO_EVERYONE", allow_comment="1", aigc="1")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.status(self.d1), "scheduled")
        s = json.loads(self.ctx.db.one("SELECT settings FROM posts WHERE id=?", (self.d1["id"],))["settings"])
        self.assertIn("PUBLIC_TO_EVERYONE", json.dumps(s))
        self.assertIs(s["disable_comment"], False)

    def test_one_tap_needs_public_among_the_creator_options(self):
        self.one_tap_on()
        self.http.creator["privacy_level_options"] = ["SELF_ONLY"]
        html = self.page()
        self.assertNotIn("Aprobar + Público", html)

    def test_approve_without_privacy_or_with_unknown_privacy_is_rejected(self):
        for privacy in ("", "FOLLOWER_OF_CREATOR", "nope"):
            r = self.approve(self.d1, privacy=privacy)
            self.assertEqual(r.status_code, 400, privacy)
            self.assertFalse(r.get_json()["ok"])
        self.assertEqual(self.status(self.d1), "draft")

    def test_approve_without_consent_is_rejected(self):
        r = self.approve(self.d1, consent="")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.status(self.d1), "draft")

    def test_approve_rejects_settings_the_account_disables(self):
        self.assertEqual(self.approve(self.d1, allow_duet="1").status_code, 400)
        self.assertEqual(self.status(self.d1), "draft")

    def test_approve_schedules_at_the_stored_time_and_records_consent_like_the_composer(self):
        r = self.approve(self.d1, allow_comment="1", aigc="1")
        self.assertEqual(r.status_code, 200, r.data)
        self.assertTrue(r.get_json()["ok"])
        row = self.ctx.db.one("SELECT * FROM posts WHERE id=?", (self.d1["id"],))
        self.assertEqual((row["status"], row["mode"], row["consent_at"], row["source"]), ("scheduled", "scheduled", T0, "api"))
        self.assertEqual(row["tz"], "America/Argentina/Buenos_Aires")
        self.assertEqual(row["scheduled_at"], 1796765400)  # 2026-12-08 18:30 -03:00
        self.assertEqual(row["next_attempt_at"], row["scheduled_at"])
        self.assertTrue(row["consent_version"])
        s = json.loads(row["settings"])
        self.assertEqual((s["privacy_level"], s["caption"], s["is_aigc"]), ("SELF_ONLY", "Uno", True))
        self.assertEqual((s["disable_comment"], s["disable_duet"], s["disable_stitch"]), (False, True, True))
        self.assertEqual((s["brand_content_toggle"], s["brand_organic_toggle"]), (False, False))
        self.assertEqual(s["creator_username"], "ana.videos")
        self.assertEqual(self.status(self.d2), "draft")

    def test_approve_matches_the_composer_confirmation(self):
        form = self.good_form(action="schedule", schedule_at="2026-12-08T18:30", privacy="SELF_ONLY", caption="Dos",
                              tz="America/Argentina/Buenos_Aires")
        self.assertEqual(self.post("/drafts/%d/confirm" % self.d2["id"], form, client=self.alice).status_code, 303)
        self.assertEqual(self.approve(self.d1).status_code, 200)
        a, b = (json.loads(self.ctx.db.one("SELECT settings FROM posts WHERE id=?", (d["id"],))["settings"])
                for d in (self.d1, self.d2))
        self.assertEqual(set(a), set(b))
        self.assertEqual({k: v for k, v in a.items() if k != "caption"}, {k: v for k, v in b.items() if k != "caption"})

    def test_approve_twice_or_a_past_time_is_rejected(self):
        self.assertEqual(self.approve(self.d1).status_code, 200)
        self.assertEqual(self.approve(self.d1).status_code, 409)
        self.clock.advance(6 * 86400)  # the stored 07/12 09:00 draft is now in the past
        r = self.approve(self.d2)
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.status(self.d2), "draft")

    def test_other_users_post_and_unknown_post_are_rejected(self):
        bob = self.login(self.new_client(), "bob")
        r = self.approve(self.d1, client=bob)
        self.assertEqual(r.status_code, 404)
        self.assertEqual(self.approve({"id": 9999}).status_code, 404)
        self.assertEqual(self.status(self.d1), "draft")

    def test_non_draft_posts_are_rejected(self):
        media = self.ctx.db.one("SELECT media_id FROM posts WHERE id=?", (self.d1["id"],))["media_id"]
        for status in ("scheduled", "published", "failed", "cancelled"):
            pid = self.add_post(media, status=status)
            r = self.approve({"id": pid})
            self.assertEqual(r.status_code, 409, status)
            self.assertEqual(self.post_row(pid)["status"], status)

    def test_cant_post_creator_disables_approvals(self):
        self.http.creator = ("rate_limit_exceeded", 429)
        html = self.page()
        self.assertIn("Ahora no se puede publicar", html)
        self.assertNotIn('aria-pressed', html)
        self.assertEqual(len(re.findall(r'data-approve disabled', html)), 2)
        r = self.approve(self.d1)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(self.status(self.d1), "draft")

    def test_csrf_is_required_and_the_page_needs_login(self):
        r = self.alice.post("/approve/%d" % self.d1["id"], data={"privacy": "SELF_ONLY", "consent": "1"})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(self.status(self.d1), "draft")
        self.assertEqual(self.app.test_client().get("/approve").status_code, 303)
        self.assertEqual(self.app.test_client().post("/approve/%d" % self.d1["id"], data={"csrf": "x"}).status_code, 403)

    def test_nav_and_drafts_page_link_to_approve(self):
        self.assertIn('href="/approve"', self.alice.get("/dashboard").get_data(as_text=True))
        self.assertIn('href="/approve"', self.alice.get("/drafts").get_data(as_text=True))
