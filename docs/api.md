# 接口说明

三部分接口：**MCP 工具面**（给 Gemini）、**OAuth 授权面**（FastMCP 挂载）、
**管理后台 HTTP API**（给浏览器/运维）。所有管理 API 均为同源 Cookie 会话 +
双提交 CSRF（写操作须带 `X-CSRF-Token`，值取登录后下发的 `fuyao_csrf` Cookie）。

## 1. 统一响应约定

JSON API 响应包络：

```json
{
  "ok": true,
  "data": { },
  "error": null,
  "trace_id": "trace_…",
  "timestamp": "2026-10-10T12:00:00.000+00:00"
}
```

失败时 `ok=false`、HTTP 4xx/5xx、`error={"code","message"}`。未登录访问 API →
401 `AUTH_REQUIRED`；CSRF 失败 → 403 `CSRF_INVALID`。

## 2. MCP 工具面（/mcp）

Streamable HTTP：`POST /mcp`（initialize / tools/list / tools/call）、
`GET /mcp`（SSE 流）、`DELETE /mcp`（结束会话）。

- 未携带有效 Bearer：`401`，响应头
  `www-authenticate: Bearer scope="openid userinfo.email", resource_metadata=...`
- tools/list 只返回**已审批 + schema hash 当前一致**的工具
- 工具名规范：`<service>_<original_name>`，如
  `a_share_get_a_share_prices_snapshot`、`meta_get_meta_tickers_search`
- tools/call 错误为 JSON-RPC error，消息以 `[CODE] 中文说明 (trace=…)` 给出：

| CODE | 含义 | HTTP 语义 |
| --- | --- | --- |
| AUTH_REQUIRED / AUTH_SUBJECT_DENIED | 未授权 / sub 不在白名单 | 401 / 403 |
| POLICY_DENIED | 工具未审批或已下架 | 403 |
| INPUT_INVALID | 入参不符合冻结 schema / 网关未发布 | 400 |
| UPSTREAM_CIRCUIT_OPEN | 熔断开启（带 retry_after） | 503 |
| GATEWAY_RATE_LIMIT | 网关侧限流 | 429 |
| UPSTREAM_LIMITED | 上游 429 / 业务码 4001 | 503 |
| UPSTREAM_TIMEOUT | 上游超时（最多重试 1 次） | 504 |
| CONNECTION_ERROR | 上游 5xx/连接失败（含 MCP -32603） | 502 |
| DATA_CONTRACT_ERROR | 上游契约漂移（含 MCP -32601/-32602） | 502 |
| RESPONSE_TOO_LARGE | 结果超 2MiB | 502 |

成功结果在业务 JSON 外层附加：

```json
"_gateway_metadata": {
  "provider": "同花顺扶摇金融数据 API",
  "upstream_service": "meta",
  "trace_id": "trace_…",
  "upstream_request_id": "mock-meta-req-0001",
  "requested_at": "…(网关发起)",
  "responded_at": "…(网关收到结果，查询时间，非行情时间)",
  "business_data_time": "2026-10-09T15:00:00+08:00 或 null",
  "time_note": "…缺失时为 null（未知），网关不虚构任何时间。"
}
```

## 3. OAuth 授权面

由 FastMCP Auth 中间件提供（生产 HTTPS 且配置 Google 凭据后启用）：

| 路径 | 说明 |
| --- | --- |
| `GET /.well-known/oauth-authorization-server` | AS 元数据 |
| `GET /.well-known/oauth-protected-resource/mcp` | 受保护资源元数据 |
| `POST /register` | DCR 动态注册：native、`token_endpoint_auth_method=none`、无 client_secret |
| `GET /authorize` | PKCE S256；合法 → 302 `/consent?txn_id=…`；缺 challenge / plain → 302 回跳带 error |
| `POST /token` | 令牌端点 |
| `GET /consent` | 网关中文同意页（Google 登录 + sub 白名单提示） |

