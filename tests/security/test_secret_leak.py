"""T-004: the raw Fuyao API key must never leave the server process."""

from __future__ import annotations

import sqlite3

import pytest

SECRET = "sk-DISTINCT-FUYAO-SECRET-9f3a"  # gitleaks:allow test-only fake credential


@pytest.mark.t("T-004")
def test_no_raw_key_in_api_pages_db_or_audit(tmp_path):
    from fastmcp import FastMCP

    from tests.support import (
        GatewayHarness,
        build_upstream_starlette,
        make_settings,
        serve_asgi,
    )

    meta = FastMCP("meta")

    @meta.tool
    def get_meta_tickers_search(keyword: str) -> dict:
        return {
            "request_id": "req-leak",
            "data_time": "2026-10-09T15:00:00+08:00",
            "matches": [["600519.SH", "贵州茅台", "SH"]],
        }

    apps = {
        "a_share": FastMCP("a_share"),
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": meta,
    }

    with serve_asgi(build_upstream_starlette(apps, required_key=SECRET)) as url:
        settings = make_settings(tmp_path, url, fuyao_api_key=SECRET)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            h.approve("meta_get_meta_tickers_search")

            import asyncio

            async def _call():
                async with h.mcp_client() as cli:
                    res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
                    return res.content[0].text

            body = asyncio.run(_call())
            assert "600519.SH" in body  # call really succeeded with the key

            # 1) every JSON API surface
            api_paths = [
                "/admin/api/status",
                "/admin/api/upstreams",
                "/admin/api/catalog?page_size=100",
                "/admin/api/audit?page_size=100",
                "/admin/api/backups",
                "/admin/api/subjects",
                "/admin/api/settings",
                "/admin/api/diagnostics",
                "/admin/api/policies/versions",
            ]
            for path in api_paths:
                text = h.client.get(path).text
                assert SECRET not in text, f"secret leaked via {path}"

            # 2) every HTML page
            for path in [
                "/admin/",
                "/admin/settings",
                "/admin/diagnostics",
                "/admin/upstreams",
                "/admin/tools",
                "/admin/audit",
                "/admin/connect",
            ]:
                text = h.client.get(path).text
                assert SECRET not in text, f"secret leaked via page {path}"

            # 3) every persisted SQLite table (full content scan)
            conn = sqlite3.connect(settings.db_path)
            try:
                tables = [
                    r[0]
                    for r in conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                ]
                for table in tables:
                    rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                    blob = repr(rows)
                    assert SECRET not in blob, f"secret persisted in table {table}"
            finally:
                conn.close()

            # 4) settings page shows only a mask, never the tail-secret itself
            html_text = h.client.get("/admin/settings").text
            assert "•" in html_text

            # 5) backups created through the API must not embed the key in metadata
            r = h.client.post("/admin/api/backups/create", headers=h.headers)
            assert r.status_code == 200
            assert SECRET not in r.text
            for enc in settings.backup_dir.glob("*.enc"):
                assert SECRET.encode() not in enc.read_bytes()
