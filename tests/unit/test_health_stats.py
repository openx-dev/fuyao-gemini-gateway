"""F10: dashboard stats expose P95 latency, failure rate, OAuth denies, disk."""

from __future__ import annotations

from app.constants import AUDIT_AUTH_DENIED, OUTCOME_ERROR, OUTCOME_OK
from app.health.probes import HealthMonitor
from app.observability.audit import new_trace_id


async def test_stats_p95_failure_rate_and_denied(harness):
    h = harness
    for ms in range(10, 200, 10):  # 19 successful samples: 10,20,...,190
        await h.svc.auditor.tool_call(
            new_trace_id(),
            service_id="a_share",
            tool_id="tool-a",
            outcome=OUTCOME_OK,
            elapsed_ms=ms,
            subject="sub-stats",
        )
    await h.svc.auditor.tool_call(
        new_trace_id(),
        service_id="a_share",
        tool_id="tool-a",
        outcome=OUTCOME_ERROR,
        elapsed_ms=500,
        subject="sub-stats",
    )
    await h.svc.auditor.record(
        trace_id=new_trace_id(),
        event_type=AUDIT_AUTH_DENIED,
        outcome=OUTCOME_ERROR,
        http_status=403,
    )

    stats = await HealthMonitor(h.svc).stats()
    per = stats["calls_24h"]["a_share"]
    assert per["calls"] == 19
    assert per["errors"] == 1
    assert per["failure_rate"] == 0.05
    # nearest-rank P95 over 20 sorted samples = rank 19 -> 190 ms
    assert per["p95_ms"] == 190
    assert stats["denied_24h"] >= 1


async def test_check_disk_sets_and_clears_flag(harness):
    h = harness
    monitor = HealthMonitor(h.svc)
    h.svc.settings.disk_free_min_mb = 100000  # impossible threshold -> low
    try:
        assert await monitor.check_disk() is True
        assert h.svc.disk_low is True
        stats = await monitor.stats()
        assert stats["disk_low"] is True
        # An OPEN alert for the disk target exists.
        alerts = await monitor.list_alerts("OPEN")
        assert any(a["target_id"] == "disk" for a in alerts)
    finally:
        h.svc.settings.disk_free_min_mb = 0
    assert await monitor.check_disk() is False
    assert h.svc.disk_low is False
