import json
import os
import threading

from pauta import media as mediamod, publisher
from tests.helpers import Base, T0


class SchedulerBase(Base):
    def setUp(self):
        super().setUp()
        self.login()
        self.mid = self.upload()
        self.media_path = self.ctx.db.one("SELECT path FROM media")["path"]

    def due_post(self, **kw):
        return self.add_post(self.mid, when=T0 - 5, **kw)

    def tick(self):
        self.ctx.publisher.tick()


class PublishTests(SchedulerBase):
    def test_due_post_is_sent_once_with_saved_settings_and_a_signed_url(self):
        pid = self.due_post(settings={"caption": "hola", "privacy_level": "SELF_ONLY"})
        self.tick()
        calls = self.http.of("video/init/")
        self.assertEqual(len(calls), 1)
        body = calls[0][3]
        self.assertEqual(body["source_info"]["source"], "PULL_FROM_URL")
        self.assertEqual(body["post_info"]["title"], "hola")
        self.assertEqual(body["post_info"]["privacy_level"], "SELF_ONLY")
        url = body["source_info"]["video_url"]
        self.assertRegex(url, r"^https://pauta\.test/m/%s/\d+/[0-9a-f]+\.mp4$" % self.mid)
        self.assertEqual(self.c.get(url.replace("https://pauta.test", "")).status_code, 200)
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["publish_id"], row["attempts"]), ("processing", "v_pub_1", 1))

    def test_ticking_again_never_double_posts(self):
        self.due_post()
        for _ in range(3):
            self.tick()
        self.assertEqual(len(self.http.of("video/init/")), 1)

    def test_concurrent_claims_send_exactly_once(self):
        pid = self.due_post()
        results = []
        threads = [threading.Thread(target=lambda: results.append(self.ctx.publisher.process_post(pid))) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(sorted(r or "" for r in results).count("processing"), 1)
        self.assertEqual(len(self.http.of("video/init/")), 1)

    def test_future_cancelled_and_other_states_are_not_sent(self):
        self.add_post(self.mid, when=T0 + 3600)
        self.add_post(self.mid, status="cancelled", when=T0 - 5)
        self.add_post(self.mid, status="published", when=T0 - 5)
        self.add_post(self.mid, status="failed", when=T0 - 5)
        self.tick()
        self.assertEqual(self.http.of("video/init/"), [])
        self.clock.advance(3601)
        self.tick()
        self.assertEqual(len(self.http.of("video/init/")), 1)

    def test_publish_now_goes_through_the_same_claim(self):
        r = self.post("/videos/%s/post" % self.mid, self.good_form())
        self.assertEqual(r.status_code, 303)
        self.tick()
        self.assertEqual(len(self.http.of("video/init/")), 1)

    def test_privacy_no_longer_allowed_fails_without_sending(self):
        pid = self.due_post(settings={"privacy_level": "PUBLIC_TO_EVERYONE"})
        self.http.creator["privacy_level_options"] = ["SELF_ONLY"]
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["fail_reason"]), ("failed", "privacy_invalid"))
        self.assertEqual(self.http.of("video/init/"), [])

    def test_missing_media_fails(self):
        pid = self.due_post()
        os.unlink(self.media_path)
        self.tick()
        self.assertEqual(self.post_row(pid)["fail_reason"], "media_missing")

    def test_reauth_needed_fails_with_reason(self):
        pid = self.due_post()
        self.ctx.db.x("UPDATE users SET needs_reauth=1")
        self.tick()
        self.assertEqual(self.post_row(pid)["fail_reason"], "reauth_required")


class FileUploadTests(SchedulerBase):
    def test_file_upload_sends_size_then_puts_the_file(self):
        self.ctx.publisher.cfg.video_source = "file_upload"
        pid = self.due_post(settings={"caption": "hola", "privacy_level": "SELF_ONLY"})
        self.tick()
        body = self.http.of("video/init/")[0][3]
        size = __import__("os").path.getsize(self.media_path)
        self.assertEqual(body["source_info"], {"source": "FILE_UPLOAD", "video_size": size,
                                               "chunk_size": size, "total_chunk_count": 1})
        puts = [c for c in self.http.calls if c[0] == "PUT"]
        self.assertEqual(len(puts), 1)
        self.assertEqual(puts[0][2]["Content-Range"], "bytes 0-%d/%d" % (size - 1, size))
        self.assertEqual(self.post_row(pid)["status"], "processing")

    def test_failed_chunk_upload_is_retried_later(self):
        self.ctx.publisher.cfg.video_source = "file_upload"
        self.http.put_status = 500
        pid = self.due_post()
        self.tick()
        self.assertNotEqual(self.post_row(pid)["status"], "processing")


