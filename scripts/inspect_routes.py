"""Print every HTTP route exposed by the gateway (read-only inspection).

Useful for security reviews and acceptance evidence. No network calls, no
lifespan boot; builds the ASGI app and walks its route table.

    FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env python scripts/inspect_routes.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _walk(routes, prefix: str = ""):
    rows = []
    for route in routes:
        path = prefix + getattr(route, "path", "")
        methods = getattr(route, "methods", None)
        if methods:
            rows.append((sorted(methods - {"HEAD"}), path))
        elif path.endswith("/mcp"):
            # Streamable HTTP session endpoint (POST call, GET stream,
            # DELETE terminate); served by an ASGI app, hence no method map.
            rows.append((["DELETE", "GET", "POST"], path))
        sub = getattr(route, "routes", None)
        if sub:
            rows.extend(_walk(sub, path))
    return rows


def main() -> int:
    from app.config import get_settings
    from app.main import create_app

    settings = get_settings()
    app = create_app(settings, start_probe_loop=False)
    rows = sorted(_walk(app.routes), key=lambda r: (r[1], r[0]))
    width = max((len(",".join(m)) for m, _ in rows), default=0)
    for methods, path in rows:
        if path.startswith("/admin/static"):
            continue
        print(f"{','.join(methods):<{width}}  {path}")
    # FastMCP's auth middleware serves the OAuth discovery documents directly
    # (they are deliberately not route-table entries).
    if settings.google_client_id and settings.public_base_url.startswith("https://"):
        for doc in ("/.well-known/oauth-authorization-server",
                    "/.well-known/oauth-protected-resource/mcp",
                    "/authorize", "/token", "/register", "/consent"):
            print(f"{'OAUTH':<{width}}  {doc}")
    print(f"\n{len(rows)} routes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
