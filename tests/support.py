"""Shared test support: ephemeral upstream servers, gateway harness, MCP client.

Everything here is test-only infrastructure (no production code imports it).
"""

from __future__ import annotations

import os
import socket
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import uvicorn
from cryptography.fernet import Fernet
from starlette.applications import Starlette
from starlette.middleware import Middleware as StarletteMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@contextmanager
def serve_asgi(app: Starlette):
    """Run an ASGI app on a random loopback port in a background thread."""
    port = free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def build_upstream_starlette(
    apps: dict, *, required_key: str = "", block_services: set[str] | None = None
) -> Starlette:
    """Mount per-service FastMCP apps like scripts.mock_upstream, with header
    capture, optional X-api-key enforcement and optional service blocking.

    ``block_services`` makes a mounted service answer POSTs with 502, simulating
    an upstream outage without dismantling the shared test server.
    """
    from contextlib import AsyncExitStack

    block_services = block_services or set()
    sub_apps = {name: srv.http_app(path="/") for name, srv in apps.items()}
    saw: dict[str, list[dict]] = {name: [] for name in apps}

    @asynccontextmanager
    async def real_lifespan(_app):
        # Starlette does not run Mounted sub-app lifespans; enter each FastMCP
        # lifespan explicitly so its StreamableHTTP task group initializes.
        async with AsyncExitStack() as stack:
            for sub in sub_apps.values():
                await stack.enter_async_context(sub.router.lifespan_context(sub))
            yield

    async def saw_handler(request: Request) -> JSONResponse:
        service = request.path_params["service"]
        return JSONResponse({"requests": saw.get(service, [])[-30:]})

    async def reset_handler(request: Request) -> JSONResponse:
        for v in saw.values():
            v.clear()
        return JSONResponse({"reset": True})

    async def capture(request: Request, call_next):
        first = request.url.path.strip("/").split("/")[0]
        if first in saw and request.method in {"POST", "GET", "DELETE"}:
            saw[first].append({k.lower(): v for k, v in request.headers.items()})
            if first in block_services and request.method == "POST":
                return JSONResponse(
                    {"code": 502, "message": "simulated upstream outage"},
                    status_code=502,
                )
            if (
                required_key
                and request.method == "POST"
                and request.headers.get("x-api-key") != required_key
            ):
                return JSONResponse(
                    {"code": 401, "message": "missing or bad X-api-key"},
                    status_code=401,
                )
        return await call_next(request)

    return Starlette(
        routes=[
            Route("/_saw/{service}", saw_handler, methods=["GET"]),
            Route("/_reset", reset_handler, methods=["POST", "GET"]),
            *[Mount(f"/{name}", app=sub) for name, sub in sub_apps.items()],
        ],
        lifespan=real_lifespan,
        middleware=[StarletteMiddleware(BaseHTTPMiddleware, dispatch=capture)],
    )


def make_settings(tmp_path: Path, upstream_base: str, **overrides):
    from app.config import Settings

    os.environ["FUYAO_GATEWAY_ENV"] = str(tmp_path / "gateway.env")
    s = Settings()
    object.__setattr__(s, "app_db_path", str(tmp_path / "data" / "state.sqlite3"))
    s.allow_dev_http = True
    s.allow_mock_upstreams = True
    s.dev_mcp_subject = True
    s.public_base_url = overrides.pop("public_base_url", "http://127.0.0.1:8901")
    s.mock_upstream_base = upstream_base
    s.fuyao_api_key = overrides.pop("fuyao_api_key", "mock-key")
    s.gateway_jwt_signing_key = "x" * 48
    key = Fernet.generate_key().decode()
    s.oauth_storage_fernet_key = overrides.pop("oauth_storage_fernet_key", key)
    s.backup_fernet_key = overrides.pop("backup_fernet_key", key)
    s.google_client_id = overrides.pop("google_client_id", "")
    s.google_client_secret = overrides.pop("google_client_secret", "")
    s.trusted_google_sub = overrides.pop("trusted_google_sub", "sub-trusted-001")
    s.probe_interval_seconds = 60
    s.upstream_call_timeout_seconds = overrides.pop("call_timeout", 12.0)
    s.upstream_max_concurrency = overrides.pop("global_concurrency", 4)
    # Tests exercise function, not pacing: keep the per-account inbound budget
    # high unless a test explicitly wants to assert F17 rate limiting.
    s.gateway_subject_rate_per_sec = overrides.pop("subject_rate_per_sec", 100.0)
    s.upstream_per_tool_concurrency = overrides.pop("per_tool_concurrency", 2)
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


