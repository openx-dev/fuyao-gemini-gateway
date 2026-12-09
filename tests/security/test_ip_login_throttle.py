"""F17 / AT-F17-02: per-IP login brute-force throttling, persisted in SQLite.

Independent of the per-account lock: 10 failures from one IP within 15 minutes
make further attempts answer 429 before credentials are even checked, and a
gateway restart must not clear that ban (counter lives in login_ip_failures).
"""

from __future__ import annotations

from datetime import timedelta

from app.observability.timeutil import utcnow
from app.security.admin_auth import MAX_IP_FAILURES, AdminAuthenticator
from tests.support import GatewayHarness, make_settings


async def test_ip_throttled_after_ten_failures_and_persists(tmp_path, mock_base):
    settings = make_settings(tmp_path, mock_base)
    h = GatewayHarness(settings)
    try:
        h.setup_admin()
        for _ in range(MAX_IP_FAILURES):
            r = h.client.post(
                "/admin/login",
                data={"login_name": "admin", "password": "wrong-password"},
                follow_redirects=False,
            )
            assert r.status_code == 401
        # 11th attempt is rejected at the IP gate, before credential checking.
        r = h.client.post(
            "/admin/login",
            data={"login_name": "admin", "password": "wrong-password"},
            follow_redirects=False,
        )
        assert r.status_code == 429

        # Persistence: a brand-new authenticator instance (simulated restart)
        # sees the ban because the counter is in SQLite, not memory.
        fresh_auth = AdminAuthenticator(h.svc.db)
        assert await fresh_auth.ip_throttled("testclient") is True

        # After the IP ban clears and the (separately triggered) account lock
        # is lifted, the correct password logs in normally.
        await fresh_auth.clear_ip_failures("testclient")
        await h.svc.db.execute("UPDATE admin_accounts SET failed_attempts=0, locked_until=NULL")
        r = h.client.post(
            "/admin/login",
            data={"login_name": "admin", "password": h.ADMIN_PW},
            follow_redirects=False,
        )
        assert r.status_code == 302
    finally:
        h.close()


async def test_window_expiry_resets_counter(db):
    auth = AdminAuthenticator(db)
    for _ in range(MAX_IP_FAILURES):
        await auth.record_ip_failure("10.0.0.9")
    assert await auth.ip_throttled("10.0.0.9") is True

    expired = (utcnow() - timedelta(minutes=16)).isoformat()
    await db.execute("UPDATE login_ip_failures SET last_at=? WHERE ip='10.0.0.9'", (expired,))
    assert await auth.ip_throttled("10.0.0.9") is False
    # First failure after the window starts a fresh counter at 1.
    assert await auth.record_ip_failure("10.0.0.9") == 1
    row = await db.fetch_one("SELECT fail_count, first_at FROM login_ip_failures")
    assert row["fail_count"] == 1 and row["first_at"]


async def test_empty_ip_never_throttled(db):
    auth = AdminAuthenticator(db)
    assert await auth.ip_throttled("") is False
    assert await auth.record_ip_failure("") == 0
    await auth.clear_ip_failures("")  # must be a no-op, not an error
