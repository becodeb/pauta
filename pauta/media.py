"""Video storage: uploads, import by URL (SSRF-guarded), duration sniffing and signed serving URLs."""
import hashlib
import hmac
import http.client
import ipaddress
import os
import secrets
import socket
import ssl
import struct
import time
import urllib.parse

ALLOWED = {  # mime -> extension
    "video/mp4": "mp4",
    "video/quicktime": "mov",
    "video/webm": "webm",
}
EXT_MIME = {"mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm"}
CHUNK = 1024 * 256
SIGNED_URL_TTL = 2 * 3600
MAX_REDIRECTS = 3
FETCH_TIMEOUT = 20
FETCH_DEADLINE = 15 * 60


class MediaError(Exception):
    """`code` is an i18n key suffix (media.err.<code>)."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


# ------------------------------------------------------------------ sniffing
def sniff(head):
    """Return the mime type of a video header, or None. Checks container magic bytes, not names."""
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "video/webm"
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return "video/quicktime" if head[8:12] == b"qt  " else "video/mp4"
    if len(head) >= 8 and head[4:8] in (b"moov", b"mdat", b"free", b"wide", b"skip"):
        return "video/quicktime"
    return None


def mp4_duration(path):
    """Duration in seconds from the `mvhd` atom of an MP4/MOV file, or None when it cannot be read."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            end = f.tell()
            pos = 0
            while pos + 8 <= end:
                f.seek(pos)
                size, kind = struct.unpack(">I4s", f.read(8))
                header = 8
                if size == 1:
                    size = struct.unpack(">Q", f.read(8))[0]
                    header = 16
                elif size == 0:
                    size = end - pos
                if size < header:
                    return None
                if kind == b"moov":
                    return _mvhd(f, pos + header, pos + size)
                pos += size
    except (OSError, struct.error):
        return None
    return None


def _mvhd(f, pos, end):
    while pos + 8 <= end:
        f.seek(pos)
        size, kind = struct.unpack(">I4s", f.read(8))
        if size < 8:
            return None
        if kind == b"mvhd":
            version = f.read(1)[0]
            f.read(3)
            if version == 1:
                f.read(16)
                scale, dur = struct.unpack(">IQ", f.read(12))
            else:
                f.read(8)
                scale, dur = struct.unpack(">II", f.read(8))
            return round(dur / scale, 2) if scale else None
        pos += size
    return None


# ------------------------------------------------------------------ storage
def user_dir(cfg, user_id):
    return os.path.join(cfg.media_dir, str(int(user_id)))


def new_id():
    return secrets.token_hex(16)


def save_stream(cfg, user_id, media_id, reader, cap, declared_ext=None):
    """Stream `reader.read(n)` to disk. Returns (path, mime, size). Raises MediaError."""
    d = user_dir(cfg, user_id)
    os.makedirs(d, mode=0o700, exist_ok=True)
    tmp = os.path.join(d, media_id + ".part")
    size, mime = 0, None
    try:
        with open(tmp, "wb") as out:
            while True:
                chunk = reader.read(CHUNK)
                if not chunk:
                    break
                if mime is None:
                    mime = sniff(chunk[:16])
                    if mime is None:
                        raise MediaError("not_video")
                size += len(chunk)
                if size > cap:
                    raise MediaError("too_large")
                out.write(chunk)
        if not size or mime is None:
            raise MediaError("not_video")
        path = os.path.join(d, "%s.%s" % (media_id, ALLOWED[mime]))
        os.replace(tmp, path)
        return path, mime, size
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def delete_file(path):
    if not path:
        return
    try:
        os.unlink(path)
    except OSError:
        pass


# ------------------------------------------------------------------ signed URLs
def _sig(secret, media_id, expiry):
    return hmac.new(secret.encode(), ("%s.%d" % (media_id, expiry)).encode(), hashlib.sha256).hexdigest()


def signed_path(secret, media_id, now=None, ttl=SIGNED_URL_TTL):
    expiry = int((time.time() if now is None else now) + ttl)
    return "/m/%s/%d/%s.mp4" % (media_id, expiry, _sig(secret, media_id, expiry))


