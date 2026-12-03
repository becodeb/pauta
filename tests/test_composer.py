import re
import unittest

from pauta import composer
from tests.helpers import Base, CREATOR, T0

MEDIA = {"duration": 30.0}


def form(**over):
    f = {"caption": "hola", "privacy": "SELF_ONLY", "consent": "1", "action": "now"}
    f.update(over)
    return f


def errors(creator=None, media=None, now=T0, **over):
    return composer.validate(form(**over), creator or dict(CREATOR), media or MEDIA, now, "UTC", latest=now + 5 * 86400)[3]


class ValidationTests(unittest.TestCase):
    def test_a_good_form_has_no_errors(self):
        self.assertEqual(errors(), [])

    def test_caption_limit_counts_utf16_units(self):
        self.assertEqual(errors(caption="a" * 2200), [])
        self.assertIn("caption_too_long", errors(caption="a" * 2201))
        self.assertIn("caption_too_long", errors(caption="\U0001F600" * 1101))  # 2 UTF-16 units each
        self.assertEqual(errors(caption="\U0001F600" * 1100), [])

    def test_privacy_has_no_default_and_must_be_offered(self):
        self.assertIn("privacy_invalid", errors(privacy=""))
        self.assertIn("privacy_invalid", errors(privacy="PUBLIC_TO_EVERYONE", creator=dict(CREATOR, privacy_level_options=["SELF_ONLY"])))
        self.assertIn("privacy_invalid", errors(privacy="FOLLOWER_OF_CREATOR"))
        self.assertEqual(errors(privacy="MUTUAL_FOLLOW_FRIENDS"), [])

    def test_interactions_respect_creator_settings(self):
        self.assertIn("interaction_disabled", errors(allow_duet="1"))  # CREATOR disables duets
        self.assertEqual(errors(allow_comment="1", allow_stitch="1"), [])
        s = composer.validate(form(allow_comment="1"), dict(CREATOR), MEDIA, T0)[0]
        self.assertEqual((s["disable_comment"], s["disable_duet"], s["disable_stitch"]), (False, True, True))

    def test_commercial_disclosure(self):
        self.assertIn("commercial_need", errors(commercial="1"))
        self.assertEqual(errors(commercial="1", brand_organic="1"), [])
        self.assertIn("branded_private", errors(commercial="1", brand_content="1", privacy="SELF_ONLY"))
        self.assertEqual(errors(commercial="1", brand_content="1", privacy="MUTUAL_FOLLOW_FRIENDS"), [])
        s = composer.validate(form(commercial="1", brand_organic="1", brand_content="1", privacy="MUTUAL_FOLLOW_FRIENDS"), dict(CREATOR), MEDIA, T0)[0]
        self.assertEqual((s["brand_organic_toggle"], s["brand_content_toggle"]), (True, True))
        s = composer.validate(form(brand_content="1"), dict(CREATOR), MEDIA, T0)[0]  # sub-options without the master toggle
        self.assertEqual((s["brand_organic_toggle"], s["brand_content_toggle"]), (False, False))

    def test_ai_label_is_passed_through(self):
        self.assertTrue(composer.validate(form(aigc="1"), dict(CREATOR), MEDIA, T0)[0]["is_aigc"])
        self.assertFalse(composer.validate(form(), dict(CREATOR), MEDIA, T0)[0]["is_aigc"])

    def test_consent_is_mandatory(self):
        self.assertIn("consent_required", errors(consent=""))

    def test_max_duration(self):
        self.assertIn("too_long", errors(media={"duration": 601.0}))
        self.assertEqual(errors(media={"duration": 600.0}), [])
        self.assertEqual(errors(media={"duration": None}), [])

    def test_schedule_rules_and_timezone(self):
        self.assertIn("schedule_required", errors(action="schedule"))
        self.assertIn("schedule_invalid", errors(action="schedule", schedule_at="ayer"))
        self.assertIn("schedule_past", errors(action="schedule", schedule_at="2026-12-03T12:01"))
        self.assertIn("schedule_too_far", errors(action="schedule", schedule_at="2026-12-20T12:00"))
        self.assertIn("action_invalid", errors(action="shout"))
        s, mode, when, errs = composer.validate(form(action="schedule", schedule_at="2026-12-05T18:00", tz="America/Argentina/Buenos_Aires"),
                                                dict(CREATOR), MEDIA, T0, "UTC", latest=T0 + 5 * 86400)
        self.assertEqual((errs, mode), ([], "scheduled"))
        self.assertEqual(when, composer.parse_local("2026-12-05T21:00", "UTC"))  # Buenos Aires is UTC-3

    def test_control_characters_are_stripped(self):
        s = composer.validate(form(caption="a\x00b\x07c"), dict(CREATOR), MEDIA, T0)[0]
        self.assertEqual(s["caption"], "abc")

    def test_recheck_before_publishing(self):
        s = composer.validate(form(), dict(CREATOR), MEDIA, T0)[0]
        self.assertEqual(composer.recheck(s, dict(CREATOR), MEDIA), [])
        self.assertEqual(composer.recheck(s, dict(CREATOR, privacy_level_options=["PUBLIC_TO_EVERYONE"]), MEDIA), ["privacy_invalid"])


