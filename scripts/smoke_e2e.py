"""End-to-end smoke against local mock upstreams (no Google/real key needed).

Boots the real ASGI app (lifespan) with mock settings, drives the admin setup +
catalog + policy flow over HTTP, then drives MCP tools/list and tools/call over
the in-process client using the dev subject seam. Prints a PASS/FAIL summary.
"""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from cryptography.fernet import Fernet
from starlette.testclient import TestClient


def build_settings():
    from app.config import Settings

    tmp = Path(tempfile.mkdtemp(prefix="fuyao-smoke-"))
    (tmp / "data").mkdir()
    os.environ["FUYAO_GATEWAY_ENV"] = str(tmp / "x.env")
    s = Settings()
    object.__setattr__(s, "app_db_path", str(tmp / "data" / "state.sqlite3"))
    s.allow_dev_http = True
    s.allow_mock_upstreams = True
    s.dev_mcp_subject = True
    s.public_base_url = "http://127.0.0.1:8901"
    s.mock_upstream_base = "http://127.0.0.1:9100"
    s.fuyao_api_key = "mock-key"
    s.gateway_jwt_signing_key = "x" * 48
    key = Fernet.generate_key().decode()
    s.oauth_storage_fernet_key = key
    s.backup_fernet_key = key
    s.google_client_id = ""  # incomplete oauth, but dev subject seam is used
    s.google_client_secret = ""
    s.trusted_google_sub = "sub-trusted-001"
    s.probe_interval_seconds = 60
    return s


def main() -> None:
    settings = build_settings()
    from app.config import set_settings
    from app.main import create_app

    set_settings(settings)
    app = create_app(settings, start_probe_loop=False)
    results: list[tuple[str, bool, str]] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        results.append((name, bool(cond), detail))
        print(f"[{'PASS' if cond else 'FAIL'}] {name} {detail}")

    with TestClient(app, base_url="http://127.0.0.1:8901") as c:
        # health
        r = c.get("/health/live")
        check("liveness 200", r.status_code == 200)
        r = c.get("/admin/setup")
        check("setup page before install", r.status_code == 200)
        # setup probe hits mock upstreams
        r = c.post("/admin/api/setup-probe/meta")
        check("setup probe meta UP", r.status_code == 200 and r.json()["data"]["status"] == "UP",
              str(r.json().get("data")))
        # create admin
        r = c.post("/admin/api/setup", json={"admin_name": "admin",
                                             "admin_password": "Sup3rSecret!!"})
        check("setup create admin", r.status_code == 200 and r.json()["ok"], r.text[:120])
        # after setup, setup-probe disabled
        r = c.post("/admin/api/setup-probe/meta")
        check("setup-probe disabled after install", r.status_code == 400)
        # protected admin redirects to login
        r = c.get("/admin/api/status", follow_redirects=False)
        check("api 401 without session", r.status_code == 401)
        # login via form (sets cookies)
        r = c.post("/admin/login", data={"login_name": "admin",
                                         "password": "Sup3rSecret!!"},
                   follow_redirects=False)
        check("admin login 302", r.status_code == 302)
        csrf = c.cookies.get("fuyao_csrf")
        # wrong csrf rejected
        r = c.post("/admin/api/catalog/sync", headers={"X-CSRF-Token": "bogus"})
        check("CSRF rejection 403", r.status_code == 403)
        h = {"X-CSRF-Token": csrf}
        # sync catalog
        r = c.post("/admin/api/catalog/sync", headers=h, json={})
        d = r.json()["data"]
        check("catalog sync discovered", r.status_code == 200 and d["added"] >= 14,
              f"added={d['added']}")
        # new tools not auto-approved
        r = c.get("/admin/api/catalog?state=pending")
        items = r.json()["data"]["items"]
        check("new tools pending", len(items) >= 14, f"pending={len(items)}")
        # approve meta search + a_share snapshot
        approved_names = {"meta_get_meta_tickers_search",
                          "a_share_get_a_share_prices_snapshot"}
        r = c.get("/admin/api/catalog?page_size=100")
        id_by_name = {t["public_name"]: t["tool_id"] for t in r.json()["data"]["items"]}
        for name in approved_names:
            tid = id_by_name[name]
            rr = c.put(f"/admin/api/policies/tools/{tid}", headers=h,
                       json={"enabled": True, "reason": "只读，冒烟批准"})
            check(f"approve {name}", rr.status_code == 200 and rr.json()["ok"])

        # now drive MCP via in-process client
        import asyncio

        from fastmcp import Client
        from fastmcp.client.transports import FastMCPTransport

        async def mcp_flow():
            root = app.state.fuyao_services
            transport = FastMCPTransport(_mcp_server(root))
            async with Client(transport) as cli:
                tools = await cli.list_tools()
                visible = {t.name for t in tools}
                out = {}
                out["visible"] = visible
                # approved tools visible, nothing else
                out["only_approved"] = approved_names.issubset(visible) and len(visible) == 2
                # approved call works
                res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
                out["call_text"] = res.content[0].text
                # denied tool (exists upstream, not approved) -> POLICY_DENIED
                try:
                    await cli.call_tool("fund_get_fund_profile_detail", {"code": "1"})
                    out["denied"] = False
                except Exception as e:
                    out["denied"] = "POLICY_DENIED" in str(e)
                # invalid params rejected before egress
                try:
                    await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": 12345})
                    out["invalid"] = False
                except Exception as e:
                    out["invalid"] = "INPUT_INVALID" in str(e)
                # valid snapshot call
                res2 = await cli.call_tool("a_share_get_a_share_prices_snapshot",
                                           {"code": "600519.SH"})
                out["snapshot"] = res2.content[0].text
                # rate-limit injection via FORCE429 approved? snapshot not approved
                # for that code path; tested separately.
                return out

        out = asyncio.run(mcp_flow())
        check("tools/list only approved", out.get("only_approved"),
              f"visible={sorted(out.get('visible', []))}")
        check("approved call returns real data", "600519.SH" in out.get("call_text", ""),
              out.get("call_text", "")[:80])
        check("unapproved -> POLICY_DENIED", out.get("denied"))
        check("bad params -> INPUT_INVALID", out.get("invalid"))
        check("snapshot has data_time", "data_time" in out.get("snapshot", ""))

    passed = sum(1 for _, ok, _ in results if ok)
    print(f"\n=== {passed}/{len(results)} checks passed ===")
    if passed != len(results):
        raise SystemExit(1)


def _mcp_server(services):
    from app.main import build_mcp_server
    return build_mcp_server(services)


if __name__ == "__main__":
    main()
