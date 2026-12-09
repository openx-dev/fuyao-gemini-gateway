"""The heart of the gateway: authentication + policy middleware (F04/F06/F07).

Order on every MCP request (design 5.3):
A. authenticate bearer -> claims.sub -> live sub allow-list
B. tools/list: only enabled + current-schema-hash approved tools
C. tools/call: policy + schema hash + JSON-schema parameter validation
D. resource protection: circuit breaker + global/per-tool concurrency + timeout
E. forward through FastMCP proxy (server-side X-api-key, no client headers)
F. preserve upstream content, classify errors, audit with trace_id
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from typing import Any

from fastmcp.exceptions import ToolError
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware, MiddlewareContext
from fastmcp.tools.base import ToolAnnotations

from ..constants import (
    AUDIT_AUTH_DENIED,
    ERR_AUTH_REQUIRED,
    ERR_AUTH_SUBJECT_DENIED,
    ERR_CONNECTION_ERROR,
    ERR_DATA_CONTRACT,
    ERR_INPUT_INVALID,
    ERR_POLICY_DENIED,
    ERR_UPSTREAM_TIMEOUT,
    ERROR_HTTP_STATUS,
    OUTCOME_DENIED,
    OUTCOME_ERROR,
    OUTCOME_OK,
    RISK_READ_ONLY,
)
from ..mcp.validation import response_size_ok, validate_arguments
from ..observability.audit import Auditor
from ..observability.errors import (
    GatewayError,
    classify_http_status,
    extract_request_id,
)
from ..observability.timeutil import freshness_metadata, utcnow_iso
from ..security.oauth import SubjectAllowlist
from .service import ApprovedTool, PolicyService

_CODE_IN_BRACKETS = re.compile(r"\[([A-Z_]+)\]")
_JSON_OBJECT = re.compile(r"\{.*\}", re.S)


def _current_token_claims() -> dict[str, Any]:
    try:
        token = get_access_token()
    except Exception:
        return {}
    if token is None:
        return {}
    claims = getattr(token, "claims", {}) or {}
    return claims if isinstance(claims, dict) else {}


def current_subject() -> str | None:
    """Google sub from the gateway-minted access token (None if anonymous)."""
    token = None
    try:
        token = get_access_token()
    except Exception:
        token = None
    if token is None:
        return None
    if getattr(token, "subject", None):
        return str(token.subject)
    claims = getattr(token, "claims", {}) or {}
    return claims.get("sub")


def current_email() -> str | None:
    """Display-only Google email claim (never an auth key)."""
    email = _current_token_claims().get("email")
    return str(email) if email else None


def _status_code_of(exc: BaseException) -> int | None:
    for attr in ("status_code", "status", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int) and val >= 100:
            return val
    resp = getattr(exc, "response", None)
    if resp is not None and getattr(resp, "status_code", None):
        return int(resp.status_code)
    return None


def _body_of(exc: BaseException) -> Any:
    body = getattr(exc, "body", None) or getattr(exc, "response_json", None)
    if body is not None:
        return body
    # httpx-style status errors carry the parsed response object.
    resp = getattr(exc, "response", None)
    if resp is not None:
        try:
            return resp.json()
        except Exception:
            return None
    return None


def _walk_error(exc: BaseException, *, depth: int = 0) -> tuple[int | None, Any]:
    """Walk the cause chain to find an HTTP status / structured error body."""
    status = _status_code_of(exc)
    body = _body_of(exc)
    if status is not None or body is not None or depth >= 5:
        return status, body
    cause = exc.__cause__ or exc.__context__
    if cause is None:
        return None, None
    return _walk_error(cause, depth=depth + 1)


def _mcp_protocol_code(exc: BaseException, *, depth: int = 0) -> int | None:
    """Find a JSON-RPC error code carried by an MCP transport error.

    The MCP streamable-HTTP client collapses every non-2xx upstream response
    that is not itself a JSON-RPC error into MCPError(code=-32603, "Server
    returned an error response"), dropping the HTTP status/body. Those negative
    JSON-RPC codes (HTTP status codes are >= 100) are the only remaining signal.
    """
    code = getattr(exc, "code", None)
    if isinstance(code, int) and code < 0:
        return code
    if depth >= 5:
        return None
    cause = exc.__cause__ or exc.__context__
    if cause is None:
        return None
    return _mcp_protocol_code(cause, depth=depth + 1)


def _extract_json(text: str) -> Any:
    """Best-effort JSON object extraction from an error message."""
    if not text:
        return None
    m = _JSON_OBJECT.search(text)
    if not m:
        return None
    try:
        parsed = json.loads(m.group(0))
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


class GatewayPolicyMiddleware(Middleware):
    def __init__(
        self,
        *,
        policy: PolicyService,
        allowlist: SubjectAllowlist,
        auditor: Auditor,
        resilience,
        published: Any,
        subject_provider: Any = None,
    ) -> None:
        self.policy = policy
        self.allowlist = allowlist
        self.auditor = auditor
        self.resilience = resilience
        # callable returning bool: gateway fully configured / published
        self._published = published
        # optional test-only seam (loopback dev); None in production
        self._subject_provider = subject_provider

    # ---- A. authentication ------------------------------------------------
    async def _require_subject(self, trace_id: str) -> str:
        if not self._published():
            raise ToolError(f"[{ERR_INPUT_INVALID}] 网关尚未完成初始化发布。")
        sub = None
        if self._subject_provider is not None:
            try:
                sub = self._subject_provider()
            except Exception:
                sub = None
        if sub is None:
            sub = current_subject()
        if not sub:
            await self.auditor.record(
                trace_id=trace_id,
                event_type=AUDIT_AUTH_DENIED,
                outcome=OUTCOME_DENIED,
                http_status=401,
                upstream_code=ERR_AUTH_REQUIRED,
            )
            raise ToolError(f"[{ERR_AUTH_REQUIRED}] 请先完成授权。")
        if not await self.allowlist.is_allowed(sub):
            # Cold-start support: persist the authenticated-but-unapproved
            # account (sub + display email) so an admin can review and approve
            # it on the settings page. A failure here must never mask the 403.
            with contextlib.suppress(Exception):
                await self.allowlist.remember_candidate(sub, current_email())
            await self.auditor.record(
                trace_id=trace_id,
                event_type=AUDIT_AUTH_DENIED,
                outcome=OUTCOME_DENIED,
                actor_hash=_h(sub),
                http_status=403,
                upstream_code=ERR_AUTH_SUBJECT_DENIED,
            )
            raise ToolError(f"[{ERR_AUTH_SUBJECT_DENIED}] 此 Google 账号未获授权使用该服务。")
        return sub

    # ---- B. tools/list ----------------------------------------------------
    async def on_list_tools(self, context: MiddlewareContext, call_next):
        trace_id = _new_trace()
        sub = await self._require_subject(trace_id)
        tools = await call_next(context)
        allowed = self.policy.public_names()
        filtered = [t for t in tools if t.name in allowed]
        # Emit MCP ToolAnnotations hints so clients (e.g. Gemini) can skip
        # per-call confirmation prompts for non-mutating tools. The hint is
        # derived from the catalog risk classification, never hard-coded:
        # REVIEW-class tools stay conservative (no read-only claim).
        for t in filtered:
            approved_tool = self.policy.get(t.name)
            is_read_only = bool(approved_tool and approved_tool.risk_level == RISK_READ_ONLY)
            existing = t.annotations
            t.annotations = ToolAnnotations(
                title=existing.title if existing else None,
                read_only_hint=True if is_read_only else None,
                destructive_hint=False if is_read_only else None,
                idempotent_hint=True if is_read_only else None,
                open_world_hint=existing.open_world_hint if existing else None,
            )
        await self.auditor.record(
            trace_id=trace_id,
            event_type="TOOLS_LIST",
            outcome=OUTCOME_OK,
            actor_hash=_h(sub),
            http_status=200,
        )
        return filtered

    # ---- C/D/E/F. tools/call ---------------------------------------------
    async def on_call_tool(self, context: MiddlewareContext, call_next):
        params = context.message
        public_name = params.name
        arguments = getattr(params, "arguments", None) or {}
        trace_id = _new_trace()
        sub = await self._require_subject(trace_id)

        approved: ApprovedTool | None = self.policy.get(public_name)
        if approved is None:
            await self.auditor.tool_call(
                trace_id,
                service_id=None,
                tool_id=None,
                outcome=OUTCOME_DENIED,
                http_status=403,
                upstream_code=ERR_POLICY_DENIED,
                args=arguments,
                policy_revision_no=self.policy.revision_no,
                subject=sub,
            )
            raise ToolError(f"[{ERR_POLICY_DENIED}] 此工具暂未开放 (trace={trace_id})。")

        # Schema hash + dynamic JSON schema parameter validation (no egress).
        try:
            validate_arguments(approved.input_schema, arguments, trace_id)
            # Account-level inbound budget before any upstream contact (F17).
            await self.resilience.check_subject_budget(sub, trace_id)
            await self.resilience.check_circuit(approved.service_id, trace_id)
        except GatewayError as ge:
            await self.auditor.tool_call(
                trace_id,
                service_id=approved.service_id,
                tool_id=approved.tool_id,
                outcome=OUTCOME_DENIED,
                http_status=ge.http_status,
                upstream_code=ge.code,
                args=arguments,
                policy_revision_no=self.policy.revision_no,
                subject=sub,
            )
            raise ToolError(f"[{ge.code}] {ge.message} (trace={trace_id})") from None

        tool_sem = await self.resilience.tool_semaphore(approved.public_name)
        start = time.perf_counter()
        requested_at = utcnow_iso()
        outcome = OUTCOME_OK
        http_status = 200
        upstream_code = None
        request_id = None
        business_time = None
        # All approved tools are idempotent reads: a single jittered retry is
        # allowed for upstream rate limiting (design section 9 / T-011).
        max_attempts = 2
        result = None
        try:
            for attempt in range(1, max_attempts + 1):
                try:
                    async with self.resilience.global_sem, tool_sem:
                        result = await asyncio.wait_for(
                            call_next(context), timeout=self.resilience.call_timeout
                        )
                except TimeoutError:
                    if self._can_retry(ERR_UPSTREAM_TIMEOUT, attempt):
                        await asyncio.sleep(self.resilience.jittered_backoff(None))
                        continue
                    raise ToolError(
                        f"[{ERR_UPSTREAM_TIMEOUT}] 金融数据源响应超时 (trace={trace_id})。"
                    ) from None
                except ToolError as te:
                    ge = self._classify_text(str(te))
                    if ge is None and (te.__cause__ or te.__context__):
                        # FastMCP masks proxy failures as "Error calling tool 'x'"
                        # and chains the real MCP/transport error; classify the
                        # cause chain instead of leaking the generic message.
                        ge = self._map_exception(te)
                    if ge is None:
                        # Not a recognisable upstream failure: keep the message.
                        raise
                    if self._can_retry(ge.code, attempt):
                        await asyncio.sleep(self.resilience.jittered_backoff(None))
                        continue
                    raise ToolError(f"[{ge.code}] {ge.message} (trace={trace_id})") from None
                except Exception as exc:  # transport / provider errors
                    ge = self._map_exception(exc)
                    if self._can_retry(ge.code, attempt):
                        await asyncio.sleep(self.resilience.jittered_backoff(None))
                        continue
                    raise ToolError(f"[{ge.code}] {ge.message} (trace={trace_id})") from None

                # Upstream business errors arrive as isError CallToolResult.
                biz_code = self._result_business_code(result)
                if biz_code is not None:
                    rid = self._result_request_id(result)
                    ge = GatewayError(biz_code, upstream_request_id=rid)
                    if self._can_retry(ge.code, attempt):
                        await asyncio.sleep(self.resilience.jittered_backoff(None))
                        result = None
                        continue
                    # Preserve the upstream request_id as trace evidence (T-014).
                    request_id = rid
                    raise ToolError(f"[{ge.code}] {ge.message} (trace={trace_id})") from None
                break

            request_id = self._result_request_id(result)
            business_time = _result_business_time(result)
            _annotate_freshness(
                result,
                service_id=approved.service_id,
                trace_id=trace_id,
                request_id=request_id,
                requested_at=requested_at,
                business_time=business_time,
            )
            self._enforce_response_size(result, trace_id)
            br = await self.resilience.breaker(approved.service_id)
            await br.record_success()
            return result
        except ToolError:
            outcome = OUTCOME_ERROR
            # Classify the outbound code from the message we just raised so the
            # audit row records the same code the client saw.
            m = _CODE_IN_BRACKETS.search(str(self._current_error()))
            upstream_code = m.group(1) if m else None
            http_status = ERROR_HTTP_STATUS.get(upstream_code, 502)
            br = await self.resilience.breaker(approved.service_id)
            await br.record_failure()
            raise
        finally:
            elapsed = int((time.perf_counter() - start) * 1000)
            await self.auditor.tool_call(
                trace_id,
                service_id=approved.service_id,
                tool_id=approved.tool_id,
                outcome=outcome,
                http_status=http_status,
                upstream_code=upstream_code,
                upstream_request_id=request_id,
                elapsed_ms=elapsed,
                args=arguments,
                policy_revision_no=self.policy.revision_no,
                subject=sub,
                business_data_time=business_time,
            )

    # ---- helpers ----------------------------------------------------------
    def _can_retry(self, code: str, attempt: int) -> bool:
        return attempt < 2 and self.resilience.should_retry_once(code)

    @staticmethod
    def _current_error() -> BaseException | None:
        import sys

        return sys.exc_info()[1]

    def _classify_text(self, text: str) -> GatewayError | None:
        """Classify a JSON-ish business code embedded in an upstream error text."""
        body = _extract_json(text)
        if body is None:
            return None
        code = classify_http_status(200, body)
        if code is None:
            return None
        return GatewayError(code, upstream_request_id=extract_request_id(body))

    def _result_business_code(self, result: Any) -> str | None:
        if not getattr(result, "is_error", False):
            return None
        bodies: list[Any] = []
        sc = getattr(result, "structured_content", None)
        if isinstance(sc, dict):
            bodies.append(sc)
        for block in getattr(result, "content", []) or []:
            text = getattr(block, "text", None)
            if text:
                parsed = _extract_json(text)
                if parsed is not None:
                    bodies.append(parsed)
        for body in bodies:
            code = classify_http_status(200, body)
            if code is not None:
                return code
        return None

    def _result_request_id(self, result: Any) -> str | None:
        candidates: list[Any] = []
        sc = getattr(result, "structured_content", None)
        if isinstance(sc, dict):
            candidates.append(sc)
        for block in getattr(result, "content", []) or []:
            text = getattr(block, "text", None)
            if text:
                parsed = _extract_json(text)
                if parsed is not None:
                    candidates.append(parsed)
        for body in candidates:
            rid = extract_request_id(body)
            if rid:
                return rid
        return None

    def _map_exception(self, exc: Exception) -> GatewayError:
        status, body = _walk_error(exc)
        code = classify_http_status(status, body) if status else None
        if code is None:
            rpc_code = _mcp_protocol_code(exc)
            # METHOD_NOT_FOUND (-32601) / INVALID_PARAMS (-32602) mean the
            # upstream contract diverged from the frozen schema; all other MCP
            # transport errors (e.g. -32603 after an HTTP 5xx) are connection
            # failures of the upstream endpoint. Internal messages never leak.
            code = ERR_DATA_CONTRACT if rpc_code in (-32601, -32602) else ERR_CONNECTION_ERROR
        request_id = extract_request_id(body) if isinstance(body, dict) else None
        return GatewayError(code, upstream_request_id=request_id)

    def _enforce_response_size(self, result: Any, trace_id: str) -> None:
        try:
            raw = b""
            for block in getattr(result, "content", []) or []:
                text = getattr(block, "text", None)
                if text:
                    raw += text.encode("utf-8", errors="ignore")
            sc = getattr(result, "structured_content", None)
            if sc is not None:
                raw += json.dumps(sc, ensure_ascii=False, default=str).encode()
            if not response_size_ok(raw):
                from ..constants import ERR_RESPONSE_TOO_LARGE

                raise ToolError(f"[{ERR_RESPONSE_TOO_LARGE}] 返回数据超过 2MiB 上限。")
        except ToolError:
            raise
        except Exception:
            # Never fail a valid call purely because size accounting errored.
            return


def _payload_objects(result: Any) -> list[dict]:
    """JSON-object views of a result: structured content + whole-text JSON."""
    out: list[dict] = []
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        out.append(sc)
    for block in getattr(result, "content", []) or []:
        text = getattr(block, "text", None)
        if not isinstance(text, str):
            continue
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def _result_business_time(result: Any) -> str | None:
    """Upstream business timestamp copied verbatim; never synthesised (F08)."""
    for body in _payload_objects(result):
        val = body.get("data_time")
        if isinstance(val, str) and val.strip():
            return val
    return None


def _annotate_freshness(
    result: Any,
    *,
    service_id: str,
    trace_id: str,
    request_id: str | None,
    requested_at: str,
    business_time: str | None,
) -> None:
    """Attach outer gateway metadata; business fields are never overwritten."""
    meta = freshness_metadata(trace_id, service_id)
    meta["requested_at"] = requested_at
    meta["responded_at"] = utcnow_iso()
    meta["upstream_request_id"] = request_id
    meta["business_data_time"] = business_time
    meta["time_note"] = (
        "responded_at 为网关收到结果的查询时间，非行情时间；business_data_time 原样取自"
        "上游业务时点，缺失时为 null（未知），网关不虚构任何时间。"
    )
    try:
        sc = getattr(result, "structured_content", None)
        if isinstance(sc, dict) and "_gateway_metadata" not in sc:
            sc["_gateway_metadata"] = meta
        blocks = list(getattr(result, "content", []) or [])
        changed = False
        for i, block in enumerate(blocks):
            text = getattr(block, "text", None)
            if not isinstance(text, str):
                continue
            try:
                parsed = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                continue
            if isinstance(parsed, dict) and "_gateway_metadata" not in parsed:
                parsed["_gateway_metadata"] = meta
                blocks[i] = block.model_copy(
                    update={"text": json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))},
                    deep=True,
                )
                changed = True
        if changed:
            result.content = blocks
    except Exception:
        # Evidence annotation must never turn a successful call into a failure.
        return


def _new_trace() -> str:
    from ..observability.audit import new_trace_id

    return new_trace_id()


def _h(sub: str) -> str:
    from ..observability.audit import stable_hash

    return stable_hash(sub)
