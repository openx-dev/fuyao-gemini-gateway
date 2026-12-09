# 代码导览

本文按“启动 → 配置 → 存储 → OAuth → 工具调用 → 管理后台 → 测试”的顺序讲解源码。适合第一次接触项目或准备二次开发的读者。

## 1. 技术栈与运行形态

- Python 3.12+
- FastMCP 4.1.0：MCP Streamable HTTP、OAuth 元数据、DCR、PKCE、同意页
- Starlette / Uvicorn：ASGI 路由与单 worker HTTP 服务
- aiosqlite：SQLite 单 writer + WAL
- cryptography：Fernet 加密
- Argon2id：管理员口令哈希
- jsonschema：冻结 input schema 校验
- Jinja2：中文管理后台

应用是一个 ASGI 实例，同时挂载：

- `/mcp` 与 OAuth 根路径；
- `/admin`；
- `/health/live`；
- `/health/ready`。

## 2. 启动链路

```mermaid
sequenceDiagram
    participant S as scripts/serve.py
    participant M as app/main.py
    participant R as app/registry.py
    participant D as SQLite
    participant F as FastMCP

    S->>M: uvicorn app.main:app
    M->>R: init_services(settings)
    R-->>M: Services 容器
    M->>M: build_mcp_server(svc)
    M->>F: http_app(path=/mcp)
    M->>M: combined_lifespan
    M->>D: connect / pre-migration backup / migrate
    M->>D: ensure_servers / policy.reload
    M->>M: publish_ready 或 SAFE_MODE
    M->>F: 启动 StreamableHTTP session manager
```

### 2.1 `scripts/serve.py`

职责：

- 解析 `--host` / `--port`；
- 加载 `Settings`；
- 根据证书配置决定是否启用 TLS；
- 强制 `workers=1`；
- 启动 `uvicorn.Server`。

为什么强制单 worker：策略快照、熔断器、信号量和 OAuth 同意状态都包含进程内状态；SQLite 写入也按单 writer 设计。

### 2.2 `app/main.py`

关键函数：

- `create_app()`：创建服务容器、FastMCP 应用、挂载后台和健康路由；
- `build_mcp_server()`：注入四个 ProxyProvider、Google Provider 和策略中间件；
- `_boot()`：实际 ASGI lifespan 启动逻辑；
- `_shutdown()`：停止探活、关闭上游与数据库。

`_boot()` 的重要顺序：

1. 加载 0600 Key 文件（环境变量未提供 Key 时）；
2. 连接数据库；
3. 检查待应用迁移，存量库先创建加密快照；
4. 执行迁移；
5. 初始化四个上游记录；
6. 清理过期加密 KV；
7. 检查磁盘低水位；
8. 校验 Fernet/JWT 材料；
9. 检查管理员是否存在；
10. 配置完整则 `publish_ready()`，否则保持 SAFE_MODE/DEGRADED。

`app/startup.py` 也提供 `validate_keys()` 和一个 `boot()` 辅助函数；当前主启动链使用 `app/main.py::_boot`，`validate_keys()` 被复用。

### 2.3 `app/registry.py`

`Services` 是进程内服务容器，包含：

- `settings` / `db` / `auditor`；
- `secrets` / `kv` / `allowlist`；
- `resilience` / `upstreams` / `discovery` / `policy`；
- `admin_auth` / `fernet_backup`；
- `state` / `published` / `disk_low`；
- `auth_provider` / `manual_clients`。

`publish_ready()` 会重新加载上游记录和策略快照，然后把 `published=True`、`state=READY`。

## 3. 配置与 SSRF

### 3.1 `app/config.py`

`Settings` 使用 pydantic-settings，读取：

1. 进程环境变量；
2. 一个环境文件：`FUYAO_GATEWAY_ENV` 指定文件；未设置时回退项目根目录 `.env`。

两者不是三层叠加，环境变量优先于所选环境文件。

重要方法：