class RetryTests(SchedulerBase):
    def test_transient_error_retries_with_backoff_then_gives_up(self):
        pid = self.due_post()
        self.http.init_error = ("internal", 500)
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["attempts"], row["fail_reason"]), ("scheduled", 1, "internal"))
        self.assertEqual(row["next_attempt_at"], T0 + 60)
        self.tick()  # too early: nothing happens
        self.assertEqual(self.post_row(pid)["attempts"], 1)
        for i in range(2, publisher.MAX_ATTEMPTS + 1):
            self.clock.advance(7 * 3600)
            self.tick()
            self.assertEqual(self.post_row(pid)["attempts"], i)
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["fail_reason"]), ("failed", "internal"))
        self.clock.advance(7 * 3600)
        self.tick()
        self.assertEqual(self.post_row(pid)["attempts"], publisher.MAX_ATTEMPTS)

    def test_backoff_grows(self):
        p = self.ctx.publisher
        self.assertEqual([p._backoff(n) for n in (1, 2, 3, 4)], [60, 300, 900, 3600])

    def test_retry_then_success(self):
        pid = self.due_post()
        self.http.init_error = ("internal", 500)
        self.tick()
        self.http.init_error = None
        self.clock.advance(61)
        self.tick()
        self.assertEqual(self.post_row(pid)["status"], "processing")

    def test_definitive_rejection_is_not_retried(self):
        pid = self.due_post()
        self.http.init_error = ("spam_risk", 400)
        self.tick()
        self.clock.advance(7 * 3600)
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["fail_reason"], row["attempts"]), ("failed", "spam_risk", 1))

    def test_network_failure_after_sending_is_never_retried(self):
        pid = self.due_post()
        self.http.init_network_error = True
        self.tick()
        self.clock.advance(7 * 3600)
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["fail_reason"], row["attempts"]), ("failed", "unknown_outcome", 1))
        self.assertEqual(len(self.http.of("video/init/")), 1)  # one attempt, never a second

    def test_crash_while_publishing_is_failed_not_retried(self):
        pid = self.due_post()
        self.ctx.db.x("UPDATE posts SET status='publishing', updated_at=?, attempts=1 WHERE id=?", (T0 - 1000, pid))
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["fail_reason"]), ("failed", "unknown_outcome"))
        self.assertEqual(self.http.of("video/init/"), [])


class StatusTests(SchedulerBase):
    def sent(self):
        pid = self.due_post()
        self.tick()
        return pid

    def test_complete_records_result_and_deletes_the_video(self):
        pid = self.sent()
        self.http.status_data = {"status": "PUBLISH_COMPLETE", "publicaly_available_post_id": [123]}
        self.clock.advance(31)
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["post_ids"]), ("published", json.dumps(["123"])))
        self.assertIsNotNone(row["published_at"])
        self.assertFalse(os.path.exists(self.media_path))
        self.assertIsNotNone(self.ctx.db.one("SELECT deleted_at FROM media")["deleted_at"])

    def test_still_processing_is_polled_not_resent(self):
        pid = self.sent()
        self.clock.advance(31)
        self.tick()
        self.assertEqual(self.post_row(pid)["status"], "processing")
        self.assertEqual(len(self.http.of("video/init/")), 1)

    def test_failed_status_records_reason(self):
        pid = self.sent()
        self.http.status_data = {"status": "FAILED", "fail_reason": "duration_check_failed"}
        self.clock.advance(31)
        self.tick()
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["fail_reason"]), ("failed", "duration_check_failed"))
        self.assertTrue(os.path.exists(self.media_path))  # kept so the user can try again

    def test_pull_failure_is_retried(self):
        pid = self.sent()
        self.http.status_data = {"status": "FAILED", "fail_reason": "video_pull_failed"}
        self.clock.advance(31)
        self.tick()
        self.assertEqual(self.post_row(pid)["status"], "scheduled")

    def test_status_timeout(self):
        pid = self.sent()
        self.clock.advance(publisher.STATUS_TIMEOUT + 1)
        self.tick()
        self.assertEqual(self.post_row(pid)["fail_reason"], "status_timeout")

    def test_expired_media_is_deleted_but_not_while_a_post_is_active(self):
        self.add_post(self.mid, when=T0 + 86400 * 20)
        self.clock.advance(8 * 86400)
        self.tick()
        self.assertTrue(os.path.exists(self.media_path))
        self.ctx.db.x("UPDATE posts SET status='cancelled'")
        self.tick()
        self.assertFalse(os.path.exists(self.media_path))


class PausedAccountTests(SchedulerBase):
    def pause(self, pid):
        import dataclasses
        uid = self.post_row(pid)["user_id"]
        self.ctx.publisher.cfg = dataclasses.replace(self.ctx.publisher.cfg, paused_users=frozenset({uid}))

    def test_a_paused_account_keeps_its_due_post_scheduled_and_sends_nothing(self):
        pid = self.due_post(settings={"caption": "hola", "privacy_level": "SELF_ONLY"})
        before = self.post_row(pid)
        self.pause(pid)
        for _ in range(3):
            self.tick()
        self.assertEqual(self.http.of("video/init/"), [])
        row = self.post_row(pid)
        self.assertEqual((row["status"], row["attempts"], row["settings"], row["consent_at"]),
                         ("scheduled", before["attempts"], before["settings"], before["consent_at"]))

    def test_a_direct_claim_on_a_paused_account_is_put_back(self):
        pid = self.due_post()
        self.pause(pid)
        self.assertIsNone(self.ctx.publisher.process_post(pid))
        self.assertEqual(self.http.of("video/init/"), [])
        self.assertEqual(self.post_row(pid)["status"], "scheduled")