def verify_signed(secret, media_id, expiry, sig, now=None):
    now = time.time() if now is None else now
    if expiry < now:
        return False
    return hmac.compare_digest(_sig(secret, media_id, expiry), sig)


# ------------------------------------------------------------------ SSRF guard
def _check_ip(addr):
    ip = ipaddress.ip_address(addr)
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if not ip.is_global or ip.is_multicast:
        raise MediaError("url_private")
    return str(ip)


def resolve_public(host, port, resolver=socket.getaddrinfo):
    """Resolve `host` and require every address to be globally routable. Returns the first address."""
    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except OSError:
        raise MediaError("url_unreachable")
    addrs = []
    for info in infos:
        addrs.append(_check_ip(info[4][0]))
    if not addrs:
        raise MediaError("url_unreachable")
    return addrs[0]


def parse_remote_url(url):
    if not url or len(url) > 2048:
        raise MediaError("url_invalid")
    parts = urllib.parse.urlsplit(url.strip())
    if parts.scheme != "https":
        raise MediaError("url_https")
    if not parts.hostname or parts.username or parts.password:
        raise MediaError("url_invalid")
    try:
        port = parts.port or 443
    except ValueError:
        raise MediaError("url_invalid")
    if port != 443:
        raise MediaError("url_invalid")
    return parts


class _PinnedHTTPS(http.client.HTTPSConnection):
    """HTTPS connection that dials a pre-validated IP while keeping SNI and certificate checks on the hostname."""

    def __init__(self, host, ip, timeout):
        super().__init__(host, 443, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


class Fetcher:
    """Opens a remote URL safely: https only, public addresses only, pinned IP, bounded redirects."""

    def __init__(self, resolver=socket.getaddrinfo):
        self.resolver = resolver

    def open(self, url):
        """Returns (response, connection). Caller must close the connection."""
        for _ in range(MAX_REDIRECTS + 1):
            parts = parse_remote_url(url)
            ip = resolve_public(parts.hostname, 443, self.resolver)
            conn = self._connect(parts.hostname, ip)
            target = parts.path or "/"
            if parts.query:
                target += "?" + parts.query
            try:
                conn.request("GET", target, headers={"Host": parts.hostname, "User-Agent": "Pauta/1.0",
                                                     "Accept": "video/*"})
                resp = conn.getresponse()
            except (OSError, http.client.HTTPException):
                conn.close()
                raise MediaError("url_unreachable")
            if resp.status in (301, 302, 303, 307, 308):
                location = resp.getheader("Location")
                conn.close()
                if not location:
                    raise MediaError("url_unreachable")
                url = urllib.parse.urljoin(url, location)
                continue
            return resp, conn
        raise MediaError("url_unreachable")

    def _connect(self, host, ip):
        return _PinnedHTTPS(host, ip, FETCH_TIMEOUT)


def import_from_url(cfg, user_id, media_id, url, fetcher=None, cap=None):
    """Download `url` into storage. Returns (path, mime, size, filename)."""
    fetcher = fetcher or Fetcher()
    cap = cap or cfg.media_max_bytes
    resp, conn = fetcher.open(url)
    try:
        if resp.status != 200:
            raise MediaError("url_status")
        ctype = (resp.getheader("Content-Type") or "").split(";")[0].strip().lower()
        if ctype not in ALLOWED:
            raise MediaError("url_type")
        length = resp.getheader("Content-Length")
        if length and length.isdigit() and int(length) > cap:
            raise MediaError("too_large")
        reader = _Deadline(resp, time.monotonic() + FETCH_DEADLINE)
        path, mime, size = save_stream(cfg, user_id, media_id, reader, cap)
    finally:
        conn.close()
    name = os.path.basename(urllib.parse.urlsplit(url).path) or "video"
    return path, mime, size, name[:120]


class _Deadline:
    def __init__(self, reader, deadline):
        self.reader, self.deadline = reader, deadline

    def read(self, n):
        if time.monotonic() > self.deadline:
            raise MediaError("url_unreachable")
        try:
            return self.reader.read(n)
        except (OSError, http.client.HTTPException):
            raise MediaError("url_unreachable")
