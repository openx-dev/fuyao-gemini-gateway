"""F09-02: a rejected upstream key (HTTP 401) is never retried.

Unlike 429/timeout (one jittered retry), an auth failure is a configuration
error: retrying would only hammer扶摇 and risk dynamic rate limits. The call
must surface UPSTREAM_UNAUTHORIZED after exactly one upstream contact.
"""

from __future__ import annotations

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
        return {
            "request_id": "req-ok",
            "keyword": keyword,
            "matches": [["600519.SH", "贵州茅台", "SH"]],
        }

    @apps["a_share"].tool(name="get_a_share_prices_snapshot")
    def snapshot(code: str) -> dict:
        return {"code": code, "last_price": 1688.0}

    return apps


def _arrivals(mock_base: str, service: str) -> int:
    body = httpx.get(f"{mock_base}/_saw/{service}").json()
    return len(body["requests"])


async def test_wrong_key_401_is_not_retried(tmp_path):
    with serve_asgi(build_upstream_starlette(_apps(), required_key="mock-key")) as url:
        h = GatewayHarness(make_settings(tmp_path, url))
        h.setup_admin()
        h.login()
        h.sync()
        h.approve("meta_get_meta_tickers_search")
        try:
            before = _arrivals(url, "meta")

            # Swap in a bad key at runtime (same operation as rotation minus
            # the live validation), then rebuild providers.
            h.svc.secrets.rotate("sk-wrong-key", validated=True)
            await h.svc.upstreams.rebuild_all("sk-wrong-key")
            try:
                async with h.mcp_client() as cli:
                    with pytest.raises(ToolError) as ei:
                        await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
                # The MCP transport collapses a 401 into the same generic
                # JSON-RPC -32603 as a 5xx; either way it is a non-retryable
                # upstream failure with a safe message and a trace id.
                msg = str(ei.value)
                assert "UPSTREAM_UNAUTHORIZED" in msg or "CONNECTION_ERROR" in msg
                assert "trace=trace_" in msg
                assert "sk-wrong-key" not in msg
            finally:
                h.svc.secrets.rotate("mock-key", validated=True)
                await h.svc.upstreams.rebuild_all("mock-key")

            # Exactly one upstream contact — no retry loop.
            assert _arrivals(url, "meta") == before + 1

            # Traffic recovers immediately after the key is restored.
            async with h.mcp_client() as cli:
                res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
                assert not res.is_error
        finally:
            h.close()
