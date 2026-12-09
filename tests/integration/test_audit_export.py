"""F11 / T-014 supporting: redacted audit export via admin API.

The export honours the audit-page filters, requires a session (no CSRF needed
for a safe GET), is served as a JSON download, never contains secret material,
and the export action itself is audited.
"""

from __future__ import annotations

import json

import pytest
from fastmcp.exceptions import ToolError

pytestmark = pytest.mark.t("T-014")


async def test_audit_export_is_redacted_filtered_and_audited(harness):
    h = harness
    # Generate real audit rows: one successful tool call + one policy denial.
    h.approve("meta_get_meta_tickers_search")
    async with h.mcp_client() as cli:
        await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
        with pytest.raises(ToolError, match="POLICY_DENIED"):
            await cli.call_tool("fund_get_fund_profile_detail", {"code": "1"})

    # Unauthenticated export is rejected (no session cookie).
    h.client.cookies.clear()
    r = h.client.get("/admin/api/audit/export", follow_redirects=False)
    assert r.status_code in (401, 302)
    h.login()

    r = h.client.get(
        "/admin/api/audit/export", params={"event_type": "TOOL_CALL", "service": "meta"}
    )
    assert r.status_code == 200, r.text
    assert r.headers["content-type"].startswith("application/json")
    cd = r.headers.get("content-disposition", "")
    assert cd.startswith("attachment") and cd.endswith('.json"') or ".json" in cd
    assert r.headers.get("cache-control") == "no-store"

    doc = json.loads(r.text)
    assert doc["exported_rows"] >= 1
    assert doc["truncated"] is False
    assert doc["filters"] == {"event_type": "TOOL_CALL", "service": "meta"}
    for row in doc["items"]:
        assert row["event_type"] == "TOOL_CALL"
        assert row["service_id"] == "meta"

    # Secret material is absent everywhere in the serialized document.
    assert "mock-key" not in r.text
    assert "sk-" not in r.text
    assert "Bearer " not in r.text
    # Safe digest keeps the allow-listed keyword, never the full conversation.
    assert any("茅台" in (row.get("safe_args_digest") or "") for row in doc["items"])

    # The export itself produced an auditable event traceable by its trace id.
    rows, total = await h.svc.auditor.list_events(
        event_type="AUDIT_EXPORT", trace_id=doc["trace_id"]
    )
    assert total == 1
    assert rows[0]["outcome"] == "OK"
    assert rows[0]["actor_hash"]  # attributed to the admin


async def test_export_trace_id_filter_returns_single_call(harness):
    h = harness
    h.approve("meta_get_meta_tickers_search")
    async with h.mcp_client() as cli:
        res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
    meta = json.loads(res.content[0].text)["_gateway_metadata"]

    r = h.client.get("/admin/api/audit/export", params={"trace_id": meta["trace_id"]})
    doc = json.loads(r.text)
    assert doc["matched"] == 1
    assert doc["items"][0]["trace_id"] == meta["trace_id"]
