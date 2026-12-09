"""Manual OAuth client provisioning for Gemini's non-DCR "Advanced features".

When Gemini cannot perform Dynamic Client Registration, its dialog shows a
redirect URL for the operator to register on the server and asks for a client
ID. The gateway pre-provisions a PUBLIC web client (no secret, PKCE S256
still mandatory); these tests cover the admin API, validation, and the real
FastMCP /authorize acceptance + revocation path.
"""

from __future__ import annotations

import pytest

from tests.support import GatewayHarness, make_settings

GEMINI_REDIRECT = "https://gemini.google.com/auth-handler/manual"
SCOPES = "openid https://www.googleapis.com/auth/userinfo.email"


def _harness_with(settings):
    h = GatewayHarness(settings)
    h.setup_admin()
    h.login()
    return h


def _harness(tmp_path, mock_base):
    settings = make_settings(
        tmp_path,
        mock_base,
        public_base_url="https://gateway.test",
        google_client_id="123456.apps.googleusercontent.com",
        google_client_secret="GOCSPX-fake-secret",
        dev_mcp_subject=False,
    )
    return _harness_with(settings)


def _provision(h, redirect=GEMINI_REDIRECT, name="gemini-web"):
    return h.client.post(
        "/admin/api/oauth-clients",
        json={"client_name": name, "redirect_uri": redirect},
        headers=h.headers,
    )


def test_manual_client_requires_session(tmp_path, mock_base):
    settings = make_settings(
        tmp_path,
        mock_base,
        public_base_url="https://gateway.test",
        google_client_id="123456.apps.googleusercontent.com",
        google_client_secret="GOCSPX-fake-secret",
        dev_mcp_subject=False,
    )
    h = GatewayHarness(settings)
    h.setup_admin()  # but no login() -> no admin session
    try:
        r = h.client.post(
            "/admin/api/oauth-clients",
            json={"client_name": "x", "redirect_uri": GEMINI_REDIRECT},
        )
        assert r.status_code == 401
    finally:
        h.close()


def test_provision_manual_client_and_authorize_accepts_it(tmp_path, mock_base):
    h = _harness(tmp_path, mock_base)
    try:
        r = _provision(h)
        assert r.status_code == 200, r.text
        item = r.json()["data"]["item"]
        client_id = item["client_id"]
        assert client_id.startswith("manual_")
        assert item["redirect_uri"] == GEMINI_REDIRECT
        # Public web client: the gateway never issues a secret.
        assert "client_secret" not in item

        listed = h.client.get("/admin/api/oauth-clients").json()["data"]["items"]
        row = next(i for i in listed if i["client_id"] == client_id)
        assert row["active"] is True

        # FastMCP recognises the pre-registered client + exact redirect URI and
        # opens a PKCE consent transaction, exactly as for a DCR client.
        auth = h.client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": GEMINI_REDIRECT,
                "state": "manual-state",
                "scope": SCOPES,
                "resource": "https://gateway.test/mcp",
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert auth.status_code == 302
        assert auth.headers["location"].startswith("https://gateway.test/consent?txn_id=")

        # A tampered redirect_uri is rejected even for a valid client_id.
        tampered = h.client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": "https://evil.example.com/cb",
                "state": "x",
                "scope": SCOPES,
                "resource": "https://gateway.test/mcp",
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert tampered.status_code in (302, 400)
        if tampered.status_code == 302:
            assert "error" in tampered.headers["location"]
            assert "evil.example.com" not in tampered.headers["location"]
    finally:
        h.close()


@pytest.mark.parametrize(
    "bad_redirect,expected_code",
    [
        ("http://127.0.0.1:6000/callback", "OAUTH_CLIENT_INVALID"),
        ("https://localhost/callback", "OAUTH_CLIENT_INVALID"),
        ("javascript:alert(1)", "OAUTH_CLIENT_INVALID"),
        ("", "INPUT_INVALID"),
    ],
)
def test_provision_rejects_invalid_web_redirect(tmp_path, mock_base, bad_redirect, expected_code):
    h = _harness(tmp_path, mock_base)
    try:
        r = _provision(h, redirect=bad_redirect)
        assert r.status_code == 400
        assert r.json()["error"]["code"] == expected_code
        assert h.client.get("/admin/api/oauth-clients").json()["data"]["items"] == []
    finally:
        h.close()


def test_manual_client_survives_restart(tmp_path, mock_base):
    settings = make_settings(
        tmp_path,
        mock_base,
        public_base_url="https://gateway.test",
        google_client_id="123456.apps.googleusercontent.com",
        google_client_secret="GOCSPX-fake-secret",
        dev_mcp_subject=False,
    )
    h1 = _harness_with(settings)
    try:
        client_id = _provision(h1).json()["data"]["item"]["client_id"]
    finally:
        h1.close()
    h2 = GatewayHarness(settings)  # admin already exists after restart
    h2.login()
    try:
        auth = h2.client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": GEMINI_REDIRECT,
                "state": "after-restart",
                "scope": SCOPES,
                "resource": "https://gateway.test/mcp",
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert auth.status_code == 302
        assert auth.headers["location"].startswith("https://gateway.test/consent?txn_id=")
    finally:
        h2.close()


def test_revoke_removes_client_from_authorize_path(tmp_path, mock_base):
    h = _harness(tmp_path, mock_base)
    try:
        client_id = _provision(h).json()["data"]["item"]["client_id"]
        revoked = h.client.post(
            "/admin/api/oauth-clients/revoke",
            json={"client_id": client_id},
            headers=h.headers,
        )
        assert revoked.status_code == 200
        rows = h.client.get("/admin/api/oauth-clients").json()["data"]["items"]
        row = next(i for i in rows if i["client_id"] == client_id)
        assert row["active"] is False and row["revoked_at"]

        params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": GEMINI_REDIRECT,
            "state": "x",
            "scope": SCOPES,
            "resource": "https://gateway.test/mcp",
            "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
            "code_challenge_method": "S256",
        }
        # A revoked client must not reach the consent transaction. FastMCP
        # answers unknown clients with a 400 page or an error redirect.
        auth = h.client.get("/authorize", params=params, follow_redirects=False)
        assert not (
            auth.status_code == 302
            and auth.headers["location"].startswith("https://gateway.test/consent")
        )
        assert auth.status_code in (302, 400)
    finally:
        h.close()
