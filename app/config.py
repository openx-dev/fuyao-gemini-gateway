"""Typed configuration loaded from environment / private env file.

Priority: real environment variables > values in the selected env file. Secrets
never live in SQLite `app_settings`. The admin settings API currently persists
non-secret values there, but the boot path does not read them back; operators
must change the private env file and restart to apply runtime configuration.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from .constants import OFFICIAL_HOST, SERVICE_IDS


def _project_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _default_data_dir() -> Path:
    # Development default keeps everything inside the project; production sets
    # APP_DB_PATH explicitly to /var/lib/fuyao-gateway.
    d = _project_root() / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=os.environ.get("FUYAO_GATEWAY_ENV", str(_project_root() / ".env")),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    public_base_url: str = Field(default="")
    fuyao_api_key: str = Field(default="")
    google_client_id: str = Field(default="")
    google_client_secret: str = Field(default="")
    gateway_jwt_signing_key: str = Field(default="")
    oauth_storage_fernet_key: str = Field(default="")
    backup_fernet_key: str = Field(default="")
    trusted_google_sub: str = Field(default="")

    app_db_path: str = Field(default="")
    tls_cert_file: str = Field(default="")
    tls_key_file: str = Field(default="")
    admin_public_origin: str = Field(default="")

    log_level: str = Field(default="INFO")
    upstream_max_concurrency: int = Field(default=4, ge=1, le=64)
    upstream_per_tool_concurrency: int = Field(default=2, ge=1, le=16)
    upstream_call_timeout_seconds: float = Field(default=12.0, gt=0, le=60)
    upstream_connect_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    audit_retention_days: int = Field(default=90, ge=1, le=3650)
    probe_interval_seconds: int = Field(default=300, ge=30, le=86400)
    # F10: when free disk space (MiB) drops below this, raise an in-app alert and
    # pause non-audit admin writes until space is recovered.
    disk_free_min_mb: int = Field(default=200, ge=0, le=100000)
    # Per-trusted-account inbound tool-call budget (PRD-F17), calls/second.
    gateway_subject_rate_per_sec: float = Field(default=2.0, gt=0, le=50)

    # Dev/test toggles. Off by default; production must never set these.
    allow_dev_http: bool = Field(default=False)
    allow_mock_upstreams: bool = Field(default=False)
    mock_upstream_base: str = Field(default="http://127.0.0.1:9100")
    # Test-only seam: authenticate MCP requests as the first trusted sub without
    # the Google OAuth dance. Requires ALLOW_DEV_HTTP and loopback. Never prod.
    dev_mcp_subject: bool = Field(default=False)

    @field_validator("allow_dev_http", "allow_mock_upstreams", "dev_mcp_subject", mode="before")
    @classmethod
    def _boolish(cls, v: object) -> bool:
        if isinstance(v, bool):
            return v
        return str(v).strip().lower() in {"1", "true", "yes", "on"}

    @field_validator("public_base_url", "admin_public_origin")
    @classmethod
    def _no_trailing_slash(cls, v: str) -> str:
        return v.rstrip("/")

    @model_validator(mode="after")
    def _validate_base_url(self) -> Settings:
        if (
            self.public_base_url
            and not self.public_base_url.startswith("https://")
            and not (self.allow_dev_http and self._is_loopback())
        ):
            raise ValueError(
                "PUBLIC_BASE_URL must be https:// (loopback http only with "
                "ALLOW_DEV_HTTP=1 for local development)"
            )
        return self

    def _is_loopback(self) -> bool:
        return self.public_base_url.startswith(
            ("http://127.0.0.1", "http://localhost", "https://127.0.0.1", "https://localhost")
        )

    # ---- derived paths ----------------------------------------------------
    @property
    def db_path(self) -> Path:
        if self.app_db_path:
            return Path(self.app_db_path)
        return _default_data_dir() / "state.sqlite3"

    @property
    def backup_dir(self) -> Path:
        d = self.db_path.parent / "backups"
        d.mkdir(parents=True, exist_ok=True)
        return d

    @property
    def key_file_path(self) -> Path:
        return self.db_path.parent / "fuyao_api_key"

    # ---- upstream allowlist ----------------------------------------------
    def upstream_url(self, service_id: str) -> str:
        """Resolve the (possibly mock) URL for a fixed service id."""
        from .constants import OFFICIAL_UPSTREAMS

        if service_id not in SERVICE_IDS:
            raise ValueError(f"unknown service_id: {service_id!r}")
        if self.allow_mock_upstreams:
            return f"{self.mock_upstream_base.rstrip('/')}/{service_id}/"
        return OFFICIAL_UPSTREAMS[service_id]

    def assert_url_allowed(self, url: str) -> None:
        """SSRF guard: only the four fixed HTTPS endpoints (or dev mock)."""
        from urllib.parse import urlparse

        p = urlparse(url)
        if self.allow_mock_upstreams:
            segments = [s for s in p.path.split("/") if s]
            if (
                p.scheme in {"http", "https"}
                and p.hostname in {"127.0.0.1", "localhost"}
                and len(segments) == 1
                and segments[0] in SERVICE_IDS
            ):
                return
        if p.scheme != "https" or p.hostname != OFFICIAL_HOST:
            raise ValueError(f"upstream URL is not in the fixed allow-list: {url!r}")
        # path must be exactly one of the four fixed /mcp/<service> URLs
        # (service ids use underscores, upstream paths use hyphens:
        # a_share -> /mcp/a-share, index -> /mcp/a-share-index).
        from .constants import OFFICIAL_UPSTREAMS

        allowed_paths = {
            tuple(seg for seg in urlparse(u).path.split("/") if seg)
            for u in OFFICIAL_UPSTREAMS.values()
        }
        parts = [s for s in p.path.split("/") if s]
        if tuple(parts) not in allowed_paths:
            raise ValueError(f"upstream path not allowed: {url!r}")

    def trusted_subs(self) -> list[str]:
        return [s.strip() for s in self.trusted_google_sub.split(",") if s.strip()]

    # ---- readiness --------------------------------------------------------
    def missing_critical_config(self) -> list[str]:
        """Return labels for missing items that force SAFE_MODE / unpublished."""
        missing: list[str] = []
        if not self.public_base_url:
            missing.append("public_base_url")
        if not self.fuyao_api_key and not self.key_file_path.exists():
            missing.append("fuyao_api_key")
        # Google OAuth bridges real Gemini traffic; it is mandatory in
        # production but exempted for the loopback dev mode (DEV_MCP_SUBJECT).
        if not self.allow_dev_http:
            if not self.google_client_id:
                missing.append("google_client_id")
            if not self.google_client_secret:
                missing.append("google_client_secret")
            # An empty allow-list is valid: the first authenticated user is
            # recorded as a candidate and approved by an administrator.
        if not self.gateway_jwt_signing_key:
            missing.append("gateway_jwt_signing_key")
        if not self.oauth_storage_fernet_key:
            missing.append("oauth_storage_fernet_key")
        if not self.backup_fernet_key:
            missing.append("backup_fernet_key")
        return missing

    def tls_available(self) -> bool:
        return bool(
            self.tls_cert_file
            and self.tls_key_file
            and Path(self.tls_cert_file).is_file()
            and Path(self.tls_key_file).is_file()
        )


def write_dev_env(**values: str) -> Path:
    """Helper used by the local dev launcher to materialize a .env file."""
    path = _project_root() / ".env"
    lines = [f"{k.upper()}={v}" for k, v in values.items()]
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write("\n".join(lines) + "\n")
    os.chmod(path, 0o600)
    return path


def temp_db_settings() -> Settings:
    """Used by tests: isolated DB under a temp dir without touching real env."""
    tmp = Path(tempfile.mkdtemp(prefix="fuyao-test-"))
    (tmp / "data").mkdir()
    os.environ.setdefault("FUYAO_GATEWAY_ENV", str(tmp / "none.env"))
    s = Settings()
    object.__setattr__(s, "app_db_path", str(tmp / "data" / "state.sqlite3"))
    return s


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings


def set_settings(settings: Settings | None) -> None:
    global _settings
    _settings = settings
