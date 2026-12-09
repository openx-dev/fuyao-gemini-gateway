"""Boot state machine: BOOTING -> READY/DEGRADED, or SAFE_MODE (design 4.2).

SAFE_MODE when critical secrets/DB are missing or the DB is unusable: only
/health/live and the limited setup/admin surface respond; MCP tool execution is
refused. A single upstream failing must never bring the whole gateway down.
"""

from __future__ import annotations

import logging

from .config import Settings
from .registry import Services, init_services, publish_ready
from .security.secrets import fernet_from_b64

log = logging.getLogger("fuyao.startup")


def validate_keys(settings: Settings) -> list[str]:
    """Fail fast on malformed Fernet/JWT material."""
    problems: list[str] = []
    if settings.oauth_storage_fernet_key:
        try:
            fernet_from_b64(settings.oauth_storage_fernet_key)
        except Exception:
            problems.append("OAUTH_STORAGE_FERNET_KEY 不是合法的 Fernet key")
    if settings.backup_fernet_key:
        try:
            fernet_from_b64(settings.backup_fernet_key)
        except Exception:
            problems.append("BACKUP_FERNET_KEY 不是合法的 Fernet key")
    if settings.gateway_jwt_signing_key and len(settings.gateway_jwt_signing_key) < 16:
        problems.append("GATEWAY_JWT_SIGNING_KEY 熵不足（至少 16 字符）")
    return problems


async def boot(settings: Settings, *, start_probe_loop: bool = True) -> Services:
    svc = init_services(settings)
    # Secret file takes over if env did not provide a key.
    if not svc.secrets.exists() and settings.key_file_path.exists():
        svc.secrets.load_from_file()
    try:
        await svc.db.connect()
        await svc.db.migrate()
        await svc.discovery.ensure_servers()
        await svc.kv.purge_expired()
    except Exception as exc:
        svc.state = "SAFE_MODE"
        log.error("database boot failure -> SAFE_MODE: %s", type(exc).__name__)
        return svc

    key_problems = validate_keys(settings)
    missing = settings.missing_critical_config()
    has_admin = await svc.admin_auth.has_admin()

    if key_problems or not await svc.db.is_writable():
        svc.state = "SAFE_MODE"
        log.error("SAFE_MODE due to key/db problems: %s", key_problems)
        return svc

    if not missing and has_admin:
        await publish_ready(svc)
        if start_probe_loop:
            from .health.probes import HealthMonitor

            svc.monitor = HealthMonitor(svc)  # type: ignore[attr-defined]
            svc.monitor.start()
        log.info("gateway READY; published=%s", svc.published)
    else:
        # Config incomplete or first install: stay unpublished (setup wizard).
        svc.state = "SAFE_MODE" if not has_admin else "DEGRADED"
        log.warning("gateway not published; missing=%s has_admin=%s", missing, has_admin)
    return svc
