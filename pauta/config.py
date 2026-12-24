"""Runtime configuration, read once from environment variables."""
import os
import secrets
from dataclasses import dataclass

CONSENT_VERSION = "2026-12-03"


@dataclass
class Config:
    client_key: str = ""
    client_secret: str = ""
    base_url: str = "http://localhost:8080"
    secret_key: str = ""
    data_dir: str = "/data"
    media_max_mb: int = 300
    media_ttl_days: int = 7
    port: int = 8080
    audited: bool = False          # set TIKTOK_AUDITED=1 once TikTok approved the Direct Post audit
    max_videos_per_user: int = 10
    run_scheduler: bool = True
    contact_email: str = "becodestudio@gmail.com"
    video_source: str = "pull_from_url"  # or "file_upload" (no domain verification needed)
    draft_prefill_toggles: bool = False  # pre-check interaction/AI/commercial boxes from a draft (see README)
    one_tap_users: frozenset = frozenset()  # Pauta user ids whose quick-approval list has one "Approve + Public" button

    @property
    def redirect_uri(self):
        return self.base_url + "/callback"

    @property
    def secure_cookies(self):
        return self.base_url.startswith("https://")

    @property
    def media_dir(self):
        return os.path.join(self.data_dir, "media")

    @property
    def db_path(self):
        return os.path.join(self.data_dir, "pauta.sqlite3")

    @property
    def media_max_bytes(self):
        return self.media_max_mb * 1024 * 1024

    @classmethod
    def from_env(cls, env=None):
        e = os.environ if env is None else env
        port = int(e.get("PORT") or 8080)
        cfg = cls(
            client_key=e.get("TIKTOK_CLIENT_KEY", ""),
            client_secret=e.get("TIKTOK_CLIENT_SECRET", ""),
            base_url=(e.get("BASE_URL") or "http://localhost:%d" % port).rstrip("/"),
            secret_key=e.get("SECRET_KEY", ""),
            data_dir=e.get("DATA_DIR") or "/data",
            media_max_mb=int(e.get("MEDIA_MAX_MB") or 300),
            media_ttl_days=int(e.get("MEDIA_TTL_DAYS") or 7),
            video_source=(e.get("VIDEO_SOURCE") or "pull_from_url").lower(),
            port=port,
            audited=(e.get("TIKTOK_AUDITED", "").lower() in ("1", "true", "yes")),
            max_videos_per_user=int(e.get("MAX_VIDEOS_PER_USER") or 10),
            run_scheduler=(e.get("PAUTA_SCHEDULER", "1").lower() not in ("0", "false", "no")),
            contact_email=e.get("CONTACT_EMAIL") or "becodestudio@gmail.com",
            draft_prefill_toggles=(e.get("DRAFT_PREFILL_TOGGLES", "").lower() in ("1", "true", "yes")),
            one_tap_users=frozenset(int(x) for x in (e.get("ONE_TAP_USERS") or "").replace(" ", "").split(",") if x.isdigit()),
        )
        return cfg

    def ensure_secret(self):
        """Use SECRET_KEY, else create and persist one under DATA_DIR (so signed URLs survive restarts)."""
        if self.secret_key:
            return
        os.makedirs(self.data_dir, exist_ok=True)
        path = os.path.join(self.data_dir, "secret_key")
        try:
            with open(path, encoding="ascii") as f:
                self.secret_key = f.read().strip()
        except OSError:
            self.secret_key = secrets.token_urlsafe(48)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="ascii") as f:
                f.write(self.secret_key)
