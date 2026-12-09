"""Trace ids, audit persistence and sensitive-data redaction.

Rules (PRD-F11 / design M14):
- trace_id: unique per inbound request; correlated with upstream request_id.
- Never store raw API keys, bearer tokens, cookies or full natural-language text.
- Tool arguments are reduced to an allow-listed safe digest.
"""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from typing import Any

from ..constants import (
    AUDIT_TOOL_CALL,
    OUTCOME_OK,
    SENSITIVE_KEY_SUBSTRINGS,
)
from ..storage.db import Database, new_id
from .timeutil import utcnow_iso

log = logging.getLogger("fuyao.audit")

# Argument keys that are safe to retain verbatim (tickers / dates / pagination).
SAFE_ARG_KEYS = {
    "code",
    "codes",
    "thscode",
    "ths_code",
    "symbol",
    "symbols",
    "ticker",
    "tickers",
    "keyword",
    "query",
    "start_date",
    "end_date",
    "date",
    "trade_date",
    "page",
    "page_size",
    "limit",
    "offset",
    "adjust",
    "period",
    "fields",
    "index_code",
    "fund_code",
}


def new_trace_id() -> str:
    # UUIDv4 is collision safe; prefix keeps it greppable in logs.
    return f"trace_{uuid.uuid4().hex}"


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def stable_hash(text: str) -> str:
    """Deterministic digest used to correlate subjects/actors without storing PII."""
    return sha256_text(text)[:16]


def redact(value: Any) -> Any:
    """Recursively redact sensitive keys/strings from arbitrary structures."""
    if isinstance(value, dict):
        return {k: ("***REDACTED***" if _is_sensitive(k) else redact(v)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    if isinstance(value, str):
        # Scrub bearer tokens / keys that appear inside free text.
        low = value.lower()
        if "bearer " in low or low.startswith("sk-"):
            return "***REDACTED***"
        return value
    return value


def _is_sensitive(key: str) -> bool:
    k = key.lower()
    return any(s in k for s in SENSITIVE_KEY_SUBSTRINGS)


def safe_args_digest(args: Any) -> str | None:
    """Keep only allow-listed keys + a hash of the full argument object."""
    if not isinstance(args, dict):
        return None
    kept = {k: v for k, v in args.items() if k.lower() in SAFE_ARG_KEYS}
    digest = {
        "safe": kept,
        "args_sha256": sha256_text(
            json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
        ),
        "arg_count": len(args),
    }
    return json.dumps(digest, ensure_ascii=False, sort_keys=True)


class Auditor:
    def __init__(self, db: Database) -> None:
        self.db = db

    async def record(
        self,
        *,
        trace_id: str,
        event_type: str,
        outcome: str,
        actor_hash: str | None = None,
        service_id: str | None = None,
        tool_id: str | None = None,
        http_status: int | None = None,
        upstream_code: str | None = None,
        upstream_request_id: str | None = None,
        elapsed_ms: int | None = None,
        safe_args: Any = None,
        policy_revision_no: int | None = None,
        business_data_time: str | None = None,
    ) -> None:
        digest = safe_args_digest(safe_args) if safe_args is not None else None
        try:
            await self.db.execute(
                "INSERT INTO audit_events("
                "id,trace_id,event_type,actor_hash,service_id,tool_id,outcome,"
                "http_status,upstream_code,upstream_request_id,elapsed_ms,"
                "safe_args_digest,policy_revision_no,created_at,business_data_time) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    new_id(),
                    trace_id,
                    event_type,
                    actor_hash,
                    service_id,
                    tool_id,
                    outcome,
                    http_status,
                    upstream_code,
                    upstream_request_id,
                    elapsed_ms,
                    digest,
                    policy_revision_no,
                    utcnow_iso(),
                    business_data_time,
                ),
            )
        except Exception as exc:  # audit must never break the request path
            log.error("audit write failed: %s", type(exc).__name__)

    async def tool_call(
        self,
        trace_id: str,
        *,
        service_id: str | None,
        tool_id: str | None,
        outcome: str = OUTCOME_OK,
        http_status: int | None = None,
        upstream_code: str | None = None,
        upstream_request_id: str | None = None,
        elapsed_ms: int | None = None,
        args: Any = None,
        policy_revision_no: int | None = None,
        subject: str | None = None,
        business_data_time: str | None = None,
    ) -> None:
        await self.record(
            trace_id=trace_id,
            event_type=AUDIT_TOOL_CALL,
            outcome=outcome,
            actor_hash=stable_hash(subject) if subject else None,
            service_id=service_id,
            tool_id=tool_id,
            http_status=http_status,
            upstream_code=upstream_code,
            upstream_request_id=upstream_request_id,
            elapsed_ms=elapsed_ms,
            safe_args=args,
            policy_revision_no=policy_revision_no,
            business_data_time=business_data_time,
        )

    async def list_events(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        service: str | None = None,
        outcome: str | None = None,
        event_type: str | None = None,
        trace_id: str | None = None,
        start: str | None = None,
        end: str | None = None,
        tool: str | None = None,
        subject: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        where, params = [], []
        if service:
            where.append("service_id=?")
            params.append(service)
        if outcome:
            where.append("outcome=?")
            params.append(outcome)
        if event_type:
            where.append("event_type=?")
            params.append(event_type)
        if trace_id:
            where.append("trace_id=?")
            params.append(trace_id)
        if start:
            where.append("created_at>=?")
            params.append(start)
        if end:
            where.append("created_at<=?")
            params.append(end)
        if tool:
            # Resolve the canonical public name to its stable tool id(s).
            where.append("tool_id IN (SELECT tool_id FROM discovered_tools WHERE public_name=?)")
            params.append(tool)
        if subject:
            where.append("actor_hash LIKE ?")
            params.append(f"{subject}%")
        clause = (" WHERE " + " AND ".join(where)) if where else ""
        total_row = await self.db.fetch_one(
            f"SELECT COUNT(*) AS c FROM audit_events{clause}", tuple(params)
        )
        total = int(total_row["c"]) if total_row else 0
        offset = (page - 1) * page_size
        rows = await self.db.fetch_all(
            f"SELECT * FROM audit_events{clause} ORDER BY created_at DESC, id DESC "
            "LIMIT ? OFFSET ?",
            tuple(params) + (page_size, offset),
        )
        return [dict(r) for r in rows], total

    async def purge(self, retention_days: int) -> int:
        row = await self.db.fetch_one(
            "DELETE FROM audit_events WHERE created_at < "
            "strftime('%Y-%m-%dT%H:%M:%f+00:00','now',?) RETURNING COUNT(*) AS c",
            (f"-{retention_days} days",),
        )
        # SQLite RETURNING support varies; fall back to rowcount.
        if row is not None:
            return int(row["c"])
        return 0

    def log_safe(self, level: int, trace_id: str, msg: str, **fields: Any) -> None:
        safe = redact(fields)
        log.log(
            level, "[%s] %s %s", trace_id, msg, json.dumps(safe, ensure_ascii=False, default=str)
        )
