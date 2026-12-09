"""T-007/T-010 core happy path: setup, sync, approval, governed MCP calls."""

from __future__ import annotations

import pytest
from fastmcp.exceptions import ToolError

pytestmark = pytest.mark.t("T-007")


@pytest.mark.t("T-010")
async def test_full_governed_flow(harness):
    # 14 mock tools discovered, all pending (disabled by default).
    pending = harness.catalog(state="pending")
    assert len(pending) == 14

    harness.approve("meta_get_meta_tickers_search")
    harness.approve("a_share_get_a_share_prices_snapshot")

    async with harness.mcp_client() as cli:
        tools = await cli.list_tools()
        visible = {t.name for t in tools}
        assert visible == {
            "meta_get_meta_tickers_search",
            "a_share_get_a_share_prices_snapshot",
        }

        # Approved read tool returns real upstream payload.
        res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
        text = res.content[0].text
        assert "600519.SH" in text
        assert "data_time" in text

        # Unapproved tool is denied by policy middleware.
        with pytest.raises(ToolError, match="POLICY_DENIED"):
            await cli.call_tool("fund_get_fund_profile_detail", {"code": "1"})

        # Bad arguments rejected against the live JSON schema (no egress).
        with pytest.raises(ToolError, match="INPUT_INVALID"):
            await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": 12345})

        # Valid snapshot carries a business data_time.
        snap = await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": "600519.SH"})
        assert "data_time" in snap.content[0].text
