"""ASGI entrypoint: compose FastMCP /mcp app with /admin and /health.

The FastMCP streamable HTTP app owns the root OAuth paths and /mcp. We append the
/admin sub-application and health routes to that same Starlette router so paths
are never doubled (no /mcp/mcp) and /.well-known stays reachable (design 2.1).

All four ProxyProviders are always attached; per-service enable/disable is
enforced by the policy middleware snapshot, so toggling a service never requires
rebuilding the ASGI app. Async boot (DB/migrate/policy reload) runs in lifespan.

Run (production)::

    uvicorn app.main:app --host 0.0.0.0 --port 443 --workers 1 \\
        --ssl-certfile fullchain.pem --ssl-keyfile privkey.pem
"""

from __future__ import annotations

import contextlib
import logging
from contextlib import asynccontextmanager

from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from .admin.app import build_admin_app
from .config import get_settings, set_settings
from .constants import SERVICE_IDS
from .health.probes import HealthMonitor, liveness, readiness
from .registry import Services, init_services, services, set_services

log = logging.getLogger("fuyao")


async def health_live(request):
    return JSONResponse(await liveness())


async def health_ready(request):
    try:
        svc = services()
    except Exception:
        return JSONResponse({"status": "NOT_READY"}, status_code=503)
    payload = await readiness(svc)
    return JSONResponse(payload, status_code=200 if payload["status"] == "READY" else 503)


def build_mcp_server(svc: Services):
    from fastmcp import FastMCP

    from .policy.guards import GatewayPolicyMiddleware
    from .security.oauth import build_google_provider

    can_oauth = bool(
        svc.settings.public_base_url.startswith("https://")
        and svc.settings.google_client_id
        and svc.settings.google_client_secret
        and svc.settings.gateway_jwt_signing_key
    )
    auth = build_google_provider(svc.settings, svc.kv) if can_oauth else None
    svc.auth_provider = auth
    svc.upstreams.set_key(svc.secrets.get())

    subject_provider = None
    if svc.settings.dev_mcp_subject and svc.settings.allow_dev_http:

        def _dev_subject() -> str | None:
            subs = svc.settings.trusted_subs()
            return subs[0] if subs else None

        subject_provider = _dev_subject

    @asynccontextmanager
    async def _lifespan(app: FastMCP):
        with contextlib.suppress(Exception):
            await svc.kv.purge_expired()
        yield

    server = FastMCP(
        "fuyao-gateway",
        auth=auth,
        providers=[svc.upstreams.get_provider(sid) for sid in SERVICE_IDS],
        middleware=[
            GatewayPolicyMiddleware(
                policy=svc.policy,
                allowlist=svc.allowlist,
                auditor=svc.auditor,
                resilience=svc.resilience,
                published=lambda: svc.published,
                subject_provider=subject_provider,
            )
        ],
        lifespan=_lifespan,
        mask_error_details=True,
    )
    return server


async def _boot(svc: Services, *, start_probe_loop: bool) -> None:
    """Async startup on the single uvicorn event loop."""
    if not svc.secrets.exists() and svc.settings.key_file_path.exists():
        svc.secrets.load_from_file()
        svc.upstreams.set_key(svc.secrets.get())
    try:
        await svc.db.connect()
        # F18: seal an encrypted snapshot before applying pending schema
        # migrations on an existing database; abort rather than migrating
        # without a rollback point. A brand-new empty database needs no backup.
        pending = await svc.db.pending_migration_versions()
        if pending and await svc.db.has_existing_data():
            if svc.fernet_backup is None:
                raise RuntimeError(
                    "pending DB migrations on an existing database but "
                    "BACKUP_FERNET_KEY is not configured"
                )
            from .storage.backup import BackupManager

            await BackupManager(svc.db, svc.settings.backup_dir, svc.fernet_backup).create_backup(
                created_by="system:pre-migration"
            )
            log.warning("pre-migration encrypted backup created before versions %s", pending)
        await svc.db.migrate()
        await svc.discovery.ensure_servers()
        await svc.kv.purge_expired()
        with contextlib.suppress(Exception):
            await HealthMonitor(svc).check_disk()
    except Exception as exc:
        svc.state = "SAFE_MODE"
        log.error("database boot failure -> SAFE_MODE: %s", type(exc).__name__)
        return

    from .startup import validate_keys

    if validate_keys(svc.settings) or not await svc.db.is_writable():
        svc.state = "SAFE_MODE"
        log.error("SAFE_MODE due to key/db problems")
        return

    missing = svc.settings.missing_critical_config()
    has_admin = await svc.admin_auth.has_admin()
    if not missing and has_admin:
        from .registry import publish_ready

        await publish_ready(svc)
        if start_probe_loop:
            svc.monitor = HealthMonitor(svc)  # type: ignore[attr-defined]
            svc.monitor.start()
        log.info("gateway READY published=%s", svc.published)
    else:
        svc.state = "SAFE_MODE" if not has_admin else "DEGRADED"
        await svc.policy.reload()
        log.warning("not published; has_admin=%s missing=%s", has_admin, len(missing))


async def _shutdown(svc: Services) -> None:
    monitor = getattr(svc, "monitor", None)
    if monitor is not None:
        with contextlib.suppress(Exception):
            await monitor.stop()
    for closer in (svc.upstreams.close, svc.db.close):
        with contextlib.suppress(Exception):
            await closer()


def create_app(settings=None, *, start_probe_loop: bool = True):
    settings = settings or get_settings()
    set_settings(settings)
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )

    svc = init_services(settings)
    if not svc.secrets.exists() and settings.key_file_path.exists():
        svc.secrets.load_from_file()
    set_services(svc)

    mcp_server = build_mcp_server(svc)
    app = mcp_server.http_app(path="/mcp")

    original_lifespan = app.router.lifespan_context

    @asynccontextmanager
    async def combined_lifespan(asgi_app):
        await _boot(svc, start_probe_loop=start_probe_loop)
        async with original_lifespan(asgi_app):
            try:
                yield
            finally:
                await _shutdown(svc)

    app.router.lifespan_context = combined_lifespan

    app.routes.append(Mount("/admin", app=build_admin_app()))
    app.routes.append(Route("/health/live", health_live, methods=["GET"]))
    app.routes.append(Route("/health/ready", health_ready, methods=["GET"]))
    app.state.fuyao_services = svc
    return app


# Module-level ASGI application for `uvicorn app.main:app`.
app = create_app()
