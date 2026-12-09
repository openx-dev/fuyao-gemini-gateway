"""Tool discovery, canonical hashing and catalog diff (PRD-F03 / M07).

- tool_id = sha256("<service>::<original_name>")
- schema_hash = sha256(canonical JSON of inputSchema)
- New tools default DISCOVERED + policy.enabled=0 (never auto-exposed).
- A changed schema hash freezes the tool (enabled -> 0) pending re-approval.
- Tools missing from a fresh listing are marked REMOVED.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any

from ..constants import (
    LIFECYCLE_DISCOVERED,
    LIFECYCLE_REMOVED,
    REFERENCE_TOOL_COUNTS,
    RISK_READ_ONLY,
    RISK_REVIEW,
    SERVICE_IDS,
)
from ..observability.audit import sha256_text
from ..observability.timeutil import utcnow_iso
from ..storage.db import Database, new_id

# Tool name fragments that imply non-read behavior -> never READ_ONLY.
_NON_READ_MARKERS = (
    "backtest",
    "order",
    "trade",
    "buy",
    "sell",
    "submit",
    "create",
    "delete",
    "update",
)


def tool_id(service_id: str, original_name: str) -> str:
    return sha256_text(f"{service_id}::{original_name}")


def public_name(service_id: str, original_name: str) -> str:
    return f"{service_id}_{original_name}"


def schema_hash(input_schema: Any) -> str:
    canonical = json.dumps(input_schema, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return sha256_text(canonical)


def classify_risk(original_name: str) -> str:
    low = original_name.lower()
    if any(m in low for m in _NON_READ_MARKERS):
        return RISK_REVIEW
    return RISK_READ_ONLY


@dataclass
class SyncResult:
    run_id: str
    added: int = 0
    changed: int = 0
    removed: int = 0
    desc_changed: int = 0
    per_service: dict[str, dict[str, Any]] = None
    errors: dict[str, str] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "added": self.added,
            "changed": self.changed,
            "removed": self.removed,
            "desc_changed": self.desc_changed,
            "per_service": self.per_service or {},
            "errors": self.errors or {},
        }


class CatalogDiscovery:
    def __init__(self, db: Database, upstreams) -> None:
        self.db = db
        self.upstreams = upstreams

    async def ensure_servers(self) -> None:
        now = utcnow_iso()
        for sid in SERVICE_IDS:
            url = self.upstreams.settings.upstream_url(sid)
            await self.db.execute(
                "INSERT INTO upstream_servers(id,name,url,enabled,updated_at) "
                "VALUES(?,?,?,1,?) ON CONFLICT(id) DO UPDATE SET url=excluded.url",
                (sid, sid, url, now),
            )

    async def list_observed(self, service_id: str) -> list[Any]:
        return await self.upstreams.discover(service_id)

    async def sync_one(self, service_id: str) -> dict[str, Any]:
        observed = await self.list_observed(service_id)
        added = changed = removed = desc_changed = 0
        desc_changed_names: list[str] = []
        now = utcnow_iso()
        seen_ids: set[str] = set()

        async with self.db.write_tx() as tx:
            for tool in observed:
                name = tool.name
                desc = getattr(tool, "description", None)
                input_schema = _schema_of(tool)
                tid = tool_id(service_id, name)
                pname = public_name(service_id, name)
                h = schema_hash(input_schema)
                seen_ids.add(tid)

                async with tx.execute(
                    "SELECT description, input_schema_sha256, lifecycle_state "
                    "FROM discovered_tools WHERE tool_id=?",
                    (tid,),
                ) as ecur:
                    existing = await ecur.fetchone()

                if existing is None:
                    await tx.execute(
                        "INSERT INTO discovered_tools(tool_id,upstream_id,original_name,"
                        "public_name,description,input_schema_json,input_schema_sha256,"
                        "risk_level,lifecycle_state,first_seen_at,last_seen_at) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (
                            tid,
                            service_id,
                            name,
                            pname,
                            desc,
                            json.dumps(input_schema, ensure_ascii=False),
                            h,
                            classify_risk(name),
                            LIFECYCLE_DISCOVERED,
                            now,
                            now,
                        ),
                    )
                    # New tools are disabled by default.
                    await tx.execute(
                        "INSERT INTO tool_policy(tool_id,enabled,updated_at) VALUES(?,0,?) "
                        "ON CONFLICT(tool_id) DO NOTHING",
                        (tid, now),
                    )
                    added += 1
                else:
                    # A tool that reappeared after removal goes back to DISCOVERED
                    # (must be reviewed); otherwise preserve its current lifecycle.
                    new_lifecycle = (
                        LIFECYCLE_DISCOVERED
                        if existing["lifecycle_state"] == LIFECYCLE_REMOVED
                        else existing["lifecycle_state"]
                    )
                    schema_changed = existing["input_schema_sha256"] != h
                    await tx.execute(
                        "UPDATE discovered_tools SET description=?, input_schema_json=?, "
                        "input_schema_sha256=?, lifecycle_state=?, last_seen_at=? WHERE tool_id=?",
                        (
                            desc,
                            json.dumps(input_schema, ensure_ascii=False),
                            h,
                            new_lifecycle,
                            now,
                            tid,
                        ),
                    )
                    if schema_changed:
                        # Freeze on drift: force re-approval before exposure.
                        await tx.execute(
                            "UPDATE tool_policy SET enabled=0, approved_schema_sha256=NULL, "
                            "reason=?, updated_at=? WHERE tool_id=?",
                            ("检测到 schema 变更，已冻结待复审", now, tid),
                        )
                        changed += 1
                    elif (existing["description"] or None) != (desc or None):
                        # Description-only diff: refresh catalog copy but do NOT
                        # freeze the approved tool (no parameter contract change).
                        desc_changed += 1
                        desc_changed_names.append(pname)

            if seen_ids:
                placeholders = ",".join("?" * len(seen_ids))
                cur = await tx.execute(
                    f"UPDATE discovered_tools SET lifecycle_state=?, last_seen_at=? "
                    f"WHERE upstream_id=? AND lifecycle_state!=? AND tool_id NOT IN ({placeholders})",
                    (LIFECYCLE_REMOVED, now, service_id, LIFECYCLE_REMOVED, *seen_ids),
                )
                removed = cur.rowcount
                # Removed tools must stop being exposed immediately.
                await tx.execute(
                    "UPDATE tool_policy SET enabled=0 WHERE tool_id IN (SELECT tool_id "
                    "FROM discovered_tools WHERE upstream_id=? AND lifecycle_state=?)",
                    (service_id, LIFECYCLE_REMOVED),
                )

        return {
            "service_id": service_id,
            "observed": len(observed),
            "added": added,
            "changed": changed,
            "desc_changed": desc_changed,
            "desc_changed_names": desc_changed_names,
            "removed": removed,
            "reference_count": REFERENCE_TOOL_COUNTS.get(service_id),
        }

    async def sync_all(self, triggered_by: str, *, services: list[str] | None = None) -> SyncResult:
        await self.ensure_servers()
        run_id = new_id("sync_")
        start = utcnow_iso()
        ids = services or list(SERVICE_IDS)
        per: dict[str, Any] = {}
        errors: dict[str, str] = {}
        totals = {"added": 0, "changed": 0, "removed": 0, "desc_changed": 0}

        async def _one(sid: str) -> None:
            try:
                r = await self.sync_one(sid)
                per[sid] = r
                totals["added"] += r["added"]
                totals["changed"] += r["changed"]
                totals["removed"] += r["removed"]
                totals["desc_changed"] += r["desc_changed"]
                await self.db.execute(
                    "UPDATE upstream_servers SET health_state='UP', last_probe_at=?, "
                    "last_success_at=?, last_error_code=NULL WHERE id=?",
                    (utcnow_iso(), utcnow_iso(), sid),
                )
            except Exception as exc:  # one failed upstream must not break others
                errors[sid] = f"{type(exc).__name__}: {str(exc)[:200]}"
                per[sid] = {"service_id": sid, "error": errors[sid]}
                await self.db.execute(
                    "UPDATE upstream_servers SET health_state='DOWN', last_probe_at=?, "
                    "last_error_code=? WHERE id=?",
                    (utcnow_iso(), type(exc).__name__, sid),
                )

        await asyncio.gather(*[_one(sid) for sid in ids])
        result_status = "OK" if not errors else ("PARTIAL" if len(errors) < len(ids) else "FAILED")
        finish = utcnow_iso()
        await self.db.execute(
            "INSERT INTO sync_runs(id,triggered_by,started_at,finished_at,result,"
            "added_count,changed_count,removed_count,diagnostics_json) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                run_id,
                triggered_by,
                start,
                finish,
                result_status,
                totals["added"],
                totals["changed"],
                totals["removed"],
                json.dumps(
                    {"per_service": per, "errors": errors, "desc_changed": totals["desc_changed"]},
                    ensure_ascii=False,
                ),
            ),
        )
        return SyncResult(
            run_id,
            totals["added"],
            totals["changed"],
            totals["removed"],
            totals["desc_changed"],
            per,
            errors,
        )


def _schema_of(tool: Any) -> dict[str, Any]:
    schema = getattr(tool, "input_schema", None) or getattr(tool, "inputSchema", None)
    if schema is None and isinstance(tool, dict):
        schema = tool.get("inputSchema")
    return dict(schema or {"type": "object", "properties": {}})
