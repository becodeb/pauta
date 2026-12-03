import io
import os
import socket
import unittest

from pauta import media as M
from tests.helpers import Base, make_mp4, T0


def resolver_for(mapping):
    def resolve(host, port, type=0):
        addr = mapping.get(host)
        if addr is None:
            raise socket.gaierror("nx")
        fam = socket.AF_INET6 if ":" in addr else socket.AF_INET
        return [(fam, socket.SOCK_STREAM, 6, "", (addr, port))]
    return resolve


class SsrfTests(unittest.TestCase):
    def check(self, url, mapping=None):
        parts = M.parse_remote_url(url)
        return M.resolve_public(parts.hostname, 443, resolver_for(({parts.hostname: "93.184.216.34"} if mapping is None else mapping)))

    def code(self, url, mapping=None):
        with self.assertRaises(M.MediaError) as cm:
            self.check(url, mapping)
        return cm.exception.code

    def test_public_https_is_accepted(self):
        self.assertEqual(self.check("https://media.example.com/a.mp4"), "93.184.216.34")

    def test_scheme_and_shape(self):
        self.assertEqual(self.code("http://media.example.com/a.mp4"), "url_https")
        self.assertEqual(self.code("ftp://media.example.com/a.mp4"), "url_https")
        self.assertEqual(self.code("file:///etc/passwd"), "url_https")
        self.assertEqual(self.code("//media.example.com/a.mp4"), "url_https")
        self.assertEqual(self.code("https://user:pw@media.example.com/a.mp4"), "url_invalid")
        self.assertEqual(self.code("https://media.example.com:8443/a.mp4"), "url_invalid")
        self.assertEqual(self.code("https:///a.mp4"), "url_invalid")
        self.assertEqual(self.code(""), "url_invalid")
        self.assertEqual(self.code("https://x.example/" + "a" * 3000), "url_invalid")

    def test_private_and_special_addresses_are_blocked(self):
        for addr in ("127.0.0.1", "10.0.0.5", "172.16.3.4", "192.168.1.1", "169.254.169.254", "0.0.0.0",
                     "100.64.0.1", "::1", "fe80::1", "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1",
                     "224.0.0.1", "192.0.2.1"):
            self.assertEqual(self.code("https://evil.example/a.mp4", {"evil.example": addr}), "url_private", addr)

    def test_literal_ip_hosts_are_checked(self):
        mp = {}
        for host in ("127.0.0.1", "[::1]", "169.254.169.254", "2130706433", "0x7f000001", "0177.0.0.1"):
            with self.assertRaises(M.MediaError):
                M.resolve_public(M.parse_remote_url("https://%s/a.mp4" % host).hostname, 443,
                                 resolver_for({"127.0.0.1": "127.0.0.1", "::1": "::1", "169.254.169.254": "169.254.169.254",
                                               "2130706433": "127.0.0.1", "0x7f000001": "127.0.0.1", "0177.0.0.1": "127.0.0.1"}))

    def test_any_private_answer_blocks_a_multi_record_host(self):
        def resolve(host, port, type=0):
            return [(socket.AF_INET, 1, 6, "", ("93.184.216.34", port)), (socket.AF_INET, 1, 6, "", ("10.0.0.1", port))]
        with self.assertRaises(M.MediaError):
            M.resolve_public("rebind.example", 443, resolve)

    def test_unresolvable_host(self):
        self.assertEqual(self.code("https://nx.example/a.mp4", {}), "url_unreachable")


class FakeResp:
    def __init__(self, status=200, headers=None, body=b""):
        self.status, self._h, self.body = status, headers or {}, io.BytesIO(body)

    def getheader(self, name, default=None):
        return self._h.get(name, default)

    def read(self, n=-1):
        return self.body.read(n)


class FakeConn:
    def __init__(self, resp):
        self.resp, self.closed, self.requests = resp, False, []

    def request(self, method, target, headers=None):
        self.requests.append((method, target, headers))

    def getresponse(self):
        return self.resp

    def close(self):
        self.closed = True


class PinnedFetcher(M.Fetcher):
    """Fetcher with scripted responses per host and a record of which IPs it would dial."""

    def __init__(self, resolver, script):
        super().__init__(resolver)
        self.script, self.dialed = script, []

    def _connect(self, host, ip):
        self.dialed.append((host, ip))
        return FakeConn(self.script[host])


