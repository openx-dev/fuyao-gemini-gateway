# 架构说明

> 逐模块代码讲解见 [代码导览](code-walkthrough.md)，部署与配置见 [部署指南](deployment.md) 和 [配置参考](configuration.md)。

## 1. 总览

单体 ASGI 应用（[app/main.py](../app/main.py)），一个 uvicorn worker 内组合三部分：

```
Gemini Custom App (HTTPS)
        │  MCP Streamable HTTP + OAuth 2.0 (DCR/PKCE)
        ▼
┌───────────────────────────────────────────────────────────┐
│ FastMCP http_app(path=/mcp)  —— OAuth 中间件挂载在同一应用 │
│   /.well-known/*  /authorize /token /register /consent     │
│   POST/GET/DELETE /mcp                                     │
│        │                                                   │
│   GatewayPolicyMiddleware（认证→白名单→schema→限流→代理）  │
│        │ 服务端注入 X-api-key；剥离客户端所有凭证头         │
│        ▼                                                   │
│   4× ProxyProvider ──HTTPS──▶ fuyao.aicubes.cn/mcp/{svc}   │
│                                                            │
│ Mount /admin  → 中文管理后台（Session+CSRF）                │
│ Route  /health/live · /health/ready                        │
└───────────────────────────────────────────────────────────┘
        │ 单 writer（BEGIN IMMEDIATE + asyncio.Lock，WAL）
        ▼
  SQLite state.sqlite3 + 加密 KV + Fernet 备份文件
```

核心部署不强制要求 Nginx、Redis 或容器：网关可以自行终止 TLS，也可以部署在 Nginx/Caddy/宝塔反代之后。应用以单 worker 运行；策略快照、熔断器和信号量是进程内状态，管理员会话与 OAuth KV 则持久化在 SQLite 中。

## 2. 模块映射（对应详细设计 M01–M20）

| 模块 | 代码 | 职责 |
| --- | --- | --- |
| M01 配置 | [app/config.py](../app/config.py) | env 文件/环境变量、SSRF 白名单、关键项缺失检测 |
| M02 常量 | [app/constants.py](../app/constants.py) | 四个固定上游、错误码、风险分级、审计事件名 |
| M03 存储 | [app/storage/db.py](../app/storage/db.py) | aiosqlite 单 writer、WAL、busy_timeout、迁移 |
| M04 密钥 | [app/security/secrets.py](../app/security/secrets.py) | 0600 Key 文件、Argon2 无关的密钥指纹、原子轮换/回滚 |
| M05 加密 KV | [app/security/sqlite_kv.py](../app/security/sqlite_kv.py) | OAuth client/token 的 Fernet 加密持久化 |
| M06 备份 | [app/storage/backup.py](../app/storage/backup.py) | 在线 sqlite backup、密封、SHA256、完整性校验、离线恢复 |
| M07 目录发现 | [app/catalog/discovery.py](../app/catalog/discovery.py) | tools/list 抓取、风险分级、schema hash、漂移检测 |
| M08 策略服务 | [app/policy/service.py](../app/policy/service.py) | 只读审批、版本化快照、回滚、`public_names()` |
| M09 上游管理 | [app/mcp/upstreams.py](../app/mcp/upstreams.py) | 每调用新建 client、`forward_incoming_headers=False` |
| M10 韧性 | [app/mcp/resilience.py](../app/mcp/resilience.py) | 全局/单工具信号量、超时、令牌桶、熔断、抖动退避 |
| M11 网关中间件 | [app/policy/guards.py](../app/policy/guards.py) | 请求全链路（见 §3） |
| M12 参数校验 | [app/mcp/validation.py](../app/mcp/validation.py) | 冻结 JSON Schema 入参校验 + 2MiB 响应上限 |
| M13 OAuth 桥 | [app/security/oauth.py](../app/security/oauth.py) | Google Provider、DCR、PKCE、sub 白名单 |
| M14 审计 | [app/observability/audit.py](../app/observability/audit.py) | trace、脱敏摘要、request_id 关联、business_data_time |
| M15 错误模型 | [app/observability/errors.py](../app/observability/errors.py) | HTTP/MCP/业务码三级分类，统一对外安全文案 |
| M16 时间语义 | [app/observability/timeutil.py](../app/observability/timeutil.py) | UTC 存储、上海时区展示、freshness metadata |
| M17 健康探针 | [app/health/probes.py](../app/health/probes.py) | 四上游探活、DEGRADED 聚合、告警 |
| M18 管理认证 | [app/security/admin_auth.py](../app/security/admin_auth.py) | Argon2id、锁定、Session 哈希存储、双提交 CSRF |
| M19 管理后台 | [app/admin/](../app/admin/routes.py) | Jinja2 中文页面 + JSON API（路由见 api.md） |
| M20 装配/启动 | [app/registry.py](../app/registry.py) · [app/main.py](../app/main.py) | Services 容器、combined lifespan、SAFE_MODE |

