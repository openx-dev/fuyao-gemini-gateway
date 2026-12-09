"""Google OAuth bridge construction and live sub allow-list enforcement.

GoogleProvider performs MCP OAuth DCR/PKCE facing Gemini and bridges Google
login server side. It does NOT know about our per-user allow-list, so that check
is an independent policy decision evaluated on every MCP request from the live
SQLite table + environment (PRD-F06 / design 6).
"""

from __future__ import annotations

import contextlib
import secrets
from collections.abc import Callable
from typing import Any

from fastmcp.server.auth.providers.google import GoogleProvider
from fastmcp.server.auth.redirect_validation import (
    is_redirect_uri_allowed_for_application_type,
)
from mcp.server.auth.provider import RegistrationError
from mcp.shared.auth import OAuthClientInformationFull

from ..config import Settings
from ..observability.timeutil import utcnow_iso
from .sqlite_kv import EncryptedSqliteKV

REQUIRED_SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email"]


def build_google_provider(settings: Settings, kv: EncryptedSqliteKV) -> GoogleProvider:
    if not settings.public_base_url.startswith("https://"):
        raise ValueError("Google OAuth requires an https PUBLIC_BASE_URL")
    return GoogleProvider(
        client_id=settings.google_client_id,
        client_secret=settings.google_client_secret,
        base_url=settings.public_base_url,
        required_scopes=REQUIRED_SCOPES,
        jwt_signing_key=settings.gateway_jwt_signing_key,
        client_storage=kv,
    )


class ManualClientError(ValueError):
    """A manual OAuth client provisioning request was invalid (HTTP 400)."""


class ManualClientManager:
    """Pre-provisions PUBLIC OAuth clients for clients that cannot do DCR.

    Gemini's "Add a custom app" dialog normally performs DCR automatically and
    its Client ID / Client Secret fields stay blank. When DCR is unavailable,
    "Advanced features -> Show more" asks for a client ID and displays the
    client's redirect URL for the operator to register on the server. The
    operator copies that exact URL here; we register a public web client
    (token_endpoint_auth_method=none, PKCE S256 still mandatory, no secret is
    ever issued) and hand back a client_id to paste into Gemini.
    """

    def __init__(self, db, provider_getter: Callable[[], Any | None]) -> None:
        self.db = db
        self._provider_getter = provider_getter

    async def provision(self, name: str, redirect_uri: str) -> dict[str, Any]:
        provider = self._provider_getter()
        if provider is None:
            raise ManualClientError("OAuth 尚未配置完成（需 HTTPS 域名与 Google 凭据）")
        name = (name or "").strip()[:80] or "gemini-manual"
        redirect_uri = (redirect_uri or "").strip()
        # Gemini is a browser web client: RFC 7591 requires an https,
        # non-loopback redirect. Reject early with the same rule /register
        # enforces so the admin fixes the URL before touching Google.
        if not is_redirect_uri_allowed_for_application_type(redirect_uri, "web"):
            raise ManualClientError(
                "重定向 URL 必须是 https 且非 loopback（请原样复制 Gemini 对话框显示的完整 URL）"
            )
        client_id = "manual_" + secrets.token_urlsafe(18)
        client_info = OAuthClientInformationFull(
            client_id=client_id,
            client_name=name,
            redirect_uris=[redirect_uri],
            grant_types=["authorization_code", "refresh_token"],
            response_types=["code"],
            application_type="web",
            token_endpoint_auth_method="none",
        )
        try:
            await provider.register_client(client_info)
        except RegistrationError as exc:
            raise ManualClientError(str(exc)) from exc
        now = utcnow_iso()
        await self.db.execute(
            "INSERT INTO oauth_manual_clients(client_id,client_name,redirect_uri,created_at) "
            "VALUES(?,?,?,?)",
            (client_id, name, redirect_uri, now),
        )
        return {
            "client_id": client_id,
            "client_name": name,
            "redirect_uri": redirect_uri,
            "created_at": now,
            "revoked_at": None,
        }

    async def list_clients(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT client_id,client_name,redirect_uri,created_at,revoked_at "
            "FROM oauth_manual_clients ORDER BY created_at DESC"
        )
        provider = self._provider_getter()
        out: list[dict[str, Any]] = []
        for r in rows:
            row = dict(r)
            if row["revoked_at"] or provider is None:
                row["active"] = False
            else:
                with contextlib.suppress(Exception):
                    row["active"] = await provider.get_client(row["client_id"]) is not None
            out.append(row)
        return out

    async def revoke(self, client_id: str) -> None:
        provider = self._provider_getter()
        if provider is not None:
            # FastMCP exposes no public delete API but its own proxy uses the
            # same adapter call when reconciling CIMD records.
            store = getattr(provider, "_client_store", None)
            if store is not None:
                with contextlib.suppress(Exception):
                    await store.delete(key=client_id)
        await self.db.execute(
            "UPDATE oauth_manual_clients SET revoked_at=? WHERE client_id=? AND revoked_at IS NULL",
            (utcnow_iso(), client_id),
        )


