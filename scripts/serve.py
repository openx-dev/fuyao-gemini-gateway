"""Production-style single-process launcher.

Loads settings from FUYAO_GATEWAY_ENV (or .env), enforces a single worker and
attaches TLS when TLS_CERT_FILE/TLS_KEY_FILE are configured. No external
process manager or reverse proxy is involved.

Examples:
    FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
        python scripts/serve.py --host 0.0.0.0 --port 8443
    GATEWAY_PORT=443 python scripts/serve.py
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import uvicorn


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Fuyao Gemini Gateway")
    parser.add_argument("--host", default=os.environ.get("GATEWAY_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int,
                        default=int(os.environ.get("GATEWAY_PORT", "8443")))
    args = parser.parse_args()

    from app.config import get_settings

    settings = get_settings()
    log = logging.getLogger("fuyao")

    ssl_args: dict[str, str] = {}
    if settings.tls_available():
        ssl_args = {
            "ssl_certfile": settings.tls_cert_file,
            "ssl_keyfile": settings.tls_key_file,
        }
        scheme = "https"
    else:
        scheme = "http"
        if not settings.allow_dev_http:
            log.warning(
                "TLS cert/key not configured: serving plain HTTP. This is only "
                "acceptable behind a trusted local network; set TLS_CERT_FILE / "
                "TLS_KEY_FILE for production."
            )
        elif not args.host.startswith(("127.", "localhost")):
            log.warning("ALLOW_DEV_HTTP is set on a non-loopback bind (%s)", args.host)

    missing = settings.missing_critical_config()
    if missing:
        log.warning(
            "Starting in SAFE/setup mode; missing critical config: %s",
            ", ".join(missing),
        )
        log.warning("Open %s://%s:%d/admin/setup to finish installation",
                    scheme, "127.0.0.1" if args.host == "0.0.0.0" else args.host,
                    args.port)

    # workers=1 is a hard requirement: in-memory policy snapshot, breaker state
    # and the single SQLite writer all assume one process.
    config = uvicorn.Config(
        "app.main:app",
        host=args.host,
        port=args.port,
        workers=1,
        log_level=settings.log_level.lower(),
        **ssl_args,
    )
    server = uvicorn.Server(config)
    print(f"Fuyao Gemini Gateway on {scheme}://{args.host}:{args.port}", flush=True)
    server.run()


if __name__ == "__main__":
    main()
