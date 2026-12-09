"""T-001/T-002/T-016: OAuth discovery, DCR+PKCE enforcement, restart recovery.

These tests drive the REAL FastMCP GoogleProvider HTTP surface in-process with
the gateway's encrypted SQLite KV as client storage. Google itself is never
contacted: discovery/DCR/401/PKCE-rejection all terminate on our issuer, and a
valid PKCE authorize only needs to open the local consent transaction.
"""

from __future__ import annotations

import pytest

from tests.support import GatewayHarness, make_settings

REDIRECT_URI = "http://127.0.0.1:6000/callback"
SCOPES = "openid https://www.googleapis.com/auth/userinfo.email"


def _oauth_harness(tmp_path, mock_base):
    settings = make_settings(
        tmp_path,
        mock_base,
        public_base_url="https://gateway.test",
        google_client_id="123456.apps.googleusercontent.com",
        google_client_secret="GOCSPX-fake-secret",
        dev_mcp_subject=False,
    )
    h = GatewayHarness(settings)
    h.setup_admin()
    return h


@pytest.mark.t("T-001")
def test_oauth_discovery_metadata(tmp_path, mock_base):
    """Protected-resource + authorization-server metadata are published."""
    h = _oauth_harness(tmp_path, mock_base)
    try:
        prm = h.client.get("/.well-known/oauth-protected-resource/mcp")
        assert prm.status_code == 200
        meta = prm.json()
        assert meta["resource"] == "https://gateway.test/mcp"
        assert meta["authorization_servers"] == ["https://gateway.test/"]
        assert SCOPES in " ".join(meta["scopes_supported"]) or set(meta["scopes_supported"]) == {
            "openid",
            "https://www.googleapis.com/auth/userinfo.email",
        }
        assert meta["bearer_methods_supported"] == ["header"]

        asm = h.client.get("/.well-known/oauth-authorization-server")
        assert asm.status_code == 200
        server = asm.json()
        assert server["issuer"] == "https://gateway.test/"
        assert server["authorization_endpoint"] == "https://gateway.test/authorize"
        assert server["token_endpoint"] == "https://gateway.test/token"
        assert server["registration_endpoint"] == "https://gateway.test/register"
        # PKCE S256 is the only challenge method advertised.
        assert server["code_challenge_methods_supported"] == ["S256"]
    finally:
        h.close()


@pytest.mark.t("T-001")
def test_mcp_requires_bearer_with_resource_metadata_challenge(tmp_path, mock_base):
    """Unauthenticated /mcp -> 401 WWW-Authenticate pointing at our metadata."""
    h = _oauth_harness(tmp_path, mock_base)
    try:
        r = h.client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {},
                    "clientInfo": {"name": "gemini", "version": "1"},
                },
            },
        )
        assert r.status_code == 401
        challenge = r.headers["www-authenticate"]
        assert challenge.startswith("Bearer")
        assert "resource_metadata=" in challenge
        assert "https://gateway.test/.well-known/oauth-protected-resource/mcp" in challenge
        # the gateway never hints at the upstream X-api-key
        assert "x-api-key" not in challenge.lower()
    finally:
        h.close()


