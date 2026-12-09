"""In-process service container shared by MCP middleware and admin routes.

Single worker process, so a module-level registry is sufficient and avoids any
external state store. Initialised once in the ASGI lifespan.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .catalog.discovery import CatalogDiscovery
from .config import Settings
from .mcp.resilience import ResilienceHub
from .mcp.upstreams import UpstreamManager
from .observability.audit import Auditor
from .observability.errors import GatewayError
from .policy.service import PolicyService
from .security.admin_auth import AdminAuthenticator
from .security.oauth import ManualClientManager, SubjectAllowlist
from .security.secrets import SecretStore
from .security.sqlite_kv import EncryptedSqliteKV
from .storage.db import Database


@dataclass
class Services:
    settings: Settings
    db: Database
    auditor: Auditor
    secrets: SecretStore
    kv: EncryptedSqliteKV
    allowlist: SubjectAllowlist
    resilience: ResilienceHub
    upstreams: UpstreamManager
    discovery: CatalogDiscovery
    policy: PolicyService
    admin_auth: AdminAuthenticator
    fernet_backup: Any
    state: str = "BOOTING"  # BOOTING | READY | DEGRADED | SAFE_MODE
    published: bool = False
    # F10: set by the health loop when free disk space is under the threshold;
    # mutating admin APIs then reject with DB_READONLY (audit writes continue).
    disk_low: bool = False
    # The GoogleProvider is built together with the FastMCP server (main.py);
    # None while OAuth is not configured. ManualClientManager resolves it
    # lazily so manually provisioned clients hit the same store as DCR ones.
    auth_provider: Any = None
    manual_clients: Any = None


_container: Services | None = None


def _try_fernet(key_material: str):
    if not key_material:
        return None
    try:
        from .security.secrets import fernet_from_b64

        return fernet_from_b64(key_material)
    except Exception:
        return None


def init_services(settings: Settings, *, secure_cookie: bool | None = None) -> Services:
    global _container
    db = Database(settings.db_path)
    auditor = Auditor(db)
    secrets = SecretStore.from_settings(settings)

    # Fernet material may be absent during first install / SAFE_MODE. Build
    # lazily; OAuth KV is only exercised once configuration is complete.
    oauth_fernet = _try_fernet(settings.oauth_storage_fernet_key)
    backup_fernet = _try_fernet(settings.backup_fernet_key)
    kv = EncryptedSqliteKV(db, oauth_fernet)
    allowlist = SubjectAllowlist(db, settings.trusted_subs())
    resilience = ResilienceHub(
        global_concurrency=settings.upstream_max_concurrency,
        per_tool_concurrency=settings.upstream_per_tool_concurrency,
        call_timeout=settings.upstream_call_timeout_seconds,
        connect_timeout=settings.upstream_connect_timeout_seconds,
        subject_rate_per_sec=settings.gateway_subject_rate_per_sec,
    )
    upstreams = UpstreamManager(settings, resilience)
    discovery = CatalogDiscovery(db, upstreams)
    policy = PolicyService(db)
    admin_auth = AdminAuthenticator(
        db,
        secure_cookie=settings.public_base_url.startswith("https://")
        if secure_cookie is None
        else secure_cookie,
    )
    container = Services(
        settings=settings,
        db=db,
        auditor=auditor,
        secrets=secrets,
        kv=kv,
        allowlist=allowlist,
        resilience=resilience,
        upstreams=upstreams,
        discovery=discovery,
        policy=policy,
        admin_auth=admin_auth,
        fernet_backup=backup_fernet,
    )
    container.manual_clients = ManualClientManager(db, lambda: container.auth_provider)
    _container = container
    return _container


def services() -> Services:
    if _container is None:
        raise GatewayError("CONFIG_ERROR", "服务尚未初始化")
    return _container


def set_services(svc: Services | None) -> None:
    global _container
    _container = svc


async def publish_ready(svc: Services) -> None:
    """Reload runtime policy snapshot and mark the gateway published/ready."""
    await svc.discovery.ensure_servers()
    await svc.policy.reload()
    svc.published = True
    svc.state = "READY"
