"""Static allow-lists, error codes and fixed domain constants.

The gateway is deliberately not a generic open proxy: upstreams are a compile
time allow-list of four official Fuyao HTTPS endpoints. Arbitrary / dynamic
URLs are rejected (SSRF guard, PRD-F07 / design 8.2).
"""

from __future__ import annotations

# --- Fixed upstream services (PRD section 7 / design 5.1) -------------------
# id -> official URL. These are the *only* permitted production targets.
OFFICIAL_UPSTREAMS: dict[str, str] = {
    "a_share": "https://fuyao.aicubes.cn/mcp/a-share",
    "index": "https://fuyao.aicubes.cn/mcp/a-share-index",
    "fund": "https://fuyao.aicubes.cn/mcp/fund",
    "meta": "https://fuyao.aicubes.cn/mcp/meta",
}

OFFICIAL_HOST = "fuyao.aicubes.cn"
SERVICE_IDS = tuple(OFFICIAL_UPSTREAMS.keys())

# Reference tool counts from the 2026-10-09 official overview (discovery wins).
REFERENCE_TOOL_COUNTS: dict[str, int] = {
    "a_share": 21,
    "index": 4,
    "fund": 34,
    "meta": 2,
}

# Read-only risk classification by name prefix/group. Only READ_ONLY tools can
# ever be approved for Gemini.
RISK_READ_ONLY = "READ_ONLY"
RISK_REVIEW = "REVIEW"
RISK_DENIED = "DENIED"

LIFECYCLE_DISCOVERED = "DISCOVERED"
LIFECYCLE_ACTIVE = "ACTIVE"
LIFECYCLE_REMOVED = "REMOVED"

HEALTH_UP = "UP"
HEALTH_DEGRADED = "DEGRADED"
HEALTH_DOWN = "DOWN"
HEALTH_UNKNOWN = "UNKNOWN"

# --- Internal error codes (design section 9) --------------------------------
ERR_INPUT_INVALID = "INPUT_INVALID"
ERR_AUTH_REQUIRED = "AUTH_REQUIRED"
ERR_AUTH_SUBJECT_DENIED = "AUTH_SUBJECT_DENIED"
ERR_POLICY_DENIED = "POLICY_DENIED"
ERR_UPSTREAM_UNAUTHORIZED = "UPSTREAM_UNAUTHORIZED"
ERR_UPSTREAM_FORBIDDEN = "UPSTREAM_FORBIDDEN"
ERR_UPSTREAM_LIMITED = "UPSTREAM_LIMITED"
ERR_UPSTREAM_TIMEOUT = "UPSTREAM_TIMEOUT"
ERR_CONNECTION_ERROR = "CONNECTION_ERROR"
ERR_TLS_ERROR = "TLS_ERROR"
ERR_UPSTREAM_SCHEMA_DRIFT = "UPSTREAM_SCHEMA_DRIFT"
ERR_DATA_CONTRACT = "DATA_CONTRACT_ERROR"
ERR_DB_READONLY = "DB_READONLY"
ERR_GATEWAY_RATE_LIMIT = "GATEWAY_RATE_LIMIT"
ERR_CIRCUIT_OPEN = "UPSTREAM_CIRCUIT_OPEN"
ERR_CONFIG = "CONFIG_ERROR"
ERR_UPSTREAM_DISABLED = "UPSTREAM_DISABLED"
ERR_RESPONSE_TOO_LARGE = "RESPONSE_TOO_LARGE"