class SubjectAllowlist:
    """Authorizes Google subjects live. Email is display-only and never keyed."""

    def __init__(self, db, env_subs: list[str]) -> None:
        self.db = db
        self._env_subs = list(env_subs)

    def update_env_subs(self, subs: list[str]) -> None:
        self._env_subs = list(subs)

    async def is_allowed(self, sub: str | None) -> bool:
        if not sub:
            return False
        if sub in self._env_subs:
            # Even an env-listed subject can be disabled at runtime in the table.
            row = await self.db.fetch_one(
                "SELECT enabled FROM oauth_authorized_subjects WHERE google_sub=?",
                (sub,),
            )
            if row is None:
                return True  # env allowlist grants unless explicitly disabled
            return bool(row["enabled"])
        row = await self.db.fetch_one(
            "SELECT enabled FROM oauth_authorized_subjects WHERE google_sub=?", (sub,)
        )
        return bool(row is not None and row["enabled"])

    async def list_subjects(self) -> list[dict[str, Any]]:
        rows = await self.db.fetch_all(
            "SELECT google_sub, display_email, enabled, candidate, created_at, updated_at "
            "FROM oauth_authorized_subjects ORDER BY created_at"
        )
        env_set = set(self._env_subs)
        out = []
        for r in rows:
            row = dict(r)
            row["source"] = "env" if row["google_sub"] in env_set else "db"
            # Pending = captured from a denied sign-in and not yet approved.
            # Explicitly disabled accounts (candidate=0) read as "已停用".
            row["pending"] = 1 if (not row["enabled"] and row.get("candidate")) else 0
            out.append(row)
        present = {r["google_sub"] for r in out}
        for sub in self._env_subs:
            if sub not in present:
                out.append(
                    {
                        "google_sub": sub,
                        "display_email": None,
                        "enabled": 1,
                        "candidate": 0,
                        "created_at": None,
                        "updated_at": None,
                        "source": "env",
                        "pending": 0,
                    }
                )
        return out

    async def remember_login(self, sub: str, email: str | None) -> None:
        await self.db.execute(
            "INSERT INTO oauth_authorized_subjects(google_sub,display_email,enabled,"
            "created_at,updated_at) VALUES(?,?,1,?,?) "
            "ON CONFLICT(google_sub) DO UPDATE SET display_email=COALESCE("
            "excluded.display_email, oauth_authorized_subjects.display_email), "
            "updated_at=excluded.updated_at",
            (sub, email, _utc(), _utc()),
        )

    async def remember_candidate(self, sub: str, email: str | None) -> None:
        """Record an authenticated-but-unapproved Google account for review.

        Solves the allow-list cold start: an operator cannot know a user's
        Google ``sub`` before that user completes Google sign-in once. The
        candidate row is stored disabled (enabled=0, candidate=1) so the
        account stays blocked until an admin approves it; existing rows are
        never downgraded or re-enabled here. The write is one-shot per new sub
        to avoid write amplification from repeated denied requests.
        """
        existing = await self.db.fetch_one(
            "SELECT enabled, display_email FROM oauth_authorized_subjects WHERE google_sub=?",
            (sub,),
        )
        if existing is None:
            await self.db.execute(
                "INSERT INTO oauth_authorized_subjects(google_sub,display_email,enabled,"
                "candidate,created_at,updated_at) VALUES(?,?,0,1,?,?) "
                "ON CONFLICT(google_sub) DO NOTHING",
                (sub, email, _utc(), _utc()),
            )
        elif email and not existing["display_email"] and not existing["enabled"]:
            # Backfill the display email if the first denial predated it.
            await self.db.execute(
                "UPDATE oauth_authorized_subjects SET display_email=?, updated_at=? "
                "WHERE google_sub=? AND enabled=0 AND display_email IS NULL",
                (email, _utc(), sub),
            )

    async def set_enabled(self, sub: str, enabled: bool) -> None:
        # An explicit admin decision ends the candidate lifecycle: approving a
        # pending row clears candidate=1; disabling an approved row is a revoke
        # (candidate stays 0, UI shows 已停用 rather than 待审批).
        await self.db.execute(
            "INSERT INTO oauth_authorized_subjects(google_sub,enabled,candidate,"
            "created_at,updated_at) VALUES(?,?,0,?,?) "
            "ON CONFLICT(google_sub) DO UPDATE SET enabled=excluded.enabled, "
            "candidate=0, updated_at=excluded.updated_at",
            (sub, 1 if enabled else 0, _utc(), _utc()),
        )


def _utc() -> str:
    from ..observability.timeutil import utcnow_iso

    return utcnow_iso()
