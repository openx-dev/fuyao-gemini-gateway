"""F17: account-level inbound rate limit on tool calls.

A burst beyond the per-subject token bucket is rejected locally with
GATEWAY_RATE_LIMIT (HTTP 429 + retry_after) BEFORE any upstream contact; the
budget refills with time, after which calls succeed again.
"""

from __future__ import annotations

import asyncio

import httpx2 as httpx
import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from tests.support import (
    GatewayHarness,
    build_upstream_starlette,
    make_settings,
    serve_asgi,
)


def _apps() -> dict:
    apps = {sid: FastMCP(sid) for sid in ("a_share", "index", "fund", "meta")}

    @apps["meta"].tool(name="get_meta_tickers_search")
    def meta_search(keyword: str) -> dict:
        return {"request_id": "req-ok", "keyword": keyword, "matches": []}

    return apps


def _arrivals(base: str, service: str) -> int:
    return len(httpx.get(f"{base}/_saw/{service}").json()["requests"])


async def test_burst_capped_with_429_then_refills(tmp_path):
    with serve_asgi(build_upstream_starlette(_apps(), required_key="mock-key")) as url:
        # 1 call/second account budget, burst capacity 2.
        settings = make_settings(tmp_path, url, subject_rate_per_sec=1.0)
        h = GatewayHarness(settings)
        h.setup_admin()
        h.login()
        h.sync()
        h.approve("meta_get_meta_tickers_search")
        try:
            async with h.mcp_client() as cli:
                # Burst of two is allowed.
                r1 = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
                assert not r1.is_error
                r2 = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "平安"})
                assert not r2.is_error
                before = _arrivals(url, "meta")

                # Third immediate call is rejected locally.
                with pytest.raises(ToolError) as ei:
                    await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "招行"})
                assert "GATEWAY_RATE_LIMIT" in str(ei.value)
                assert "trace=trace_" in str(ei.value)
                # ...and never reached the upstream (spike protection).
                assert _arrivals(url, "meta") == before

            # Rejection is audited with HTTP 429, traceable by trace id.
            rows, total = await h.svc.auditor.list_events(event_type="TOOL_CALL", outcome="DENIED")
            assert total >= 1
            assert any(
                r["upstream_code"] == "GATEWAY_RATE_LIMIT" and r["http_status"] == 429 for r in rows
            )

            # After the bucket refills (~1s), traffic flows again.
            await asyncio.sleep(1.2)
            async with h.mcp_client() as cli:
                r3 = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "工行"})
                assert not r3.is_error
        finally:
            h.close()
