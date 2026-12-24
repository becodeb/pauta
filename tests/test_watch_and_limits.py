from unittest import mock

from tests.test_drafts_api import ApiBase


class WatchTests(ApiBase):
    def setUp(self):
        super().setUp()
        self.d1 = self.draft(caption="Uno").get_json()
        self.d2 = self.draft(caption="Dos", video_url="https://media.example.com/ep2.mp4",
                             schedule_at="2026-12-07T09:00").get_json()
        self.uid = self.ctx.db.one("SELECT user_id FROM posts WHERE id=?", (self.d1["id"],))["user_id"]

    def page(self):
        return self.alice.get("/watch").get_data(as_text=True)

    def test_lists_pending_and_scheduled_but_not_cancelled_in_time_order(self):
        self.post("/approve/%d" % self.d2["id"], {"privacy": "SELF_ONLY", "consent": "1"}, client=self.alice)
        gone = self.draft(caption="Cancelado", video_url="https://media.example.com/ep3.mp4").get_json()
        self.ctx.db.x("UPDATE posts SET status='cancelled' WHERE id=?", (gone["id"],))
        html = self.page()
        self.assertEqual(html.count('class="wrow"'), 2)
        self.assertNotIn("Cancelado", html)
        self.assertLess(html.index("Dos"), html.index("Uno"))
        self.assertIn("Programado", html)
        self.assertIn("Para aprobar", html)
        self.assertEqual(html.count('preload="none"'), 2)  # loaded lazily by watch.js
        self.assertIn("controls", html)

    def test_one_tap_account_can_approve_in_place(self):
        self.cfg.one_tap_users = frozenset({self.uid})
        html = self.page()
        self.assertEqual(html.count("data-approve"), 2)
        self.assertIn("Aprobar + Público", html)
        self.assertIn("Confirmación de uso de música", html)
        self.assertEqual(html.count('data-comment="1"'), 2)
        self.assertRegex(html, r'src="/static/watch\.js\?v=[0-9a-f]{10}"')

    def test_other_accounts_are_sent_to_the_quick_list(self):
        html = self.page()
        self.assertNotIn("data-approve", html)
        self.assertIn('href="/approve#draft-%d"' % self.d1["id"], html)

    def test_needs_login(self):
        self.assertEqual(self.new_client().get("/watch").status_code, 303)


class VideoLimitTests(ApiBase):
    def test_limit_applies_unless_the_account_is_exempt(self):
        self.cfg.max_videos_per_user = 1
        self.assertEqual(self.draft().status_code, 201)
        second = self.draft(video_url="https://media.example.com/ep2.mp4")
        self.assertEqual((second.status_code, second.get_json()["error"]), (409, "media_limit"))
        uid = self.ctx.db.one("SELECT user_id FROM posts")["user_id"]
        self.cfg.unlimited_video_users = frozenset({uid})
        self.assertEqual(self.draft(video_url="https://media.example.com/ep2.mp4").status_code, 201)

    def test_low_disk_refuses_new_videos(self):
        with mock.patch.object(type(self.cfg), "disk_low", lambda self: True):
            res = self.draft()
        self.assertEqual((res.status_code, res.get_json()["error"]), (507, "disk_low"))