## 4. 管理后台 API

安装前：

| 方法/路径 | 说明 |
| --- | --- |
| `POST /admin/api/setup-probe/{service}` | 安装向导探活（仅首个管理员创建前可用）：UP→200；DOWN→502 且追加一次原始 HTTP 探测，返回 `http_status/category/hint`——`endpoint_not_found`(404/410 端点地址错误)、`auth`(401/403 Key/权限)、`quota`(429)、`tls`(证书)、`network`(DNS/拒连/超时)，对应 PRD 6.2 差异化中文反馈（F01） |
| `POST /admin/api/setup` | 创建首个管理员（口令 ≥10 位）。带**发布门禁**：关键配置缺失 → 400 `CONFIG_INCOMPLETE`；四上游任一探活非 UP → 400 `UPSTREAM_UNREACHABLE`（`kept_unpublished=true` + `upstream_failures`，不创建管理员、不发布）；全部通过才创建并发布，返回 `published/trace_id`（dev loopback 模式豁免 Google 凭据项） |

会话：

| 方法/路径 | 说明 |
| --- | --- |
| `POST /admin/login` | 表单 `login_name/password`；302 + 下发会话/CSRF Cookie。同一 IP 15 分钟内 10 次失败 → 429（计数落 `login_ip_failures`，重启保留，窗口过期自动重置）；另有每账号 5 次失败锁定 15 分钟 |
| `GET/POST /admin/logout` | 注销并清除 Cookie |

状态与上游：

| 方法/路径 | 说明 |
| --- | --- |
| `GET /admin/api/status` | 网关 state、published、健康聚合（每服务 24h `calls/errors/avg_ms/p95_ms/failure_rate`、顶层 `denied_24h` OAuth 拒绝数、`disk_low`）、OPEN 告警、策略版本、已审批数 |
| `GET /admin/api/upstreams` | 四个上游配置行 |
| `POST /admin/api/upstreams/{service}/probe` | 手动探活；UP→200 / DOWN→502 |
| `POST /admin/api/upstreams/{service}/enabled` | body `{enabled}`，整服务停用/启用并重载策略 |

目录与策略：

| 方法/路径 | 说明 |
| --- | --- |
| `POST /admin/api/catalog/sync` | body `{services?}`，同步上游工具目录；返回 `added/changed/removed/desc_changed`——`changed` 为 schema 漂移（冻结待复审），`desc_changed` 为仅说明文案变化（刷新目录文案，不冻结已批工具） |
| `GET /admin/api/catalog` | 分页/过滤：`service,q,risk,state(pending/approved),page,page_size` |
| `PUT /admin/api/policies/tools/{tool_id}` | body `{enabled, reason}`；启用必须填理由，仅 READ_ONLY 可启用 |
| `GET /admin/api/policies/versions` | 策略版本分页 |
| `POST /admin/api/policies/rollback` | body `{revision_no}` 回滚并生成新版本 |

白名单与设置：

| 方法/路径 | 说明 |
| --- | --- |
| `GET /admin/api/subjects` | Google sub 白名单 |
| `POST /admin/api/subjects` | body `{google_sub, enabled?}` 增/启停白名单项 |
| `GET /admin/api/oauth-clients` | 手工预置（非 DCR）公共 Web OAuth 客户端列表，含 `active/revoked_at` |
| `POST /admin/api/oauth-clients` | body `{client_name?, redirect_uri}`；为 Gemini “Advanced features” 手工路径注册公共客户端（无 secret、PKCE S256、redirect 必须 https 非 loopback），HTTP 返回 200，响应 `data.item.client_id` 为 `manual_...` Client ID |
| `POST /admin/api/oauth-clients/revoke` | body `{client_id}`；吊销手工客户端，authorize 立即拒绝 |
| `GET/PUT /admin/api/settings` | 可调项：探活间隔、并发度、审计保留天数（密钥不在此列）。当前版本仅把写入保存到 `app_settings`，启动链不会读取这些键；要实际修改运行参数，请编辑私有环境文件并重启服务。`AUDIT_RETENTION_DAYS` 也没有内置自动清理任务 |

