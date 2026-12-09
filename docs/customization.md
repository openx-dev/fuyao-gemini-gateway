# 二次开发指南

本文说明如何在不破坏现有安全红线的前提下扩展网关。修改前建议先阅读 [代码导览](code-walkthrough.md) 与 [架构说明](architecture.md)。

## 1. 不可破坏的安全红线

1. 扶摇 Key 只能在服务端注入，客户端传入的 `Authorization`、`Cookie`、`X-api-key` 不得透传到上游。
2. 工具默认不暴露，必须同步、分类、审批后才能出现在 `tools/list`。
3. 只读工具才可审批；风险不明确的工具保持 `REVIEW` 或 `DENIED`。
4. 审批时固化 input schema 与 hash；schema 漂移后自动下架。
5. 上游目标必须是固定 HTTPS allow-list，不能接受用户动态 URL。
6. 错误、日志、审计、导出不得包含密钥、令牌、堆栈或内部绝对路径。
7. 保持单 worker；不要引入多进程共享内存状态。

## 2. 代码结构

```text
app/
  config.py             配置与 SSRF 校验
  constants.py          上游、错误码、风险等级、审计事件
  main.py               ASGI 组装与生命周期
  registry.py           服务容器与发布
  catalog/              工具发现与 schema 哈希
  policy/               工具策略、中间件、调用治理
  mcp/                  上游代理、韧性、参数校验
  security/             管理员认证、OAuth、密钥、加密 KV
  storage/              SQLite、迁移、备份
  observability/        审计、错误、时间语义
  health/               探活与就绪
  admin/                中文后台页面与 API
scripts/                启动、mock、smoke、备份和恢复工具
tests/                  单元、契约、集成、安全测试
```

## 3. 新增一个上游服务

当前四个上游是编译期 allow-list。新增上游需要同时修改代码和测试，不能只在数据库插入 URL。

### 3.1 修改固定上游表

在 `app/constants.py` 的 `OFFICIAL_UPSTREAMS` 增加：

```python
OFFICIAL_UPSTREAMS: dict[str, str] = {
    # existing entries...
    "new_service": "https://upstream.example.com/mcp/new-service",
}
```

同时更新 `OFFICIAL_HOST` 或扩展 `assert_url_allowed()` 以支持多个合法 host。不要简单关闭 SSRF 校验。

### 3.2 确认服务 ID 与路径映射

内部 ID 使用下划线（如 `a_share`），上游路径可能使用连字符（`/mcp/a-share`）。`app/config.py` 的 `assert_url_allowed()` 已从 `OFFICIAL_UPSTREAMS` 派生允许路径；新增服务时应保持这一方式，避免再次出现路径误拒绝。

### 3.3 补充风险分类

在 `app/catalog/discovery.py` 中为新服务的工具命名增加分类规则。无法确认只读的工具必须落入 `REVIEW`，不要默认 `READ_ONLY`。

### 3.4 补充测试

至少增加：

- 官方 URL 通过 SSRF 校验；
- 非官方 host、内网地址、非 HTTPS、错误路径被拒绝；
- 新服务工具发现后默认 `enabled=0`；
- 跨服务同名工具的 `public_name` 仍唯一；
- 新服务停用后其工具从 `tools/list` 消失。

## 4. 修改工具审批策略

策略核心在 `app/policy/service.py`：

- `reload()` 从数据库构建内存快照；
- `public_names()` 返回可暴露工具名；
- `get()` 返回单个工具的审批信息；
- `set_tool_enabled()` 写入策略并生成新版本。

中间件在 `app/policy/guards.py` 的 `on_list_tools` 中过滤工具并输出 MCP ToolAnnotations。只读工具应设置：

```python
ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
)
```

风险等级来自数据库中的 `risk_level`，不要在中间件里对所有工具硬编码“只读”。

## 5. 新增管理后台页面