class ComposerPageTests(Base):
    """What a TikTok reviewer sees on screen."""

    def setUp(self):
        super().setUp()
        self.login()
        self.mid = self.upload()

    def html(self, **headers):
        return self.c.get("/videos/" + self.mid, headers=headers).get_data(as_text=True)

    def test_page_shows_the_guideline_elements(self):
        h = self.html()
        self.assertIn("Ana", h)                                   # creator nickname
        self.assertIn("@ana.videos", h)
        self.assertIn("https://p16.example/a.jpg", h)             # avatar
        self.assertIn("<video", h)                                # preview
        self.assertIn('maxlength="2200"', h)                      # editable caption
        self.assertIn("Music Usage Confirmation", h)
        self.assertIn("Branded Content Policy", h)
        self.assertIn("Your brand", h)
        self.assertIn("Branded content", h)
        self.assertIn("Promotional content", h)
        self.assertIn("Paid partnership", h)
        self.assertIn('name="aigc"', h)
        self.assertIn('name="consent"', h)
        self.assertIn("tardar unos minutos en procesarse", h)     # processing notice
        self.assertIn("Publicar ahora", h)
        self.assertIn(">Programar</button>", h)

    def test_privacy_has_no_default_and_lists_only_creator_options(self):
        h = self.html()
        sel = re.search(r"<select[^>]*>.*?</select>", h, re.S).group(0)
        self.assertEqual(re.findall(r'<option value="([A-Z_]*)"', sel), ["", "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "SELF_ONLY"])
        self.assertIn('<option value="" disabled selected>', sel)
        self.assertEqual(sel.count("selected"), 1)

    def test_interaction_checkboxes_start_unchecked_and_disabled_ones_say_why(self):
        h = self.html()
        self.assertIsNone(re.search(r'<input[^>]*type="checkbox"[^>]*\bchecked', h))
        self.assertRegex(h, r'name="allow_duet"[^>]*disabled')
        self.assertNotRegex(h, r'name="allow_comment"[^>]*disabled')

    def test_english_page(self):
        h = self.html(**{"Accept-Language": "en-US,en;q=0.9"})
        self.assertIn("Post now", h)
        self.assertIn("Who can view this video?", h)

    def test_only_private_notice_before_the_audit(self):
        self.http.creator = dict(CREATOR, privacy_level_options=["SELF_ONLY"])
        self.assertIn("solo permite publicar en privado", self.html())
        self.http.creator = dict(CREATOR)
        self.assertIn("pendiente de aprobación", self.html())
        self.cfg.audited = True
        self.assertNotIn("pendiente de aprobación", self.html())

    def test_cannot_post_creator_blocks_the_form(self):
        self.http.creator = ("spam_risk_too_many_posts", 429)
        r = self.c.get("/videos/" + self.mid)
        h = r.get_data(as_text=True)
        self.assertIn("Ahora no se puede publicar", h)
        self.assertNotIn('<form id="composer"', h)

    def test_over_duration_creator_limit_is_shown_and_enforced(self):
        self.http.creator = dict(CREATOR, max_video_post_duration_sec=2)  # the test video lasts 5 s
        self.assertIn("2 s", self.html())
        r = self.post("/videos/%s/post" % self.mid, self.good_form())
        self.assertEqual(r.status_code, 400)
        self.assertEqual(self.ctx.db.q("SELECT * FROM posts"), [])

    def test_tampered_form_is_rejected_server_side(self):
        r = self.post("/videos/%s/post" % self.mid, self.good_form(privacy="PUBLIC_TO_EVERYONE", consent="", allow_duet="1"))
        self.assertEqual(r.status_code, 400)
        h = r.get_data(as_text=True)
        self.assertIn("Falta tu consentimiento", h)
        self.assertEqual(self.ctx.db.q("SELECT * FROM posts"), [])
