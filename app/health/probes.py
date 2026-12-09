"""Liveness/readiness and low-frequency upstream probes + in-app alerts (F10).

Probes prefer cheap tools/list (discovery) and never issue paid market-data
calls. Results persist per service; the loop runs on PROBE_INTERVAL_SECONDS.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import ssl
import time
import urllib.error
import urllib.request
from typing import Any

from ..constants import (
    AUDIT_AUTH_DENIED,
    AUDIT_PROBE,
    HEALTH_DEGRADED,
    HEALTH_DOWN,
    HEALTH_UNKNOWN,
    HEALTH_UP,
    OUTCOME_ERROR,
    OUTCOME_OK,
    SERVICE_IDS,
)
from ..observability.timeutil import utcnow_iso
from ..storage.db import new_id


async def liveness() -> dict[str, Any]:
    return {"status": "alive", "time": utcnow_iso()}


_HTTP_HINTS = {
    "endpoint_not_found": "端点不存在（404/410）：请核对服务地址与路径，勿使用任意域名",
    "auth": "Key、配额或权限问题（401/403）：检查扶摇 API Key 是否有效且已开通该服务",
    "quota": "上游限流（429）：请稍后重试",
    "tls": "TLS 证书校验失败：证书链不受信或与域名不匹配",
    "network": "网络不可达 / DNS 解析失败 / 连接超时",
    "reachable": "端点可达（HTTP %s）但 MCP 握手失败，请查看 trace 定位",
}


def _raw_http_probe_sync(url: str, key: str, timeout: float) -> dict[str, Any]:
    """Cheap single POST to read the *real* HTTP status (MCP transport flattens
    non-JSON bodies, so 404 vs 401 cannot be told apart via tools/list)."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    if key:
        headers["X-api-key"] = key
    req = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ssl.create_default_context()):
            return {
                "http_status": 200,
                "category": "reachable",
                "hint": _HTTP_HINTS["reachable"] % 200,
            }
    except urllib.error.HTTPError as exc:
        status = exc.code
        if status in (404, 410):
            cat = "endpoint_not_found"
        elif status in (401, 403):
            cat = "auth"
        elif status == 429:
            cat = "quota"
        else:
            cat = "reachable"
        hint = _HTTP_HINTS[cat]
        return {
            "http_status": status,
            "category": cat,
            "hint": hint % status if "%s" in hint else hint,
        }
    except ssl.SSLError:
        return {"http_status": None, "category": "tls", "hint": _HTTP_HINTS["tls"]}
    except (urllib.error.URLError, TimeoutError, OSError):
        return {"http_status": None, "category": "network", "hint": _HTTP_HINTS["network"]}


async def raw_http_probe(url: str, key: str, timeout: float = 5.0) -> dict[str, Any]:
    return await asyncio.to_thread(_raw_http_probe_sync, url, key, timeout)


async def readiness(svc) -> dict[str, Any]:
    db_ok = await svc.db.is_writable()
    missing = svc.settings.missing_critical_config()
    status = "READY" if db_ok and not missing and svc.published else "NOT_READY"
    return {
        "status": status,
        "db_writable": db_ok,
        "published": svc.published,
        "missing_config": missing,
        "state": svc.state,
        "time": utcnow_iso(),
    }


