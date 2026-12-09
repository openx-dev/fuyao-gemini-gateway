"""F11: audit log can be filtered by tool public name and by account hash."""

from __future__ import annotations

from app.observability.audit import new_trace_id, stable_hash


async def test_audit_filter_by_tool_and_subject(harness):
    h = harness
    items = h.catalog(page_size=100)
    target = next(t for t in items if t["upstream_id"] == "a_share")
    pname = target["public_name"]
    tid = target["tool_id"]

    await h.svc.auditor.tool_call(
        new_trace_id(),
        service_id="a_share",
        tool_id=tid,
        elapsed_ms=12,
        subject="sub-filter-target",
    )
    await h.svc.auditor.tool_call(
        new_trace_id(),
        service_id="a_share",
        tool_id="other-tool-id",
        elapsed_ms=34,
        subject="sub-filter-other",
    )

    # Tool filter resolves the public name to the canonical tool id.
    r = h.client.get("/admin/api/audit", headers=h.headers, params={"tool": pname})
    assert r.status_code == 200
    rows = r.json()["data"]["items"]
    assert rows and all(row["tool_id"] == tid for row in rows)

    # Subject filter matches on actor_hash prefix (PII is never stored).
    prefix = stable_hash("sub-filter-target")[:8]
    r = h.client.get("/admin/api/audit", headers=h.headers, params={"subject": prefix})
    assert r.status_code == 200
    rows = r.json()["data"]["items"]
    assert rows and all(row["actor_hash"].startswith(prefix) for row in rows)

    # Export honours the same filters and never includes the other subject.
    r = h.client.get("/admin/api/audit/export", headers=h.headers, params={"subject": prefix})
    assert r.status_code == 200
    doc = r.json()
    assert doc["filters"]["subject"] == prefix
    assert all(row["actor_hash"].startswith(prefix) for row in doc["items"])