@pytest.mark.t("T-002")
def test_dcr_registers_native_pkce_client(tmp_path, mock_base):
    """Gemini Custom App performs DCR: public native client, no secret, S256."""
    h = _oauth_harness(tmp_path, mock_base)
    try:
        r = h.client.post(
            "/register",
            json={
                "client_name": "gemini-custom-app",
                "redirect_uris": [REDIRECT_URI],
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert r.status_code == 201, r.text
        client = r.json()
        assert client["client_id"]
        # Public PKCE client: no client secret is issued.
        assert client["token_endpoint_auth_method"] == "none"
        assert client["application_type"] == "native"
        assert REDIRECT_URI in client["redirect_uris"]
        assert "client_secret" not in client
        assert client["scope"] == SCOPES
    finally:
        h.close()


@pytest.mark.t("T-002")
def test_dcr_registers_web_client_with_https_redirect(tmp_path, mock_base):
    """Gemini on gemini.google.com is a DCR 'web' client (RFC 7591 + OAuth 2.1).

    Web clients get an https non-loopback redirect, stay public (no secret),
    and plain-http loopback redirects are rejected for that application type.
    """
    h = _oauth_harness(tmp_path, mock_base)
    try:
        web_redirect = "https://gemini.google.com/auth-handler"
        r = h.client.post(
            "/register",
            json={
                "client_name": "gemini-web",
                "redirect_uris": [web_redirect],
                "application_type": "web",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
            },
        )
        assert r.status_code == 201, r.text
        client = r.json()
        assert client["application_type"] == "web"
        assert client["token_endpoint_auth_method"] == "none"
        assert web_redirect in client["redirect_uris"]
        assert "client_secret" not in client

        bad = h.client.post(
            "/register",
            json={
                "client_name": "gemini-web-bad",
                "redirect_uris": [REDIRECT_URI],
                "application_type": "web",
            },
        )
        assert bad.status_code == 400
        assert "invalid_redirect_uri" in bad.text
    finally:
        h.close()


def _register(h) -> str:
    r = h.client.post(
        "/register",
        json={"client_name": "gemini", "redirect_uris": [REDIRECT_URI]},
    )
    assert r.status_code == 201, r.text
    return r.json()["client_id"]


@pytest.mark.t("T-002")
def test_authorize_requires_and_enforces_pkce_s256(tmp_path, mock_base):
    """The authorize endpoint builds a PKCE-protected transaction."""
    h = _oauth_harness(tmp_path, mock_base)
    try:
        client_id = _register(h)
        base_params = {
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": REDIRECT_URI,
            "state": "state-xyz",
            "scope": SCOPES,
            "resource": "https://gateway.test/mcp",
        }

        # 1. valid S256 challenge -> local consent transaction is opened
        ok = h.client.get(
            "/authorize",
            params={
                **base_params,
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        assert ok.status_code == 302
        assert ok.headers["location"].startswith("https://gateway.test/consent?txn_id=")

        # 2. missing challenge -> rejected straight back to the redirect_uri
        no_pkce = h.client.get("/authorize", params=base_params, follow_redirects=False)
        assert no_pkce.status_code == 302
        loc = no_pkce.headers["location"]
        assert "error=invalid_request" in loc
        assert "code_challenge" in loc

        # 3. plain challenge -> explicitly rejected
        plain = h.client.get(
            "/authorize",
            params={**base_params, "code_challenge": "abc", "code_challenge_method": "plain"},
            follow_redirects=False,
        )
        assert "error=invalid_request" in plain.headers["location"]
        assert "S256" in plain.headers["location"]
    finally:
        h.close()


@pytest.mark.t("T-016")
def test_dcr_registration_survives_process_restart(tmp_path, mock_base):
    """After a restart the DCR client stored in encrypted KV is still known."""
    settings = make_settings(
        tmp_path,
        mock_base,
        public_base_url="https://gateway.test",
        google_client_id="123456.apps.googleusercontent.com",
        google_client_secret="GOCSPX-fake-secret",
        dev_mcp_subject=False,
    )
    h1 = GatewayHarness(settings)
    h1.setup_admin()
    try:
        client_id = _register(h1)
    finally:
        h1.close()

    # Simulate a cold restart: brand new app/services against the same DB file
    # and the same OAuth Fernet key (materialised config, not memory).
    h2 = GatewayHarness(settings)
    try:
        r = h2.client.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": REDIRECT_URI,
                "state": "after-restart",
                "scope": SCOPES,
                "resource": "https://gateway.test/mcp",
                "code_challenge": "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM",
                "code_challenge_method": "S256",
            },
            follow_redirects=False,
        )
        # A recognised client resumes the flow; an unknown one would be bounced
        # back to redirect_uri with an invalid_request error.
        assert r.status_code == 302
        loc = r.headers["location"]
        assert loc.startswith("https://gateway.test/consent?txn_id="), loc
        assert "error" not in loc
    finally:
        h2.close()