- `upstream_url(service_id)`：返回固定官方 URL 或开发 mock URL；
- `assert_url_allowed(url)`：只允许四个官方 HTTPS 路径，或开发模式 loopback mock；
- `trusted_subs()`：解析逗号分隔白名单；
- `missing_critical_config()`：判断是否进入 SAFE/setup 模式；
- `tls_available()`：检查证书与私钥是否存在。

`TRUSTED_GOOGLE_SUB` 可为空。未授权账号在首次 MCP `tools/list` / `tools/call` 被拒后才会记录为候选，管理员批准后实时生效。

### 3.2 `app/constants.py`

集中管理：

- 四个官方上游 URL；
- `READ_ONLY` / `REVIEW` / `DENIED` 风险等级；
- 生命周期状态；
- 健康状态；
- 错误码、HTTP 映射与中文文案；
- 审计事件类型；
- 响应大小、标的数量、日期范围等安全上限；
- 敏感字段关键词。

新增上游、错误码或审计事件时，优先修改这里，避免散落魔法值。

## 4. 数据存储

### 4.1 `app/storage/db.py`

`Database` 负责：

- 打开 aiosqlite 连接；
- 设置 WAL、busy_timeout、外键；
- 用 `asyncio.Lock` 串行化写事务；
- 使用 `BEGIN IMMEDIATE`；
- 按 `schema_migrations` 执行迁移；
- 提供 `fetch_one` / `fetch_all` / `execute` 等便捷方法。

### 4.2 数据模型

| 表 | 作用 |
| --- | --- |
| `schema_migrations` | 已应用迁移版本 |
| `admin_accounts` | 管理员、Argon2id 口令哈希、失败计数与锁定 |
| `admin_sessions` | 后台会话 ID/CSRF 的哈希，不存明文 |
| `app_settings` | 非密文设置与发布标志；设置 API 当前只落库，启动链不会读回 |
| `upstream_servers` | 四个上游、启停与健康状态 |
| `discovered_tools` | 工具目录、风险、schema、hash、生命周期 |
| `tool_policy` | 工具审批、启用状态、审批人/理由 |
| `policy_revisions` | 策略版本快照与回滚 |
| `oauth_authorized_subjects` | Google sub 白名单与候选审批 |
| `auth_kv` | Fernet 加密的 OAuth client/token 等 KV |
| `audit_events` | 全链路审计 |
| `sync_runs` | 目录同步运行记录 |
| `backups` | 加密备份元数据 |
| `alert_events` | 健康/磁盘等告警 |
| `login_ip_failures` | 持久化登录 IP 失败计数 |

迁移文件：

- `001_initial.sql`：初始 schema；
- `002_audit_business_time.sql`：业务数据时间；
- `003_login_ip_failures.sql`：登录 IP 限流；
- `004_oauth_candidate.sql`：OAuth 候选字段；
- `005_manual_oauth_clients.sql`：手工 OAuth 客户端。

### 4.3 `app/security/secrets.py`

扶摇 Key 的来源：

1. 环境变量 `FUYAO_API_KEY`；
2. 数据库同目录的 `fuyao_api_key` 文件（0600）。

`SecretStore` 提供：

- 密钥指纹；
- 掩码；
- 原子写入；
- 校验后轮换；
- 失败回滚；
- `.key.bak` 备份。

### 4.4 `app/security/sqlite_kv.py`

OAuth client/token 等敏感 KV 以 Fernet 密文保存在 `auth_kv`。数据库即使被单独复制，没有 `OAUTH_STORAGE_FERNET_KEY` 也无法解密。

### 4.5 `app/storage/backup.py`

备份流程：

1. 使用 SQLite online backup API 得到一致性快照；
2. 用 `BACKUP_FERNET_KEY` 加密；
3. 计算 SHA256；
4. 写入 0600 `.enc` 文件；
5. 记录 `backups` 表；
6. 恢复时校验完整性并解密，且必须停机执行。

## 5. OAuth 与 Google 身份桥

### 5.1 `app/security/oauth.py`

主要组件：

- `build_google_provider()`：构建 FastMCP Google Provider；
- `SubjectAllowlist`：sub 白名单与候选审批；
- `ManualClientManager`：手工公共客户端注册/吊销。