class FetcherTests(unittest.TestCase):
    def test_dials_the_validated_ip(self):
        f = PinnedFetcher(resolver_for({"a.example": "93.184.216.34"}), {"a.example": FakeResp(200, {"Content-Type": "video/mp4"})})
        resp, conn = f.open("https://a.example/v.mp4?x=1")
        self.assertEqual(f.dialed, [("a.example", "93.184.216.34")])
        self.assertEqual(conn.requests[0][1], "/v.mp4?x=1")
        self.assertEqual(conn.requests[0][2]["Host"], "a.example")

    def test_private_host_is_never_dialed(self):
        f = PinnedFetcher(resolver_for({"a.example": "10.1.1.1"}), {})
        with self.assertRaises(M.MediaError) as cm:
            f.open("https://a.example/v.mp4")
        self.assertEqual((cm.exception.code, f.dialed), ("url_private", []))

    def test_redirect_to_private_target_is_blocked(self):
        f = PinnedFetcher(resolver_for({"a.example": "93.184.216.34", "internal.example": "192.168.0.9"}),
                          {"a.example": FakeResp(302, {"Location": "https://internal.example/x.mp4"})})
        with self.assertRaises(M.MediaError) as cm:
            f.open("https://a.example/v.mp4")
        self.assertEqual(cm.exception.code, "url_private")
        self.assertEqual(f.dialed, [("a.example", "93.184.216.34")])

    def test_redirect_to_http_or_metadata_is_blocked(self):
        for loc, code in (("http://a.example/x.mp4", "url_https"), ("https://169.254.169.254/latest", "url_private")):
            f = PinnedFetcher(resolver_for({"a.example": "93.184.216.34", "169.254.169.254": "169.254.169.254"}),
                              {"a.example": FakeResp(301, {"Location": loc})})
            with self.assertRaises(M.MediaError) as cm:
                f.open("https://a.example/v.mp4")
            self.assertEqual(cm.exception.code, code)

    def test_redirect_loop_is_bounded(self):
        f = PinnedFetcher(resolver_for({"a.example": "93.184.216.34"}),
                          {"a.example": FakeResp(302, {"Location": "https://a.example/again"})})
        with self.assertRaises(M.MediaError):
            f.open("https://a.example/v.mp4")
        self.assertEqual(len(f.dialed), M.MAX_REDIRECTS + 1)


class ImportTests(Base):
    def run_import(self, resp):
        class F:
            def open(self_inner, url):
                return resp, FakeConn(resp)
        return M.import_from_url(self.cfg, 1, "m1", "https://a.example/v.mp4", fetcher=F())

    def test_import_stores_valid_video(self):
        data = make_mp4(3)
        path, mime, size, name = self.run_import(FakeResp(200, {"Content-Type": "video/mp4; charset=binary", "Content-Length": str(len(data))}, data))
        self.assertEqual((mime, size, name), ("video/mp4", len(data), "v.mp4"))
        self.assertTrue(os.path.exists(path))

    def test_content_type_checked(self):
        for ctype in ("text/html", "application/octet-stream", "image/png", ""):
            with self.assertRaises(M.MediaError) as cm:
                self.run_import(FakeResp(200, {"Content-Type": ctype}, make_mp4()))
            self.assertEqual(cm.exception.code, "url_type")

    def test_body_must_really_be_a_video(self):
        with self.assertRaises(M.MediaError) as cm:
            self.run_import(FakeResp(200, {"Content-Type": "video/mp4"}, b"<html>not a video at all</html>"))
        self.assertEqual(cm.exception.code, "not_video")
        self.assertEqual(os.listdir(os.path.join(self.cfg.media_dir, "1")), [])  # no partial file left

    def test_non_200_rejected(self):
        with self.assertRaises(M.MediaError) as cm:
            self.run_import(FakeResp(404, {"Content-Type": "video/mp4"}, make_mp4()))
        self.assertEqual(cm.exception.code, "url_status")

    def test_size_cap_by_header_and_by_streaming(self):
        cap = self.cfg.media_max_bytes
        with self.assertRaises(M.MediaError) as cm:
            self.run_import(FakeResp(200, {"Content-Type": "video/mp4", "Content-Length": str(cap + 1)}, make_mp4()))
        self.assertEqual(cm.exception.code, "too_large")
        big = make_mp4(5, pad=cap + 10)  # lying or missing Content-Length
        with self.assertRaises(M.MediaError) as cm:
            self.run_import(FakeResp(200, {"Content-Type": "video/mp4"}, big))
        self.assertEqual(cm.exception.code, "too_large")
        self.assertEqual(os.listdir(os.path.join(self.cfg.media_dir, "1")), [])

    def test_import_endpoint_reports_errors_without_creating_media(self):
        self.login()
        for url, code in (("http://x.example/a.mp4", "url_https"), ("https://127.0.0.1/a.mp4", "url_private"),
                          ("https://localhost/a.mp4", "url_private")):
            r = self.post("/videos/import", {"url": url})
            self.assertEqual(r.status_code, 303)
            self.assertEqual(r.headers["Location"], "/dashboard")
            self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [], url)