class HealthMonitor:
    def __init__(self, svc) -> None:
        self.svc = svc
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def probe_service(self, service_id: str) -> dict[str, Any]:
        start = time.perf_counter()
        try:
            tools = await self.svc.upstreams.discover(service_id)
            latency = int((time.perf_counter() - start) * 1000)
            await self.svc.db.execute(
                "UPDATE upstream_servers SET health_state='UP', last_probe_at=?, "
                "last_success_at=?, last_latency_ms=?, last_error_code=NULL WHERE id=?",
                (utcnow_iso(), utcnow_iso(), latency, service_id),
            )
            await self._resolve_alerts(service_id)
            await self.svc.auditor.record(
                trace_id=f"probe_{service_id}_{int(time.time())}",
                event_type=AUDIT_PROBE,
                outcome=OUTCOME_OK,
                service_id=service_id,
                elapsed_ms=latency,
            )
            await self._recompute_overall()
            return {
                "service_id": service_id,
                "status": HEALTH_UP,
                "tool_count": len(tools),
                "elapsed_ms": latency,
            }
        except Exception as exc:
            latency = int((time.perf_counter() - start) * 1000)
            code = type(exc).__name__
            await self.svc.db.execute(
                "UPDATE upstream_servers SET health_state='DOWN', last_probe_at=?, "
                "last_latency_ms=?, last_error_code=? WHERE id=?",
                (utcnow_iso(), latency, code, service_id),
            )
            await self._open_alert(service_id, f"{service_id} 上游不可达：{code}")
            await self.svc.auditor.record(
                trace_id=f"probe_{service_id}_{int(time.time())}",
                event_type=AUDIT_PROBE,
                outcome=OUTCOME_ERROR,
                service_id=service_id,
                elapsed_ms=latency,
                upstream_code=code,
            )
            await self._recompute_overall()
            return {
                "service_id": service_id,
                "status": HEALTH_DOWN,
                "error": code,
                "elapsed_ms": latency,
            }

    async def probe_all(self) -> list[dict[str, Any]]:
        results = await asyncio.gather(
            *[self.probe_service(sid) for sid in SERVICE_IDS], return_exceptions=True
        )
        out: list[dict] = []
        for sid, r in zip(SERVICE_IDS, results, strict=True):
            out.append(
                r
                if isinstance(r, dict)
                else {"service_id": sid, "status": HEALTH_DOWN, "error": str(r)}
            )
        await self._recompute_overall()
        return out

    async def _recompute_overall(self) -> None:
        rows = await self.svc.db.fetch_all("SELECT health_state FROM upstream_servers")
        states = [r["health_state"] for r in rows]
        if not states:
            self.svc.state = HEALTH_UNKNOWN
        elif all(s == HEALTH_UP for s in states):
            self.svc.state = HEALTH_UP
        elif any(s == HEALTH_UP for s in states):
            self.svc.state = HEALTH_DEGRADED
        else:
            self.svc.state = HEALTH_DOWN

    async def _open_alert(self, target: str, summary: str) -> None:
        existing = await self.svc.db.fetch_one(
            "SELECT id FROM alert_events WHERE target_id=? AND status='OPEN'", (target,)
        )
        if existing:
            return
        await self.svc.db.execute(
            "INSERT INTO alert_events(id,alert_type,severity,target_id,status,summary,created_at)"
            " VALUES(?,?,?,?, 'OPEN',?,?)",
            (new_id("alt_"), "UPSTREAM_DOWN", "warning", target, summary, utcnow_iso()),
        )

    async def _resolve_alerts(self, target: str) -> None:
        await self.svc.db.execute(
            "UPDATE alert_events SET status='RESOLVED', resolved_at=? WHERE target_id=? AND status='OPEN'",
            (utcnow_iso(), target),
        )

    async def list_alerts(self, status: str = "OPEN") -> list[dict[str, Any]]:
        rows = await self.svc.db.fetch_all(
            "SELECT * FROM alert_events WHERE status=? ORDER BY created_at DESC", (status,)
        )
        return [dict(r) for r in rows]

    async def stats(self) -> dict[str, Any]:
        window_start = "strftime('%Y-%m-%dT%H:%M:%f+00:00','now','-1 day')"
        rows = await self.svc.db.fetch_all(
            "SELECT service_id, outcome, COUNT(*) AS c, AVG(elapsed_ms) AS avg_ms, "
            "MAX(elapsed_ms) AS pmax FROM audit_events WHERE event_type='TOOL_CALL' AND "
            f"created_at >= {window_start} GROUP BY service_id, outcome"
        )
        per: dict[str, dict[str, Any]] = {}
        for r in rows:
            d = per.setdefault(
                r["service_id"], {"calls": 0, "errors": 0, "avg_ms": 0, "p95_ms": None}
            )
            if r["outcome"] == OUTCOME_OK:
                d["calls"] += int(r["c"])
            else:
                d["errors"] += int(r["c"])
            d["avg_ms"] = int(r["avg_ms"] or 0)
        # P95 latency per service (nearest-rank over the last 24h samples).
        lat_rows = await self.svc.db.fetch_all(
            "SELECT service_id, elapsed_ms FROM audit_events "
            "WHERE event_type='TOOL_CALL' AND elapsed_ms IS NOT NULL AND "
            f"created_at >= {window_start} ORDER BY service_id, elapsed_ms"
        )
        lat: dict[str, list[int]] = {}
        for r in lat_rows:
            lat.setdefault(r["service_id"], []).append(int(r["elapsed_ms"]))
        for sid, samples in lat.items():
            rank = max(1, int(round(0.95 * len(samples))))
            per.setdefault(sid, {"calls": 0, "errors": 0, "avg_ms": 0, "p95_ms": None})
            per[sid]["p95_ms"] = samples[rank - 1]
        for d in per.values():
            total = d["calls"] + d["errors"]
            d["failure_rate"] = round(d["errors"] / total, 4) if total else 0.0
        denied_row = await self.svc.db.fetch_one(
            "SELECT COUNT(*) AS c FROM audit_events WHERE event_type=? AND "
            f"created_at >= {window_start}",
            (AUDIT_AUTH_DENIED,),
        )
        upstreams = [
            dict(r)
            for r in await self.svc.db.fetch_all(
                "SELECT id,health_state,last_probe_at,last_success_at,last_latency_ms,"
                "last_error_code,enabled FROM upstream_servers ORDER BY id"
            )
        ]
        return {
            "overall": self.svc.state,
            "upstreams": upstreams,
            "calls_24h": per,
            "denied_24h": int(denied_row["c"]) if denied_row else 0,
            "disk_low": bool(getattr(self.svc, "disk_low", False)),
        }

    async def check_disk(self) -> bool:
        """F10: alert + flag low disk; the flag pauses non-audit admin writes."""
        min_mb = int(getattr(self.svc.settings, "disk_free_min_mb", 200) or 0)
        free_mb = shutil.disk_usage(self.svc.db.path.parent).free // (1024 * 1024)
        low = min_mb > 0 and free_mb < min_mb
        self.svc.disk_low = low
        if low:
            await self._open_alert(
                "disk", f"磁盘剩余空间仅 {free_mb} MiB（阈值 {min_mb} MiB），已暂停审计之外的写操作"
            )
        else:
            await self._resolve_alerts("disk")
        return low

    async def run_loop(self) -> None:
        interval = self.svc.settings.probe_interval_seconds
        while not self._stop.is_set():
            with contextlib.suppress(Exception):
                await self.check_disk()
            with contextlib.suppress(Exception):
                await self.probe_all()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=interval)

    def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self.run_loop())

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
