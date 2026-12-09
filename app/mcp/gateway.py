"""Root FastMCP server assembly (M02/M06).

Builds one FastMCP server that:
- exposes Google OAuth (DCR/PKCE) at the required root paths,
- aggregates the four namespaced ProxyProviders,
- enforces the gateway policy middleware,
- is served at /mcp without doubling the path.

Capabilities beyond tools (resources/prompts/sampling/elicitation) are not
exposed: only the four read-only financial tool namespaces are mounted.
"""

from __future__ import annotations

import contextlib

from fastmcp import FastMCP

from ..constants import SERVICE_IDS
from ..registry import Services
from ..security.oauth import build_google_provider
from .guards import GatewayPolicyMiddleware


async def enabled_services_set(svc: Services) -> set[str]:
    rows = await svc.db.fetch_all("SELECT id FROM upstream_servers WHERE enabled=1")
    return {r["id"] for r in rows}


async def build_gateway(svc: Services) -> FastMCP:
    auth = build_google_provider(svc.settings, svc.kv)
    svc.upstreams.set_key(svc.secrets.get())

    async def _lifespan(app: FastMCP):
        # Providers open lazily; purge expired OAuth state on start.
        with contextlib.suppress(Exception):
            await svc.kv.purge_expired()
        yield

    enabled = await enabled_services_set(svc)
    providers = [svc.upstreams.get_provider(sid) for sid in SERVICE_IDS if sid in enabled]

    middleware = GatewayPolicyMiddleware(
        policy=svc.policy,
        allowlist=svc.allowlist,
        auditor=svc.auditor,
        resilience=svc.resilience,
        published=lambda: svc.published,
    )

    server = FastMCP(
        "fuyao-gateway",
        auth=auth,
        providers=providers,
        middleware=[middleware],
        lifespan=_lifespan,
        # Do not echo internal error details to the MCP client.
        mask_error_details=True,
    )
    return server