密钥与备份：

| 方法/路径 | 说明 |
| --- | --- |
| `POST /admin/api/credentials/rotate` | body `{new_api_key, password}`；先对四上游 live 验证，失败返回 400 `KEY_INVALID` 且 `kept_old_key=true` |
| `GET /admin/api/backups` | 备份列表（sha256/verified/大小/时间） |
| `POST /admin/api/backups/create` | 在线加密备份（Fernet + SHA256 + integrity_check）。启动期若有待应用迁移且库中已有数据，系统会先自动落一份 `created_by=system:pre-migration` 的加密快照；未配置 BACKUP_FERNET_KEY 时拒绝迁移并进入 SAFE_MODE（F18） |
| `GET /admin/api/backups/{id}/download` | 下载 **Fernet 密文** `.enc`（`application/octet-stream`、`Cache-Control: no-store`），浏览器永远拿不到明文 SQLite；写备份审计（F14） |
| `DELETE /admin/api/backups/{id}` | 删除快照文件与备份记录（不触碰活库），返回 `{deleted}`（F14） |

审计与诊断：

| 方法/路径 | 说明 |
| --- | --- |
| `GET /admin/api/audit` | 过滤 `service,outcome,event_type,trace_id,start,end,tool,subject,page,page_size`；`tool` 为公开名（解析为 canonical tool_id），`subject` 为账号哈希前缀（F11） |
| `GET /admin/api/audit/export` | **脱敏 JSON 下载**（F11）：复用审计页过滤条件，最多 10000 行；`Content-Disposition: attachment; filename="fuyao-audit-{stamp}.json"`、`Cache-Control: no-store`；经 `redact()` 脱敏（无 Key/Token/Bearer，参数仅保留白名单摘要）；响应含 `exported_at/filters/matched/exported_rows/truncated/items`；导出动作本身写 `AUDIT_EXPORT` 审计（OK，带管理员 actor_hash），可按 trace_id 追溯 |
| `GET /admin/api/diagnostics` | **五阶段链路 8 项检查**（F05）：`db_writable, config_complete, tls_certificate, oauth_metadata, protected_resource, dcr_registration, authorize_pkce_callback, mcp_401_gate`；每项 `PASS/FAIL/SKIP` + detail——未配置 Google 凭据或非 HTTPS（dev）时 TLS/OAuth 相关项返回 `SKIP` 而非误报 FAIL，两次调用 trace_id 不同 |

页面（GET）：`/admin/`（仪表盘，含 P95/失败率/OAuth 拒绝数/磁盘告警）、
`/admin/upstreams`（同步结果区分 schema 变更与说明变更）、`/admin/tools`、
`/admin/audit`（工具/账号哈希过滤）、`/admin/settings`（备份密文下载/清理）、
`/admin/connect`（MCP 接入指引，含 Mac 原生未获官方确认提示）、
`/admin/diagnostics`、`/admin/login`、`/admin/setup`。

**全局磁盘写保护（F10）**：DB 卷剩余空间低于 `DISK_FREE_MIN_MB`（默认 200 MiB，
0 关闭）时，所有后台写 API（POST/PUT/DELETE/PATCH）统一返回
503 `DB_READONLY`（读 API 与审计写入不受影响），并产生 OPEN 告警；空间恢复后
下一次探测自动解除。

## 5. 健康检查

- `GET /health/live` → 200 `{"status":"alive",…}`（进程存活）
- `GET /health/ready` → 数据库可写、关键配置完整且已发布时返回 200 `READY`，否则 503 `NOT_READY`；不检查上游实时探活结果

完整路由可随时用 `python scripts/inspect_routes.py` 导出（安全审计用）。
