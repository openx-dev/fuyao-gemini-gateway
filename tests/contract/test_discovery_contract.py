"""Contract: tool discovery, canonical identity, schema drift freezing (T-007)."""

from __future__ import annotations

from app.constants import REFERENCE_TOOL_COUNTS


def test_discovers_four_services_with_unique_identity(harness):
    """T-007: reference subset, namespaced names, stable hashes."""
    items = harness.catalog(page_size=100)
    assert len(items) == 14
    ids = [t["tool_id"] for t in items]
    assert len(set(ids)) == 14
    by_service = {}
    for t in items:
        by_service.setdefault(t["upstream_id"], []).append(t)
    for sid, count in by_service.items():
        # mock exposes a subset of the official reference counts
        assert len(count) <= REFERENCE_TOOL_COUNTS[sid]
    for t in items:
        assert t["public_name"].startswith(f"{t['upstream_id']}_")
        assert len(t["input_schema_sha256"]) == 64
        assert t["approved"] == 0  # nothing auto-approved


def test_resync_is_stable_no_change_no_remove(harness):
    second = harness.sync()
    assert second["added"] == 0
    assert second["changed"] == 0
    assert second["removed"] == 0


def test_removed_tools_are_marked_and_disabled(tmp_path):
    """A tool that disappears is REMOVED and force-disabled immediately."""
    from fastmcp import FastMCP

    from tests.support import GatewayHarness, build_upstream_starlette, make_settings, serve_asgi

    a_share = FastMCP("a_share")

    @a_share.tool
    def get_a_share_prices_snapshot(code: str) -> dict:
        return {"code": code}

    @a_share.tool
    def get_a_share_valuations_snapshot(code: str) -> dict:
        return {"code": code, "pe": 1}

    apps = {
        "a_share": a_share,
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": FastMCP("meta"),
    }
    with serve_asgi(build_upstream_starlette(apps)) as url:
        settings = make_settings(tmp_path, url)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            name = "a_share_get_a_share_valuations_snapshot"
            h.approve(name)

    # shrink the upstream: valuations tool disappears
    a_share2 = FastMCP("a_share")

    @a_share2.tool(name="get_a_share_prices_snapshot")
    def get_a_share_prices_snapshot_v2(code: str) -> dict:
        return {"code": code}

    apps2 = {
        "a_share": a_share2,
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": FastMCP("meta"),
    }
    with serve_asgi(build_upstream_starlette(apps2)) as url2:
        settings.mock_upstream_base = url2
        with GatewayHarness(settings) as h:
            h.login()
            result = h.sync()
            assert result["removed"] == 1
            row = [t for t in h.catalog(page_size=100) if t["public_name"] == name][0]
            assert row["lifecycle_state"] == "REMOVED"
            assert row["approved"] == 0


def test_schema_change_freezes_tool(tmp_path):
    """T-007: a changed inputSchema freezes the tool pending re-approval."""
    from fastmcp import FastMCP

    from tests.support import GatewayHarness, build_upstream_starlette, make_settings, serve_asgi

    v1 = FastMCP("meta")

    @v1.tool
    def get_meta_tickers_search(keyword: str) -> dict:
        return {"keyword": keyword}

    apps1 = {
        "a_share": FastMCP("a_share"),
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": v1,
    }
    with serve_asgi(build_upstream_starlette(apps1)) as url:
        settings = make_settings(tmp_path, url)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            name = "meta_get_meta_tickers_search"
            h.approve(name)
            assert h.svc.policy.get(name) is not None

    v2 = FastMCP("meta")

    @v2.tool(name="get_meta_tickers_search")
    def get_meta_tickers_search_v2(keyword: str, page: int = 1) -> dict:
        return {"keyword": keyword, "page": page}

    apps2 = {
        "a_share": FastMCP("a_share"),
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": v2,
    }
    with serve_asgi(build_upstream_starlette(apps2)) as url2:
        settings.mock_upstream_base = url2
        with GatewayHarness(settings) as h:
            h.login()
            result = h.sync()
            assert result["changed"] == 1
            # frozen: no longer in runtime policy snapshot
            assert h.svc.policy.get("meta_get_meta_tickers_search") is None
            row = [
                t
                for t in h.catalog(page_size=100)
                if t["public_name"] == "meta_get_meta_tickers_search"
            ][0]
            assert row["approved"] == 0
            assert row["schema_current"] == 0
            # UI must distinguish a drift freeze from a never-reviewed tool
            assert row["frozen"] == 1
            assert "schema 变更" in (row["reason"] or "")
            # re-approval against the NEW hash restores exposure
            h.approve("meta_get_meta_tickers_search", reason="schema 变更复审通过")
            assert h.svc.policy.get("meta_get_meta_tickers_search") is not None
            restored = [
                t
                for t in h.catalog(page_size=100)
                if t["public_name"] == "meta_get_meta_tickers_search"
            ][0]
            assert restored["frozen"] == 0 and restored["approved"] == 1


def test_description_only_change_does_not_freeze_tool(tmp_path):
    """F03: a changed docstring refreshes catalog copy but keeps the tool live."""
    from fastmcp import FastMCP

    from tests.support import GatewayHarness, build_upstream_starlette, make_settings, serve_asgi

    v1 = FastMCP("meta")

    @v1.tool
    def get_meta_tickers_search(keyword: str) -> dict:
        """旧版说明文案。"""
        return {"keyword": keyword}

    apps1 = {
        "a_share": FastMCP("a_share"),
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": v1,
    }
    with serve_asgi(build_upstream_starlette(apps1)) as url:
        settings = make_settings(tmp_path, url)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            h.approve("meta_get_meta_tickers_search")
            assert h.svc.policy.get("meta_get_meta_tickers_search") is not None

    v2 = FastMCP("meta")

    @v2.tool(name="get_meta_tickers_search")
    def get_meta_tickers_search_v2(keyword: str) -> dict:
        """新版说明文案，参数契约完全不变。"""
        return {"keyword": keyword}

    apps2 = {
        "a_share": FastMCP("a_share"),
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": v2,
    }
    with serve_asgi(build_upstream_starlette(apps2)) as url2:
        settings.mock_upstream_base = url2
        with GatewayHarness(settings) as h:
            h.login()
            result = h.sync()
            assert result["changed"] == 0
            assert result["desc_changed"] == 1
            # Description diff must NOT freeze an already approved tool.
            assert h.svc.policy.get("meta_get_meta_tickers_search") is not None
            row = [
                t
                for t in h.catalog(page_size=100)
                if t["public_name"] == "meta_get_meta_tickers_search"
            ][0]
            assert row["approved"] == 1
            assert "新版说明文案" in (row["description"] or "")