class UploadAndSniffTests(Base):
    def test_sniff(self):
        self.assertEqual(M.sniff(make_mp4()[:16]), "video/mp4")
        self.assertEqual(M.sniff(b"\x00\x00\x00\x14ftypqt  " + b"\0" * 4), "video/quicktime")
        self.assertEqual(M.sniff(b"\x1a\x45\xdf\xa3" + b"\0" * 12), "video/webm")
        self.assertIsNone(M.sniff(b"GIF89a" + b"\0" * 10))
        self.assertIsNone(M.sniff(b"MZ\x90\x00" + b"\0" * 12))

    def test_duration_from_mvhd(self):
        p = os.path.join(self.tmp, "a.mp4")
        with open(p, "wb") as f:
            f.write(make_mp4(47.6))
        self.assertAlmostEqual(M.mp4_duration(p), 47.6, places=1)
        with open(p, "wb") as f:
            f.write(b"junk")
        self.assertIsNone(M.mp4_duration(p))
        self.assertIsNone(M.mp4_duration(os.path.join(self.tmp, "missing.mp4")))

    def test_upload_records_duration_and_lists_video(self):
        self.login()
        mid = self.upload(data=make_mp4(12.5))
        row = self.ctx.db.one("SELECT * FROM media WHERE id=?", (mid,))
        self.assertAlmostEqual(row["duration"], 12.5, places=1)
        self.assertEqual(row["expires_at"], T0 + 7 * 86400)
        self.assertEqual(row["mime"], "video/mp4")
        self.assertTrue(os.path.exists(row["path"]))
        self.assertEqual(oct(os.stat(os.path.dirname(row["path"])).st_mode & 0o777), "0o700")

    def test_upload_rejects_non_video_even_with_video_name(self):
        self.login()
        r = self.post("/videos/upload", {"video": (io.BytesIO(b"<?php echo 1;"), "x.mp4")}, content_type="multipart/form-data")
        self.assertEqual(r.headers["Location"], "/dashboard")
        self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [])

    def test_upload_size_cap(self):
        self.login()
        big = make_mp4(5, pad=self.cfg.media_max_bytes + 1)
        r = self.post("/videos/upload", {"video": (io.BytesIO(big), "big.mp4")}, content_type="multipart/form-data")
        self.assertIn(r.status_code, (303, 413))
        self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [])

    def test_per_user_video_limit(self):
        self.login()
        for _ in range(3):
            self.upload()
        r = self.post("/videos/upload", {"video": (io.BytesIO(make_mp4()), "x.mp4")}, content_type="multipart/form-data")
        self.assertEqual(r.headers["Location"], "/dashboard")
        self.assertEqual(len(self.ctx.db.q("SELECT * FROM media")), 3)

    def test_delete_video_removes_file_and_row(self):
        self.login()
        mid = self.upload()
        path = self.ctx.db.one("SELECT path FROM media")["path"]
        self.post("/videos/%s/delete" % mid)
        self.assertFalse(os.path.exists(path))
        self.assertEqual(self.ctx.db.q("SELECT * FROM media"), [])

    def test_preview_requires_login_and_supports_range(self):
        self.login()
        mid = self.upload(data=make_mp4(5, pad=1000))
        r = self.c.get("/videos/%s/preview" % mid, headers={"Range": "bytes=0-9"})
        self.assertEqual(r.status_code, 206)
        self.assertEqual(r.headers["Cache-Control"], "private, no-store")
        r.close()
        self.assertEqual(self.new_client().get("/videos/%s/preview" % mid).status_code, 303)


class SignedUrlTests(Base):
    def setUp(self):
        super().setUp()
        self.login()
        self.mid = self.upload(data=make_mp4(5, pad=2000))

    def url(self, mid=None, ttl=3600):
        return M.signed_path(self.cfg.secret_key, mid or self.mid, now=self.clock(), ttl=ttl)

    def test_valid_url_serves_without_login_and_supports_range(self):
        anon = self.new_client()
        r = anon.get(self.url())
        self.assertEqual((r.status_code, r.mimetype), (200, "video/mp4"))
        r.close()
        r = anon.get(self.url(), headers={"Range": "bytes=0-99"})
        self.assertEqual((r.status_code, r.headers["Content-Range"].startswith("bytes 0-99/")), (206, True))
        r.close()
        r = anon.head(self.url())
        self.assertEqual(r.status_code, 200)

    def test_expired_url_rejected(self):
        url = self.url(ttl=60)
        self.clock.advance(61)
        self.assertEqual(self.new_client().get(url).status_code, 404)

    def test_tampered_signature_expiry_or_id_rejected(self):
        _, _, mid, exp, tail = self.url().split("/")
        sig = tail[:-4]
        anon = self.new_client()
        bad_sig = "0" * len(sig)
        self.assertEqual(anon.get("/m/%s/%s/%s.mp4" % (mid, exp, bad_sig)).status_code, 404)
        self.assertEqual(anon.get("/m/%s/%d/%s.mp4" % (mid, int(exp) + 3600, sig)).status_code, 404)
        other = self.upload(data=make_mp4(5))
        self.assertEqual(anon.get("/m/%s/%s/%s.mp4" % (other, exp, sig)).status_code, 404)
        self.assertEqual(anon.get("/m/%s/%s/%s.mp4" % (mid, exp, sig[:-1])).status_code, 404)

    def test_signature_from_another_secret_rejected(self):
        url = M.signed_path("other-secret", self.mid, now=self.clock())
        self.assertEqual(self.new_client().get(url).status_code, 404)

    def test_deleted_media_not_served(self):
        url = self.url()
        self.post("/videos/%s/delete" % self.mid)
        self.assertEqual(self.new_client().get(url).status_code, 404)

    def test_no_listing_endpoints(self):
        anon = self.new_client()
        for p in ("/m", "/m/", "/media", "/media/1", "/m/%s" % self.mid):
            self.assertEqual(anon.get(p).status_code, 404, p)
