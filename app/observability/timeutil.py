"""UTC time helpers and freshness metadata semantics (PRD-F08 / design 9.2)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

# Asia/Shanghai for display layer. Audit storage stays UTC.
SHANGHAI_OFFSET = "+08:00"
_SHANGHAI_TZ = timezone(timedelta(hours=8))


def utcnow() -> datetime:
    return datetime.now(UTC)


def utcnow_iso() -> str:
    return utcnow().isoformat(timespec="milliseconds")


def iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat(timespec="milliseconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        v = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(v)
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    except ValueError:
        return None


def to_shanghai(value: str | datetime | None) -> str | None:
    dt = value if isinstance(value, datetime) else parse_iso(value)
    if dt is None:
        return None
    return dt.astimezone(_SHANGHAI_TZ).strftime("%Y-%m-%d %H:%M:%S %z")


def freshness_metadata(trace_id: str, service_id: str) -> dict[str, Any]:
    """Outer metadata added by the *proxy*.

    `responded_at` is the moment the gateway observed the upstream response. It
    is explicitly NOT a market-data timestamp. Business timestamps, when present
    in the payload, are left untouched and remain the authoritative data time.
    """
    return {
        "provider": "同花顺扶摇金融数据 API",
        "upstream_service": service_id,
        "requested_at": utcnow_iso(),
        "responded_at": utcnow_iso(),
        "trace_id": trace_id,
        "time_note": "responded_at 为网关收到结果的查询时间，非行情时间；行情/净值时间以上游返回字段为准。",
    }