网关在两层 OAuth 中分别扮演角色：

1. 对 Gemini：作为授权服务器，提供 DCR、PKCE、token、consent；
2. 对 Google：作为 relying party，使用 Web OAuth Client 验证用户身份。

### 5.2 授权链路

```mermaid
sequenceDiagram
    participant G as Gemini
    participant F as FastMCP Auth
    participant C as Google Consent
    participant A as Admin Allowlist

    G->>F: GET /.well-known/oauth-protected-resource/mcp
    F-->>G: resource_metadata
    G->>F: POST /register
    F-->>G: client_id
    G->>F: GET /authorize + PKCE S256
    F-->>G: /consent
    G->>C: Google 登录授权
    C-->>F: /auth/callback?code=...
    F-->>G: 授权码 / token
    G->>F: tools/list 或 tools/call + Bearer
    F->>A: sub 是否允许？
    alt 已允许
        F-->>G: 工具目录 / 调用结果
    else 未允许
        F->>A: 记录候选（enabled=0, candidate=1）
        F-->>G: AUTH_SUBJECT_DENIED
    end
```

FastMCP 提供标准端点：

- `/.well-known/oauth-authorization-server`
- `/.well-known/oauth-protected-resource/mcp`
- `/register`
- `/authorize`
- `/token`
- `/consent`
- `/auth/callback`

手工客户端路径用于 Gemini 明确不支持 DCR 时：管理员粘贴 Gemini 提供的 HTTPS redirect URI，网关生成 `manual_...` Client ID；Client Secret 留空，PKCE S256 仍强制。

## 6. 工具目录与策略

### 6.1 `app/catalog/discovery.py`

`CatalogDiscovery` 负责：

- 调用四个上游 `tools/list`；
- 生成稳定 `tool_id` 与 `public_name`；
- 计算 input schema SHA256；
- 按名称/规则进行风险分类；
- 识别新增、schema 变更、移除和仅描述变更；
- 更新生命周期状态。

仅描述变化不会冻结已批工具；schema 变化会进入待复审状态。

### 6.2 `app/policy/service.py`

`PolicyService` 负责：

- 加载工具策略快照；
- 提供 `public_names()` / `get()`；
- 启用/停用工具；
- 生成策略版本；
- 回滚到历史版本。

只有 `READ_ONLY` 工具可以启用。

### 6.3 `app/policy/guards.py`

`GatewayPolicyMiddleware` 是核心治理中间件。

`on_list_tools`：

1. 认证并获取 Google sub；
2. 检查白名单；
3. 获取已审批工具；
4. 过滤当前 schema hash 不一致的工具；
5. 输出标准 MCP ToolAnnotations。

`on_call_tool` 的顺序：

1. 认证；
2. sub 白名单；
3. 发布门禁；
4. 工具策略与冻结 schema；
5. 账号级限流；
6. 熔断检查；
7. 全局/单工具并发与超时；
8. 代理调用；
9. 响应大小与元数据注入；
10. 审计与熔断状态更新。

## 7. 上游代理与韧性

### 7.1 `app/mcp/upstreams.py`

`UpstreamManager` 为每个服务创建 FastMCP `ProxyProvider`，并在请求头中注入服务端 `X-api-key`。`forward_incoming_headers=False` 确保客户端凭证不会透传。

### 7.2 `app/mcp/resilience.py`

`ResilienceHub` 提供：

- 全局信号量；
- 单工具信号量；
- 调用超时；
- 账号级令牌桶；
- 熔断器；
- 抖动退避。

`connect_timeout` 目前只是 `ResilienceHub` 的保留属性，尚未用于创建上游连接；不要依赖 `UPSTREAM_CONNECT_TIMEOUT_SECONDS` 调整实际连接超时。

### 7.3 `app/mcp/validation.py`

使用审批时冻结的 JSON Schema 校验入参，并在发出上游请求前拒绝非法参数。还限制响应最大 2 MiB、标的数量、日期范围和数组长度。

### 7.4 `app/observability/errors.py`

