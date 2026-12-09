"""Contract: name collision (T-008), service disable (T-009), revisions."""

from __future__ import annotations

import pytest


@pytest.mark.t("T-008")
async def test_same_tool_name_different_services_get_unique_public_names(tmp_path):
    from fastmcp import FastMCP

    from tests.support import (
        GatewayHarness,
        build_upstream_starlette,
        make_settings,
        serve_asgi,
    )

    a_share = FastMCP("a_share")
    index = FastMCP("index")

    @a_share.tool(name="ping")
    def ping_a_share() -> dict:
        return {"pong": "a_share"}

    @index.tool(name="ping")
    def ping_index() -> dict:
        return {"pong": "index"}

    apps = {"a_share": a_share, "index": index, "fund": FastMCP("fund"), "meta": FastMCP("meta")}
    with serve_asgi(build_upstream_starlette(apps)) as url:
        settings = make_settings(tmp_path, url)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            names = {t["public_name"] for t in h.catalog(page_size=100)}
            assert {"a_share_ping", "index_ping"} <= names
            h.approve("a_share_ping")
            h.approve("index_ping")
            async with h.mcp_client() as cli:
                visible = {t.name for t in await cli.list_tools()}
                assert {"a_share_ping", "index_ping"} <= visible
                r1 = await cli.call_tool("a_share_ping", {})
                r2 = await cli.call_tool("index_ping", {})
                assert "a_share" in r1.content[0].text
                assert "index" in r2.content[0].text


@pytest.mark.t("T-009")
async def test_disabling_service_hides_all_its_tools(harness):
    harness.approve("fund_get_fund_profile_detail")
    harness.approve("meta_get_meta_tickers_search")
    async with harness.mcp_client() as cli:
        before = {t.name for t in await cli.list_tools()}
        assert "fund_get_fund_profile_detail" in before

    harness.disable_service("fund")
    assert harness.svc.policy.count_for_service("fund") == 0
    async with harness.mcp_client() as cli:
        after = {t.name for t in await cli.list_tools()}
        assert "fund_get_fund_profile_detail" not in after
        assert "meta_get_meta_tickers_search" in after
        # direct call to a disabled-service tool is denied as policy
        from fastmcp.exceptions import ToolError

        with pytest.raises(ToolError, match="POLICY_DENIED"):
            await cli.call_tool("fund_get_fund_profile_detail", {"code": "1"})


async def test_policy_revisions_immutable_and_rollback(harness):
    name1 = "meta_get_meta_tickers_search"
    name2 = "a_share_get_a_share_prices_snapshot"
    r1 = harness.approve(name1)
    rev1 = r1["revision_no"]
    r2 = harness.approve(name2)
    rev2 = r2["revision_no"]
    assert rev2 > rev1

    rows, total = await harness.svc.policy.list_revisions()
    assert total >= 2
    digests = {r["revision_no"]: r["policy_sha256"] for r in rows}
    assert digests[rev1] != digests[rev2]

    # disable one tool, then rollback to the revision where only name1 existed
    harness.approve(name2, enabled=False, reason="临时停用")
    assert harness.svc.policy.get(name2) is None
    resp = harness.client.post(
        "/admin/api/policies/rollback",
        headers=harness.headers,
        json={"revision_no": rev1},
    )
    assert resp.status_code == 200, resp.text
    assert harness.svc.policy.get(name1) is not None
    assert harness.svc.policy.get(name2) is None
    # rollback itself creates a NEW immutable revision
    rows, total = await harness.svc.policy.list_revisions()
    assert max(r["revision_no"] for r in rows) > rev2