1. 在 `app/admin/routes.py` 增加 GET 页面路由和 JSON API；
2. 在 `app/admin/templates/` 增加 Jinja2 模板；
3. 在 `app/admin/templates/base.html` 增加导航项；
4. 如需交互，在 `app/admin/static/app.js` 增加逻辑；
5. 所有写 API 必须经过既有会话、CSRF 与磁盘写保护中间件；
6. 危险操作增加管理员口令复核；
7. 在 `docs/api.md` 记录接口。

页面加载使用服务容器：

```python
from app.registry import services

svc = services()
```

不要在路由里重新创建数据库连接或上游客户端。

## 6. 新增数据库迁移

迁移目录：`app/storage/migrations/`。

规则：

1. 新建递增编号文件，例如 `006_add_example.sql`；
2. 不修改已发布的 001–005；
3. 使用 `IF NOT EXISTS` 时要谨慎，避免掩盖真实 schema 冲突；
4. 更新时间使用 UTC ISO8601；
5. 为新表/字段补迁移测试；
6. 更新 `docs/architecture.md` 的数据模型。

启动时 `Database.migrate()` 自动按版本执行。存量库有待应用迁移且已有数据时，`app/main.py` 会先创建 `system:pre-migration` 加密备份；缺少 `BACKUP_FERNET_KEY` 会拒绝迁移并进入 SAFE_MODE。

## 7. 新增错误分类

在 `app/constants.py` 增加错误码，并同步：

1. `ERROR_HTTP_STATUS`；
2. `ERROR_USER_GUIDANCE`；
3. `app/observability/errors.py` 的分类逻辑；
4. 相关集成测试；
5. `docs/api.md` 的错误表。

上游错误至少区分：

- 认证/权限：`UPSTREAM_UNAUTHORIZED` / `UPSTREAM_FORBIDDEN`；
- 限流：`UPSTREAM_LIMITED`；
- 超时：`UPSTREAM_TIMEOUT`；
- 连接/5xx：`CONNECTION_ERROR`；
- 协议/结构漂移：`DATA_CONTRACT_ERROR`。

不要用泛化的 `MCPError` 文案替代真实分类。

## 8. 扩展审计

审计事件类型在 `app/constants.py`，写入逻辑在 `app/observability/audit.py`。

新增事件时：

- 记录 `trace_id`、`actor_hash`、结果、耗时和必要的安全摘要；
- 不记录原始参数中的敏感字段；
- 使用 `safe_args_digest()` 生成白名单摘要；
- 导出必须复用同一 `redact()` 逻辑；
- 在 `docs/api.md` 说明新事件类型。

## 9. 新增配置项

1. 在 `app/config.py` 的 `Settings` 增加字段、默认值与范围校验；
2. 在 `.env.example` 与 `deploy/env.sample` 同步添加占位符；
3. 在 `docs/configuration.md` 增加说明；
4. 如果可在后台热修改，接入 `app_settings` 与设置 API；
5. 密钥不得写入 `app_settings`。

## 10. 新增启动器或打包资源

如果新增模板、静态文件或 SQL 迁移，确保 `pyproject.toml` 的 package-data 能包含它们：

```toml
[tool.setuptools.package-data]
app = ["admin/templates/*.html", "admin/static/*", "storage/migrations/*.sql"]
```

修改后构建 wheel 并检查内容：

```bash
uv build --wheel --out-dir /tmp/fuyao-wheel
python -c "import glob,zipfile; z=zipfile.ZipFile(glob.glob('/tmp/fuyao-wheel/*.whl')[0]); print('\n'.join(z.namelist()))"
```

## 11. 验证清单

```bash
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
PYTHONPATH=. .venv/bin/python scripts/smoke_e2e.py
gitleaks dir . --redact --no-banner --no-color
```

涉及 OAuth 的修改还要验证：

- `/.well-known/oauth-protected-resource/mcp` 返回 200 JSON；
- `/.well-known/oauth-authorization-server` 返回 200 JSON；
- `POST /register` 返回 201；
- `/authorize` 正确跳转 consent；
- `/mcp` 未认证返回 401 与标准 `WWW-Authenticate`。
