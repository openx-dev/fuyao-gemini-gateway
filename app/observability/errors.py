"""Gateway error model and upstream response classification (design section 9).

Error precedence: HTTP status -> MCP protocol error -> Fuyao business code.
HTTP 200 with business code=4001 is still a rate limit, never a success.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from ..constants import (
    ERR_AUTH_REQUIRED,
    ERR_AUTH_SUBJECT_DENIED,
    ERR_CONNECTION_ERROR,
    ERR_DATA_CONTRACT,
    ERR_GATEWAY_RATE_LIMIT,
    ERR_INPUT_INVALID,
    ERR_POLICY_DENIED,
    ERR_RESPONSE_TOO_LARGE,
    ERR_TLS_ERROR,
    ERR_UPSTREAM_FORBIDDEN,
    ERR_UPSTREAM_LIMITED,
    ERR_UPSTREAM_SCHEMA_DRIFT,
    ERR_UPSTREAM_TIMEOUT,
    ERR_UPSTREAM_UNAUTHORIZED,
    ERROR_HTTP_STATUS,
    ERROR_USER_GUIDANCE,
)

# Fuyao business codes that map to a rate limit even inside HTTP 200 bodies.
FUYAO_RATE_LIMIT_CODES = {"4001", 4001}


class GatewayError(Exception):
    """Classified, safe-to-show error. Never carries secrets or stack frames."""

    def __init__(
        self,
        code: str,
        message: str | None = None,
        *,
        trace_id: str = "",
        retry_after: float | None = None,
        upstream_request_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        self.code = code
        self.trace_id = trace_id
        self.retry_after = retry_after
        self.upstream_request_id = upstream_request_id
        self.details = details or {}
        self.message = message or ERROR_USER_GUIDANCE.get(code, "请求处理失败，请稍后再试。")
        super().__init__(f"{code}: {self.message}")

    @property
    def http_status(self) -> int:
        return ERROR_HTTP_STATUS.get(self.code, 500)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.trace_id:
            d["trace_id"] = self.trace_id
        if self.retry_after is not None:
            d["retry_after"] = self.retry_after
        if self.upstream_request_id:
            d["request_id"] = self.upstream_request_id
        return d


@dataclass
class UpstreamOutcome:
    ok: bool
    error_code: str | None = None
    retry_after: float | None = None
    request_id: str | None = None
    raw: Any = None
    notes: list[str] = field(default_factory=list)


def classify_http_status(status: int, body: Any = None) -> str | None:
    """Return an internal error code, or None when transport-level is OK."""
    if status == 401:
        return ERR_UPSTREAM_UNAUTHORIZED
    if status == 403:
        return ERR_UPSTREAM_FORBIDDEN
    if status == 408:
        return ERR_UPSTREAM_TIMEOUT
    if status == 429:
        return ERR_UPSTREAM_LIMITED
    if status in {502, 503, 504}:
        return ERR_CONNECTION_ERROR
    if 200 <= status < 300:
        code = _business_code(body)
        if code in FUYAO_RATE_LIMIT_CODES:
            return ERR_UPSTREAM_LIMITED
        return None
    if 400 <= status < 500:
        # 400/404/422 from upstream indicate malformed contract or missing tool.
        return ERR_DATA_CONTRACT
    return ERR_CONNECTION_ERROR


def _business_code(body: Any) -> Any:
    if isinstance(body, dict):
        for key in ("code", "error_code", "errcode", "status_code"):
            if key in body:
                return body[key]
        err = body.get("error")
        if isinstance(err, dict):
            return err.get("code")
    return None


def extract_request_id(body: Any, headers: Any = None) -> str | None:
    if isinstance(body, dict):
        for key in ("request_id", "requestId", "req_id", "trace_id"):
            if body.get(key):
                return str(body[key])
    if headers is not None:
        for key in ("x-request-id", "x-trace-id", "request-id"):
            val = headers.get(key) if hasattr(headers, "get") else None
            if val:
                return str(val)
    return None


__all__ = [
    "GatewayError",
    "UpstreamOutcome",
    "classify_http_status",
    "extract_request_id",
    "ERR_INPUT_INVALID",
    "ERR_AUTH_REQUIRED",
    "ERR_AUTH_SUBJECT_DENIED",
    "ERR_POLICY_DENIED",
    "ERR_GATEWAY_RATE_LIMIT",
    "ERR_RESPONSE_TOO_LARGE",
    "ERR_TLS_ERROR",
    "ERR_UPSTREAM_SCHEMA_DRIFT",
]