# HTTP status mapping for the MCP-facing surface.
ERROR_HTTP_STATUS = {
    ERR_INPUT_INVALID: 400,
    ERR_AUTH_REQUIRED: 401,
    ERR_AUTH_SUBJECT_DENIED: 403,
    ERR_POLICY_DENIED: 403,
    ERR_UPSTREAM_SCHEMA_DRIFT: 503,
    ERR_GATEWAY_RATE_LIMIT: 429,
    ERR_CIRCUIT_OPEN: 503,
    ERR_UPSTREAM_LIMITED: 503,
    ERR_UPSTREAM_TIMEOUT: 504,
    ERR_CONNECTION_ERROR: 502,
    ERR_TLS_ERROR: 502,
    ERR_UPSTREAM_UNAUTHORIZED: 502,
    ERR_UPSTREAM_FORBIDDEN: 502,
    ERR_DATA_CONTRACT: 502,
    ERR_DB_READONLY: 503,
    ERR_UPSTREAM_DISABLED: 503,
    ERR_RESPONSE_TOO_LARGE: 502,
    ERR_CONFIG: 503,
}

# Human (Chinese) guidance; never contains secrets / stack / internal paths.
ERROR_USER_GUIDANCE = {
    ERR_UPSTREAM_UNAUTHORIZED: "金融数据源认证失败，请联系管理员检查扶摇 API Key。",
    ERR_UPSTREAM_FORBIDDEN: "金融数据源权限不足，当前 Key 可能未开通该接口。",
    ERR_UPSTREAM_LIMITED: "金融接口繁忙，请稍后重试。",
    ERR_UPSTREAM_TIMEOUT: "金融数据源响应超时，请稍后再试。",
    ERR_CONNECTION_ERROR: "金融数据源暂时不可达，请稍后再试。",
    ERR_TLS_ERROR: "与金融数据源的安全连接建立失败。",
    ERR_AUTH_SUBJECT_DENIED: "此 Google 账号未获授权使用该服务。",
    ERR_POLICY_DENIED: "此工具暂未开放，请联系管理员。",
    ERR_UPSTREAM_SCHEMA_DRIFT: "工具协议已变更，正在等待管理员复核。",
    ERR_DATA_CONTRACT: "金融数据返回结构异常，未将其作为有效行情使用。",
    ERR_GATEWAY_RATE_LIMIT: "请求过于频繁，请稍后再试。",
    ERR_CIRCUIT_OPEN: "该数据源暂时熔断保护中，请稍后再试。",
    ERR_INPUT_INVALID: "请求参数无效。",
    ERR_DB_READONLY: "网关维护中，配置写入暂时不可用。",
    ERR_UPSTREAM_DISABLED: "该数据服务已被管理员停用。",
    ERR_RESPONSE_TOO_LARGE: "返回数据过大，已被网关拒绝以保护会话。",
    ERR_CONFIG: "网关配置不完整，尚未对外提供服务。",
    ERR_AUTH_REQUIRED: "请先完成授权。",
}

# Audit event types
AUDIT_TOOL_CALL = "TOOL_CALL"
AUDIT_AUTH_DENIED = "AUTH_SUBJECT_DENIED"
AUDIT_LOGIN = "ADMIN_LOGIN"
AUDIT_LOGIN_FAIL = "ADMIN_LOGIN_FAILED"
AUDIT_LOGOUT = "ADMIN_LOGOUT"
AUDIT_CONFIG_CHANGE = "CONFIG_CHANGE"
AUDIT_PROBE = "UPSTREAM_PROBE"
AUDIT_SYNC = "CATALOG_SYNC"
AUDIT_KEY_ROTATE = "KEY_ROTATE"
AUDIT_BACKUP = "BACKUP"
AUDIT_POLICY = "POLICY_CHANGE"
AUDIT_SETUP = "SETUP"
AUDIT_EXPORT = "AUDIT_EXPORT"

OUTCOME_OK = "OK"
OUTCOME_DENIED = "DENIED"
OUTCOME_ERROR = "ERROR"

# Maximum proxied response (2 MiB) and safety limits.
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
MAX_TICKER_COUNT = 50
MAX_DATE_RANGE_DAYS = 366 * 5
MAX_ARRAY_ITEMS = 200

# Sensitive redaction keys (lowercase substring match).
SENSITIVE_KEY_SUBSTRINGS = (
    "api_key",
    "apikey",
    "x-api-key",
    "authorization",
    "bearer",
    "cookie",
    "secret",
    "password",
    "token",
    "client_secret",
)
