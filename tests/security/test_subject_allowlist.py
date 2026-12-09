"""T-003: only whitelisted Google subjects can reach tools."""

from __future__ import annotations

import pytest
from fastmcp.exceptions import ToolError
from mcp.shared.exceptions import MCPError

from app.security.oauth import SubjectAllowlist


async def test_env_subject_allowed_until_explicitly_disabled(db):
    wl = SubjectAllowlist(db, ["sub-trusted-001"])
    assert await wl.is_allowed("sub-trusted-001")
    await wl.set_enabled("sub-trusted-001", False)
    assert not await wl.is_allowed("sub-trusted-001")
    await wl.set_enabled("sub-trusted-001", True)
    assert await wl.is_allowed("sub-trusted-001")


async def test_non_env_subject_requires_db_row(db):
    wl = SubjectAllowlist(db, ["sub-trusted-001"])
    assert not await wl.is_allowed("sub-attacker-999")
    assert not await wl.is_allowed(None)
    await wl.set_enabled("sub-new-admin", True)
    assert await wl.is_allowed("sub-new-admin")


async def test_remember_login_records_display_email(db):
    wl = SubjectAllowlist(db, [])
    await wl.remember_login("sub-x", "trader@example.com")
    items = await wl.list_subjects()
    assert any(
        i["google_sub"] == "sub-x" and i["display_email"] == "trader@example.com" for i in items
    )


async def test_denied_signin_creates_pending_candidate(db):
    wl = SubjectAllowlist(db, ["sub-trusted-001"])
    await wl.remember_candidate("sub-newbie", "newbie@example.com")
    assert not await wl.is_allowed("sub-newbie")
    row = next(i for i in await wl.list_subjects() if i["google_sub"] == "sub-newbie")
    assert row["enabled"] == 0
    assert row["candidate"] == 1
    assert row["pending"] == 1
    assert row["display_email"] == "newbie@example.com"
    assert row["source"] == "db"


async def test_candidate_never_downgrades_approved_subject(db):
    wl = SubjectAllowlist(db, [])
    await wl.set_enabled("sub-ok", True)
    await wl.remember_candidate("sub-ok", "ok@example.com")
    assert await wl.is_allowed("sub-ok")
    row = next(i for i in await wl.list_subjects() if i["google_sub"] == "sub-ok")
    assert row["enabled"] == 1
    assert row["candidate"] == 0
    assert row["pending"] == 0


async def test_candidate_backfills_missing_display_email(db):
    wl = SubjectAllowlist(db, [])
    await wl.remember_candidate("sub-x", None)
    await wl.remember_candidate("sub-x", "x@example.com")
    row = next(i for i in await wl.list_subjects() if i["google_sub"] == "sub-x")
    assert row["display_email"] == "x@example.com"
    assert row["pending"] == 1


async def test_approval_clears_pending_and_later_disable_is_revoke(db):
    wl = SubjectAllowlist(db, [])
    await wl.remember_candidate("sub-y", "y@example.com")
    await wl.set_enabled("sub-y", True)
    assert await wl.is_allowed("sub-y")
    by_sub = {i["google_sub"]: i for i in await wl.list_subjects()}
    assert by_sub["sub-y"]["enabled"] == 1 and by_sub["sub-y"]["pending"] == 0
    # An explicit disable afterwards reads as 已停用, never as 待审批.
    await wl.set_enabled("sub-y", False)
    by_sub = {i["google_sub"]: i for i in await wl.list_subjects()}
    assert by_sub["sub-y"]["enabled"] == 0 and by_sub["sub-y"]["pending"] == 0


@pytest.mark.t("T-003")
async def test_denied_call_captures_candidate_then_approval_allows(harness):
    harness.approve("meta_get_meta_tickers_search")
    async with harness.mcp_client(subject="sub-coldstart-001") as cli:
        with pytest.raises(ToolError, match="AUTH_SUBJECT_DENIED"):
            await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})

    # Cold start: the authenticated-but-unapproved account lands in the
    # pending queue so an admin can approve a sub they never had to ask for.
    row = next(
        s
        for s in await harness.svc.allowlist.list_subjects()
        if s["google_sub"] == "sub-coldstart-001"
    )
    assert row["pending"] == 1 and row["enabled"] == 0

    # One-click approval unblocks the very next call; no re-auth / re-add.
    await harness.svc.allowlist.set_enabled("sub-coldstart-001", True)
    async with harness.mcp_client(subject="sub-coldstart-001") as cli:
        res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
    assert "600519.SH" in res.content[0].text


@pytest.mark.t("T-003")
async def test_mcp_call_denied_for_unlisted_subject(harness):
    harness.approve("meta_get_meta_tickers_search")
    async with harness.mcp_client(subject="sub-attacker-999") as cli:
        # tools/list has no per-tool error channel: the protocol request fails.
        with pytest.raises(MCPError):
            await cli.list_tools()
        # the tool call surface carries the classified denial code.
        with pytest.raises(ToolError, match="AUTH_SUBJECT_DENIED"):
            await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})

    # the denial is audited with the subject hash (no raw sub PII in logs).
    rows, _ = await harness.svc.auditor.list_events(event_type="AUTH_SUBJECT_DENIED", page_size=10)
    assert rows and all(r["actor_hash"] for r in rows)
    assert all("sub-attacker-999" not in (r["actor_hash"] or "") for r in rows)
