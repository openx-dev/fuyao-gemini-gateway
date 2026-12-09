"""T-015: CSRF on all mutations; setup wizard self-lock after install."""

from __future__ import annotations

import pytest


def test_protected_api_requires_session(harness):
    # The harness TestClient is logged in; simulate a fresh anonymous client.
    from starlette.testclient import TestClient

    with TestClient(harness.app, base_url=harness.settings.public_base_url) as anon:
        r = anon.get("/admin/api/status", follow_redirects=False)
        assert r.status_code == 401
        r = anon.post("/admin/api/catalog/sync", json={})
        assert r.status_code == 401


@pytest.mark.t("T-015")
def test_mutation_without_csrf_rejected(harness):
    r = harness.client.post("/admin/api/catalog/sync", json={})
    assert r.status_code == 403
    r = harness.client.post("/admin/api/upstreams/meta/enabled", json={"enabled": False})
    assert r.status_code == 403
    r = harness.client.put(
        f"/admin/api/policies/tools/{harness.tool_id('meta_get_meta_tickers_search')}",
        json={"enabled": True, "reason": "x"},
    )
    assert r.status_code == 403


def test_setup_wizard_locks_after_first_admin(settings):
    from tests.support import GatewayHarness

    with GatewayHarness(settings) as h:
        # pre-install probe is open
        r = h.client.post("/admin/api/setup-probe/meta")
        assert r.status_code == 200
        h.setup_admin()
        # post-install probe and setup are refused
        assert h.client.post("/admin/api/setup-probe/meta").status_code == 400
        assert (
            h.client.post(
                "/admin/api/setup", json={"admin_name": "x", "admin_password": "Whatever12!!"}
            ).status_code
            == 400
        )
        # setup page redirects to the app
        assert h.client.get("/admin/setup", follow_redirects=False).status_code == 302


def test_weak_admin_password_rejected(settings):
    from tests.support import GatewayHarness

    with GatewayHarness(settings) as h:
        r = h.client.post(
            "/admin/api/setup", json={"admin_name": "admin", "admin_password": "short"}
        )
        assert r.status_code == 400