统一把上游 HTTP、MCP JSON-RPC 和业务错误映射为安全错误码。特别是上游 5xx 被 MCP 包装为 `-32603` 时，仍归类为 `CONNECTION_ERROR`，而不是丢失原始语义。

## 8. 审计、时间与健康

### 8.1 `app/observability/audit.py`

`Auditor` 写入脱敏审计：

- `trace_id`；
- 管理员/账号哈希；
- 服务、工具、结果；
- HTTP 状态与上游码；
- 上游 request_id；
- 耗时；
- 安全参数摘要；
- 策略版本。

`redact()` 与 `safe_args_digest()` 保证日志、页面和导出使用一致脱敏规则。

### 8.2 `app/observability/timeutil.py`

区分：

- 网关请求/响应时间；
- 上游业务数据时间。

业务数据时间缺失时保持 `null`，不能用网关时间伪造行情时间。

### 8.3 `app/health/probes.py`

`HealthMonitor` 定期对四个上游执行原始 HTTP 探活，聚合为 `UP / DEGRADED / DOWN`，并生成/解除告警。磁盘低水位会设置 `Services.disk_low`，管理写 API 随后返回 `DB_READONLY`。

健康路由：

- `/health/live`：进程存活；
- `/health/ready`：数据库可写、关键配置完整且 `published=True`。它不检查四个上游的实时探活结果；上游状态请看后台仪表盘或手动探活 API。

## 9. 管理后台

### 9.1 `app/admin/app.py`

构建 Jinja2 后台子应用，挂载静态文件，并注入会话、CSRF、磁盘写保护等公共中间件。

### 9.2 `app/admin/routes.py`

主要路由组：

- 安装与发布：`/admin/setup`、`/admin/api/setup`、`/admin/api/setup-probe/{service}`；
- 会话：`/admin/login`、`/admin/logout`；
- 仪表盘与上游；
- 目录同步与工具审批；
- Google 白名单与手工 OAuth 客户端；
- 密钥轮换；
- 加密备份；
- 审计检索/导出；
- 五阶段诊断；
- Gemini 连接指南。

### 9.3 `app/security/admin_auth.py`

管理员安全机制：

- Argon2id 口令哈希；
- 会话 ID 与 CSRF secret 仅存哈希；
- 双提交 CSRF；
- 每账号失败锁定；
- 每 IP 持久化失败计数；
- 危险操作口令复核。

### 9.4 模板与静态资源

- `app/admin/templates/`：登录、初始化、仪表盘、上游、工具、审计、设置、接入、诊断；
- `app/admin/static/app.css`：界面样式；
- `app/admin/static/app.js`：前端交互。

新增页面时同步更新导航、API 文档和 wheel package-data。

## 10. 一次工具调用时序

```mermaid
sequenceDiagram
    participant C as Gemini
    participant M as GatewayPolicyMiddleware
    participant P as PolicyService
    participant R as ResilienceHub
    participant U as Fuyao Upstream
    participant A as Auditor

    C->>M: tools/call
    M->>M: Bearer -> sub
    M->>P: 工具启用？schema hash 一致？
    M->>R: 限流 / 熔断 / 并发 / 超时
    M->>U: ProxyProvider + X-api-key
    U-->>M: MCP 结果
    M->>M: 2 MiB 校验 + _gateway_metadata
    M->>A: 脱敏审计
    M-->>C: 结果或安全错误
```

## 11. 测试如何支撑代码

- `tests/support.py` 提供 `GatewayHarness`、临时 Settings、mock 上游与 ASGI 启动辅助。
- `tests/unit` 验证配置、错误、密钥、韧性、审计、时间与健康统计。
- `tests/contract` 验证工具命名、目录同步、schema 冻结与服务停用契约。
- `tests/integration` 验证安装、OAuth、MCP、备份、审计、限流、磁盘保护等完整链路。
- `tests/security` 验证 CSRF、会话、白名单、登录限流、密钥泄漏与 KV 加密。
- `scripts/smoke_e2e.py` 提供 17 项端到端冒烟。

修改任何核心链路时，优先在对应测试层补回归用例，再运行：

```bash
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
```
