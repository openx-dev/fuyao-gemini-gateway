"""Shared helpers for admin HTML/JSON endpoints."""

from __future__ import annotations

import json
from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse

from ..observability.audit import new_trace_id
from ..observability.timeutil import utcnow_iso
from ..registry import services


def envelope(
    data: Any = None,
    *,
    ok: bool = True,
    error: dict | None = None,
    trace_id: str | None = None,
    status_code: int = 200,
) -> JSONResponse:
    return JSONResponse(
        {
            "ok": ok,
            "data": data,
            "error": error,
            "trace_id": trace_id or new_trace_id(),
            "timestamp": utcnow_iso(),
        },
        status_code=status_code,
    )


def error_response(code: str, message: str, status_code: int, trace_id: str) -> JSONResponse:
    return envelope(
        ok=False,
        error={"code": code, "message": message},
        trace_id=trace_id,
        status_code=status_code,
    )


def clamp_pagination(request: Request) -> tuple[int, int]:
    try:
        page = int(request.query_params.get("page", 1))
    except (TypeError, ValueError):
        page = 1
    try:
        page_size = int(request.query_params.get("page_size", 20))
    except (TypeError, ValueError):
        page_size = 20
    page = max(1, min(page, 10000))
    page_size = max(1, min(page_size, 100))
    return page, page_size


async def read_json(request: Request) -> dict[str, Any]:
    try:
        body = await request.json()
        return body if isinstance(body, dict) else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}


def is_htmx_or_json(request: Request) -> bool:
    accept = request.headers.get("accept", "")
    return "application/json" in accept or request.headers.get("x-requested-with") == "fetch"


async def require_session(request: Request):
    """Return session or raise 401/redirect."""
    svc = services()
    return await svc.admin_auth.current_session(request)