class GatewayHarness:
    """Boots the real ASGI app in a TestClient and drives admin + MCP."""

    ADMIN_NAME = "admin"
    ADMIN_PW = "Sup3rSecret!!"

    def __init__(self, settings):
        from app.config import set_settings
        from app.main import create_app

        self.settings = settings
        set_settings(settings)
        self.app = create_app(settings, start_probe_loop=False)
        self.client = TestClient(
            self.app, base_url=settings.public_base_url or "http://127.0.0.1:8901"
        )
        self.client.__enter__()
        self.svc = self.app.state.fuyao_services

    def close(self) -> None:
        self.client.__exit__(None, None, None)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---- admin flow --------------------------------------------------------
    def setup_admin(self) -> None:
        r = self.client.post(
            "/admin/api/setup",
            json={"admin_name": self.ADMIN_NAME, "admin_password": self.ADMIN_PW},
        )
        assert r.status_code == 200, r.text

    def login(self):
        r = self.client.post(
            "/admin/login",
            data={"login_name": self.ADMIN_NAME, "password": self.ADMIN_PW},
            follow_redirects=False,
        )
        assert r.status_code == 302, r.status_code
        return self.client.cookies.get("fuyao_csrf")

    @property
    def headers(self) -> dict:
        return {"X-CSRF-Token": self.client.cookies.get("fuyao_csrf")}

    def sync(self, services=None) -> dict:
        body = {"services": services} if services else {}
        r = self.client.post("/admin/api/catalog/sync", headers=self.headers, json=body)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def catalog(self, **params) -> list[dict]:
        r = self.client.get("/admin/api/catalog", params=params or {"page_size": 100})
        assert r.status_code == 200, r.text
        return r.json()["data"]["items"]

    def tool_id(self, public_name: str) -> str:
        for t in self.catalog(page_size=100):
            if t["public_name"] == public_name:
                return t["tool_id"]
        raise KeyError(public_name)

    def approve(self, public_name: str, *, enabled: bool = True, reason: str = "只读测试批准"):
        tid = self.tool_id(public_name)
        r = self.client.put(
            f"/admin/api/policies/tools/{tid}",
            headers=self.headers,
            json={"enabled": enabled, "reason": reason},
        )
        assert r.status_code == 200, r.text
        return r.json()["data"]

    def disable_service(self, service_id: str) -> None:
        r = self.client.post(
            f"/admin/api/upstreams/{service_id}/enabled",
            headers=self.headers,
            json={"enabled": False},
        )
        assert r.status_code == 200, r.text

    def probe(self, service_id: str) -> dict:
        # Runs inside the TestClient portal loop, keeping all DB write-lock
        # usage on a single event loop (as uvicorn does in production).
        r = self.client.post(f"/admin/api/upstreams/{service_id}/probe", headers=self.headers)
        assert r.status_code in (200, 502), r.text
        return r.json()["data"]

    def status(self) -> dict:
        r = self.client.get("/admin/api/status", headers=self.headers)
        assert r.status_code == 200, r.text
        return r.json()["data"]

    # ---- MCP in-process ----------------------------------------------------
    def mcp_server(self, subject: str | None = "sub-trusted-001"):
        from app.main import build_mcp_server

        server = build_mcp_server(self.svc)
        if subject is not None:
            server.middleware[0]._subject_provider = lambda: subject
        return server

    @asynccontextmanager
    async def mcp_client(self, subject: str | None = "sub-trusted-001"):
        from fastmcp import Client
        from fastmcp.client.transports import FastMCPTransport

        transport = FastMCPTransport(self.mcp_server(subject))
        async with Client(transport) as cli:
            yield cli

    @contextmanager
    def serve_http(self):
        """Serve this app over real loopback HTTP (for header tests)."""
        with serve_asgi(self.app) as url:
            yield url
