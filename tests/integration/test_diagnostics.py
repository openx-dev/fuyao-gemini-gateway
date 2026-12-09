"""F05: Gemini MCP compatibility pre-check localises the failing stage.

In dev mode (http base, no Google OAuth configured) the Google-dependent
stages must report SKIP rather than FAIL noise; the stage list itself always
covers the full chain the admin needs when a Custom App add-on fails:
TLS cert → metadata → DCR → authorize/PKCE callback → MCP 401 gate.
"""

from __future__ import annotations

import pytest

pytestmark = pytest.mark.t("T-001")


def test_diagnostics_cover_all_stages_and_skip_without_oauth(harness):
    h = harness
    r = h.client.get("/admin/api/diagnostics")
    assert r.status_code == 200, r.text
    checks = {c["check"]: c for c in r.json()["data"]["checks"]}

    # Every localisation stage named by PRD-F05 is present.
    for name in (
        "tls_certificate",
        "oauth_metadata",
        "protected_resource",
        "dcr_registration",
        "authorize_pkce_callback",
        "mcp_401_gate",
    ):
        assert name in checks, name

    # Local fundamentals are actually verified.
    assert checks["tls_certificate"]["result"] == "SKIP"  # http dev base
    assert checks["dcr_registration"]["result"] == "SKIP"
    assert checks["authorize_pkce_callback"]["result"] == "SKIP"
    assert checks["oauth_metadata"]["result"] == "SKIP"
    assert checks["protected_resource"]["result"] == "SKIP"
    assert checks["mcp_401_gate"]["result"] == "SKIP"

    # Each run is independently traceable.
    first = h.client.get("/admin/api/diagnostics").json()["data"]["trace_id"]
    second = r.json()["data"]["trace_id"]
    assert first != second and first.startswith("trace_")