## 3. 一次 tools/call 的完整链路

[app/policy/guards.py](../app/policy/guards.py) `on_call_tool`：

1. **认证**：Bearer → claims.sub；无 sub 返回 `AUTH_REQUIRED`（401）
2. **sub 白名单**：每次请求实时查询 SQLite，并结合启动时的 `TRUSTED_GOOGLE_SUB`；未授权返回 `AUTH_SUBJECT_DENIED`（403），同时记录待审批候选
3. **发布门禁**：未完成安装/发布 → `INPUT_INVALID`（SAFE_MODE 不放行任何调用）
4. **策略与 schema**：工具须 enabled 且 schema hash 与审批时一致；入参按冻结的
   JSON Schema 校验（不发出任何上游请求）；熔断开启时 `UPSTREAM_CIRCUIT_OPEN`
5. **资源保护**：全局信号量（默认 4）+ 单工具信号量（默认 2）+ 调用超时
   （默认 12s）排队执行
6. **代理转发**：FastMCP ProxyProvider，服务端注入 `X-api-key`，
   `forward_incoming_headers=False`，客户端 Authorization/Cookie 不出网关
7. **结果处理**：
   - 成功：注入 `_gateway_metadata`（provider/service/trace_id/request_id/
     requested_at/responded_at/business_data_time），校验 ≤2MiB
   - 上游 HTTP 429 或业务码 4001：`UPSTREAM_LIMITED`，**抖动退避后仅重试一次**
   - 超时：`UPSTREAM_TIMEOUT`(504)，重试一次；502/503/504：`CONNECTION_ERROR`
   - 上游 5xx 被 MCP 客户端抹平为 JSON-RPC -32603 时，按协议码兜底归类为
     `CONNECTION_ERROR`；-32601/-32602 归为 `DATA_CONTRACT_ERROR`
   - 任何错误只回安全文案 + trace_id，内部堆栈/密钥不外泄
8. **审计**：无论成功失败写 `audit_events`（脱敏参数、状态码、上游码、
   request_id、耗时、business_data_time），并更新熔断

## 4. 数据模型（SQLite）

主要表（DDL 见 `app/storage/migrations/`）：

- `admin_accounts`：Argon2id 口令、失败计数、锁定
- `admin_sessions` / `auth_kv`：后台会话（仅存 sid/csrf 的 SHA256）；OAuth 加密 KV
- `upstream_servers`：四个固定上游及 enable 状态
- `discovered_tools`：工具目录、风险分级、输入 schema、schema_hash、生命周期
- `tool_policy`：每工具 enabled + 审批理由；`policy_revisions` 版本化可回滚
- `oauth_authorized_subjects`：Google sub 白名单与候选审批
- `audit_events`：trace 审计（含 `business_data_time` 列，迁移 002）
- `backups`：备份文件元数据（sha256/verified/大小），密文另存 `.enc`
- `app_settings`：非密文设置与发布标志（密钥绝不入此表）；当前设置 API 写入的键不会被启动链读取

并发模型：WAL + `busy_timeout=5000` + `PRAGMA synchronous=NORMAL`；多语句写事务
经单个 writer 连接的 `asyncio.Lock` 串行化并 `BEGIN IMMEDIATE`，20 并发压测无
`database is locked`（T-024）。

## 5. 安全机制汇总

- 传输：生产强制 HTTPS（`PUBLIC_BASE_URL` 校验），自签 TLS 仅供 loopback 开发
- OAuth：Google 作为身份提供方；网关对 Gemini 用 DCR（`token_endpoint_auth_method=none`、
  PKCE S256、native client、无 client_secret）；固定 scope `openid userinfo.email`
- 授权桥：信任锚是 Google `sub` 而非邮箱；白名单由环境变量与 SQLite 实时查询共同决定，后台批准/停用立即生效
- 后台：Argon2id（t=3,64MiB）、5 次失败锁 15 分钟、Session 不存明文、
  双提交 CSRF、危险操作需管理员口令复核
- 密钥：扶摇 Key 只在环境变量或 0600 文件；轮换必须先对四个上游 live 验证成功，
  失败保留旧 Key 并留 `.key.bak` 可回滚
- 治理：只有 READ_ONLY 工具可被审批；schema 漂移冻结；响应 2MiB 上限
- 工具注解：按风险等级输出 `readOnlyHint` / `destructiveHint` / `idempotentHint`，只读工具可减少 Gemini 不必要的逐次确认
- SSRF：上游 URL 只能是四个固定官方 HTTPS 路径（或开发模式 loopback mock）

## 6. 状态机

- 网关：`BOOTING → READY`；配置缺失 `SAFE_MODE`；未完成安装 `DEGRADED`
- 健康：四探针对象聚合 `UP / DEGRADED / DOWN`；单服务故障不拖垮其他服务（T-013）
- 熔断：连续 5 次失败开启 30s，之后半开探测；成功即复位
