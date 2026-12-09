"""T-005: upstream receives ONLY the server-side X-api-key.

Drives the gateway over REAL loopback HTTP (not the in-process transport) while
a client deliberately sends Authorization/Cookie headers, then inspects what
the mock upstream actually captured on the wire.
"""

from __future__ import annotations

import httpx2 as httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport


@pytest.mark.t("T-005")
async def test_upstream_sees_only_x_api_key(harness, mock_base):
    harness.approve("a_share_get_a_share_prices_snapshot")

    # Clear any capture left by catalog sync.
    httpx.post(f"{mock_base}/_saw-reset", timeout=10)

    with harness.serve_http() as base:
        transport = StreamableHttpTransport(
            f"{base}/mcp",
            headers={
                "Authorization": "Bearer attacker-bearer-must-not-leak",
                "Cookie": "fuyao_admin=must-not-leak; sessionid=evil",
                "X-Client-Marker": "gemini-web",
            },
        )
        async with Client(transport) as cli:
            result = await cli.call_tool(
                "a_share_get_a_share_prices_snapshot", {"code": "600519.SH"}
            )
            assert not result.is_error
            assert "600519.SH" in result.content[0].text

    saw = httpx.get(f"{mock_base}/_saw/a_share", timeout=10).json()["requests"]
    assert saw, "upstream captured no requests at all"

    # Every request the upstream received: X-api-key present and correct, and
    # never any client Authorization/Cookie forwarded.
    for headers in saw:
        assert headers.get("x-api-key") == "mock-key", headers
        assert "authorization" not in headers, headers
        assert "cookie" not in headers, headers
        assert "must-not-leak" not in str(headers)
