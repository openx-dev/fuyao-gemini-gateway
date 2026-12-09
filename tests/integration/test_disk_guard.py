"""F10: low-disk guard pauses config writes but never blocks reads or audit."""

from __future__ import annotations

from app.constants import AUDIT_PROBE, OUTCOME_OK
from app.observability.audit import new_trace_id


def test_mutating_admin_api_blocked_when_disk_low(harness):
    h = harness
    h.svc.disk_low = True
    try:
        r = h.client.put(
            "/admin/api/settings", headers=h.headers, json={"audit_retention_days": 30}
        )
        assert r.status_code == 503
        assert r.json()["error"]["code"] == "DB_READONLY"

        # Reads stay available so operators can still inspect the situation.
        assert h.client.get("/admin/api/status", headers=h.headers).status_code == 200
    finally:
        h.svc.disk_low = False

    # Writes recover immediately once free space is back.
    r = h.client.put("/admin/api/settings", headers=h.headers, json={"audit_retention_days": 30})
    assert r.status_code == 200


async def test_audit_writes_still_work_when_disk_low(harness):
    """Audit records must survive the read-only guard (forensics first)."""
    h = harness
    h.svc.disk_low = True
    try:
        await h.svc.auditor.record(
            trace_id=new_trace_id(),
            event_type=AUDIT_PROBE,
            outcome=OUTCOME_OK,
            service_id="a_share",
        )
        rows = await h.svc.db.fetch_all(
            "SELECT COUNT(*) AS c FROM audit_events WHERE event_type='UPSTREAM_PROBE'"
        )
        assert rows[0]["c"] >= 1
    finally:
        h.svc.disk_low = False
