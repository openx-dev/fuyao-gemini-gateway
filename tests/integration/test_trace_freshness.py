"""T-014 trace/request_id correlation and T-023 data-time labelling.

T-014: every successful call carries a gateway trace_id that pinpoints its
audit row, and the upstream request_id is preserved alongside it.
T-023: the upstream business data_time is copied verbatim and kept strictly
separate from the gateway query time (requested_at/responded_at); a missing
business time is reported as null, never synthesised.
"""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastmcp import FastMCP

from app.observability.timeutil import parse_iso, utcnow
from tests.support import (
    GatewayHarness,
    build_upstream_starlette,
    make_settings,
    serve_asgi,
)

DATA_TIME = "2026-10-09T15:00:00+08:00"


def _apps() -> dict:
    apps = {
        "a_share": FastMCP("a_share"),
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": FastMCP("meta"),
    }

    @apps["a_share"].tool
    def get_a_share_prices_snapshot(code: str) -> dict:
        if code == "NOTIME":
            return {"request_id": "req-notime", "code": code, "last_price": 1.0}
        return {
            "request_id": "req-fresh-1",
            "data_time": DATA_TIME,
            "code": code,
            "last_price": 1688.0,
        }

    return apps


@pytest.fixture
def harness_for(tmp_path):
    with serve_asgi(build_upstream_starlette(_apps(), required_key="mock-key")) as url:
        settings = make_settings(tmp_path, url)
        h = GatewayHarness(settings)
        h.setup_admin()
        h.login()
        h.sync()
        h.approve("a_share_get_a_share_prices_snapshot")
        try:
            yield h
        finally:
            h.close()


@pytest.mark.t("T-014")
async def test_trace_id_correlates_result_with_audit_and_request_id(harness_for):
    h = harness_for
    async with h.mcp_client() as cli:
        res = await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": "600519.SH"})

    meta = json.loads(res.content[0].text)["_gateway_metadata"]
    trace_id = meta["trace_id"]
    assert trace_id.startswith("trace_")
    assert meta["upstream_request_id"] == "req-fresh-1"

    # The admin audit API locates exactly this call via the client-reported id.
    r = h.client.get("/admin/api/audit", params={"trace_id": trace_id})
    assert r.status_code == 200, r.text
    items = r.json()["data"]["items"]
    assert len(items) == 1
    row = items[0]
    assert row["event_type"] == "TOOL_CALL"
    assert row["outcome"] == "OK"
    assert row["trace_id"] == trace_id
    assert row["upstream_request_id"] == "req-fresh-1"
    assert row["service_id"] == "a_share"
    assert row["tool_id"] == h.tool_id("a_share_get_a_share_prices_snapshot")
    assert row["elapsed_ms"] is not None


@pytest.mark.t("T-023")
async def test_business_data_time_distinct_from_gateway_query_time(harness_for):
    h = harness_for
    async with h.mcp_client() as cli:
        res = await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": "600519.SH"})

    body = json.loads(res.content[0].text)
    # The upstream business field is untouched and remains the authority.
    assert body["data_time"] == DATA_TIME
    meta = body["_gateway_metadata"]
    assert meta["business_data_time"] == DATA_TIME

    requested = parse_iso(meta["requested_at"])
    responded = parse_iso(meta["responded_at"])
    assert requested is not None and responded is not None
    assert requested <= responded
    # responded_at is wall-clock "now", i.e. query time, not the 10-09 bar time.
    assert abs(responded - utcnow()) < timedelta(minutes=5)
    assert responded.astimezone().date().isoformat() >= "2026-10-10"
    assert parse_iso(meta["business_data_time"]) != responded
    assert "非行情时间" in meta["time_note"]

    # Audit persists the business time for evidence.
    r = h.client.get("/admin/api/audit", params={"trace_id": meta["trace_id"]})
    row = r.json()["data"]["items"][0]
    assert row["business_data_time"] == DATA_TIME


@pytest.mark.t("T-023")
async def test_missing_business_time_is_null_never_fabricated(harness_for):
    h = harness_for
    async with h.mcp_client() as cli:
        res = await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": "NOTIME"})

    body = json.loads(res.content[0].text)
    assert "data_time" not in body
    meta = body["_gateway_metadata"]
    assert meta["business_data_time"] is None  # 未知，而非网关时间冒充
    assert parse_iso(meta["responded_at"]) is not None

    rows, _ = await h.svc.auditor.list_events(event_type="TOOL_CALL", trace_id=meta["trace_id"])
    assert len(rows) == 1
    assert rows[0]["business_data_time"] is None
    assert rows[0]["outcome"] == "OK"
