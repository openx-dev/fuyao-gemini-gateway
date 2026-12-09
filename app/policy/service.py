"""Tool policy runtime: approved-tool snapshot and immutable revisions (F04).

A tool is exposed to Gemini only when:
  upstream enabled AND policy.enabled=1
  AND policy.approved_schema_sha256 == discovered.input_schema_sha256
  AND lifecycle_state != REMOVED
Each publish creates an immutable policy_revisions row with a SHA-256 digest.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from ..observability.audit import sha256_text
from ..observability.timeutil import utcnow_iso
from ..storage.db import Database, new_id


@dataclass(frozen=True)
class ApprovedTool:
    tool_id: str
    service_id: str
    original_name: str
    public_name: str
    schema_sha256: str
    input_schema: dict[str, Any]
    risk_level: str = "REVIEW"


class PolicyService:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = asyncio.Lock()
        self._by_public: dict[str, ApprovedTool] = {}
        self._revision_no = 0

    async def reload(self) -> None:
        rows = await self.db.fetch_all(
            "SELECT t.tool_id, t.upstream_id, t.original_name, t.public_name, "
            "t.input_schema_json, t.input_schema_sha256, t.lifecycle_state, "
            "t.risk_level, p.enabled, p.approved_schema_sha256, u.enabled AS svc_enabled "
            "FROM discovered_tools t "
            "JOIN tool_policy p ON p.tool_id=t.tool_id "
            "JOIN upstream_servers u ON u.id=t.upstream_id "
            "WHERE p.enabled=1 AND u.enabled=1 AND t.lifecycle_state!=? "
            "AND p.approved_schema_sha256=t.input_schema_sha256",
            ("REMOVED",),
        )
        snap: dict[str, ApprovedTool] = {}
        for r in rows:
            snap[r["public_name"]] = ApprovedTool(
                tool_id=r["tool_id"],
                service_id=r["upstream_id"],
                original_name=r["original_name"],
                public_name=r["public_name"],
                schema_sha256=r["input_schema_sha256"],
                input_schema=json.loads(r["input_schema_json"]),
                risk_level=r["risk_level"],
            )
        rev = await self.db.fetch_one("SELECT MAX(revision_no) AS n FROM policy_revisions")
        async with self._lock:
            self._by_public = snap
            self._revision_no = int(rev["n"]) if rev and rev["n"] else 0

    @property
    def revision_no(self) -> int:
        return self._revision_no

    def public_names(self) -> set[str]:
        return set(self._by_public)

    def get(self, public_name: str) -> ApprovedTool | None:
        return self._by_public.get(public_name)

    def all_tools(self) -> list[ApprovedTool]:
        return list(self._by_public.values())

    def count_for_service(self, service_id: str) -> int:
        return sum(1 for t in self._by_public.values() if t.service_id == service_id)

    # ---- admin operations -------------------------------------------------
    async def set_tool_policy(
        self, tool_id: str, *, enabled: bool, reason: str, approved_by: str
    ) -> dict[str, Any]:
        row = await self.db.fetch_one(
            "SELECT input_schema_sha256, risk_level, lifecycle_state FROM discovered_tools "
            "WHERE tool_id=?",
            (tool_id,),
        )
        if row is None:
            raise KeyError("tool not found")
        if enabled and row["lifecycle_state"] == "REMOVED":
            raise ValueError("cannot approve a removed tool")
        approved_hash = row["input_schema_sha256"] if enabled else None
        now = utcnow_iso()
        async with self.db.write_tx() as tx:
            await tx.execute(
                "INSERT INTO tool_policy(tool_id,enabled,approved_schema_sha256,approved_by,"
                "approved_at,reason,updated_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(tool_id) DO UPDATE SET enabled=excluded.enabled, "
                "approved_schema_sha256=excluded.approved_schema_sha256, "
                "approved_by=excluded.approved_by, approved_at=excluded.approved_at, "
                "reason=excluded.reason, updated_at=excluded.updated_at",
                (
                    tool_id,
                    1 if enabled else 0,
                    approved_hash,
                    approved_by if enabled else None,
                    now if enabled else None,
                    reason,
                    now,
                ),
            )
            if enabled:
                await tx.execute(
                    "UPDATE discovered_tools SET lifecycle_state='ACTIVE' WHERE tool_id=?",
                    (tool_id,),
                )
        await self.reload()
        rev = await self.snapshot_revision(approved_by, reason)
        return {"tool_id": tool_id, "enabled": enabled, "revision_no": rev}

    async def snapshot_revision(self, created_by: str, reason: str) -> int:
        rows = await self.db.fetch_all(
            "SELECT t.public_name, t.input_schema_sha256, p.enabled, u.enabled AS svc "
            "FROM discovered_tools t JOIN tool_policy p ON p.tool_id=t.tool_id "
            "JOIN upstream_servers u ON u.id=t.upstream_id ORDER BY t.public_name"
        )
        snapshot = [
            {
                "public_name": r["public_name"],
                "hash": r["input_schema_sha256"],
                "exposed": bool(r["enabled"] and r["svc"]),
            }
            for r in rows
        ]
        body = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest = sha256_text(body)
        next_no = (await self.current_max_rev()) + 1
        await self.db.execute(
            "INSERT INTO policy_revisions(revision_id,revision_no,policy_json,policy_sha256,"
            "created_by,created_at) VALUES(?,?,?,?,?,?)",
            (new_id("rev_"), next_no, body, digest, created_by, utcnow_iso()),
        )
        await self.reload()
        return next_no

    async def current_max_rev(self) -> int:
        row = await self.db.fetch_one("SELECT MAX(revision_no) AS n FROM policy_revisions")
        return int(row["n"]) if row and row["n"] else 0

    async def list_revisions(self, page: int = 1, page_size: int = 20) -> tuple[list, int]:
        total_row = await self.db.fetch_one("SELECT COUNT(*) AS c FROM policy_revisions")
        total = int(total_row["c"])
        rows = await self.db.fetch_all(
            "SELECT revision_id,revision_no,policy_sha256,created_by,created_at FROM "
            "policy_revisions ORDER BY revision_no DESC LIMIT ? OFFSET ?",
            (page_size, (page - 1) * page_size),
        )
        return [dict(r) for r in rows], total

    async def rollback_to_revision(self, revision_no: int, *, by: str) -> int:
        row = await self.db.fetch_one(
            "SELECT policy_json FROM policy_revisions WHERE revision_no=?", (revision_no,)
        )
        if row is None:
            raise KeyError("revision not found")
        snapshot = json.loads(row["policy_json"])
        async with self.db.write_tx() as tx:
            for item in snapshot:
                exposed = 1 if item["exposed"] else 0
                approved_hash = item["hash"] if item["exposed"] else None
                await tx.execute(
                    "UPDATE tool_policy SET enabled=?, approved_schema_sha256=?, updated_at=? "
                    "WHERE tool_id=(SELECT tool_id FROM discovered_tools WHERE public_name=?)",
                    (exposed, approved_hash, utcnow_iso(), item["public_name"]),
                )
        await self.reload()
        return await self.snapshot_revision(by, f"回滚到版本 #{revision_no}")
