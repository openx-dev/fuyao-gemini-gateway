# 开发指南

## 1. 环境准备

要求 Python 3.12+。推荐 `uv`：

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

标准方式：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

> 如果使用 `pip`，请执行 `.venv/bin/python -m pip install -e ".[dev]"`。

安装后执行：

```bash
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
```

## 2. 一键本地运行

```bash
PYTHON_BIN=python3.12 bash scripts/run_local_tls.sh
```

该脚本使用 mock 上游和开发 subject，不需要真实 Key 或 Google OAuth。默认端口：

- 网关：`https://127.0.0.1:8443`
- mock：`http://127.0.0.1:9100`

可通过环境变量覆盖：

```bash
PYTHON_BIN=python3.12 PORT=9443 MOCK_PORT=9200 bash scripts/run_local_tls.sh
```

## 3. 测试分层

| 目录 | 目的 | 典型内容 |
| --- | --- | --- |
| `tests/unit` | 快速验证纯逻辑 | 配置、SSRF、错误分类、密钥、韧性、审计脱敏、健康统计 |
| `tests/contract` | 验证治理契约 | 工具命名、目录同步、schema 冻结、服务停用 |
| `tests/integration` | 验证真实 ASGI 链路 | 安装、OAuth、MCP 调用、备份、审计、限流、磁盘保护 |
| `tests/security` | 验证安全边界 | CSRF、会话、白名单、登录限流、密钥泄漏、KV 加密 |

运行单文件：

```bash
.venv/bin/python -m pytest tests/integration/test_oauth_bridge.py -q
```

运行单个用例：

```bash
.venv/bin/python -m pytest tests/unit/test_config.py::test_empty_trusted_sub_allows_candidate_cold_start -q
```

测试使用临时 SQLite 和 loopback mock，不应访问真实扶摇或 Google 服务。

## 4. Mock 上游

单独启动：

```bash
MOCK_REQUIRE_KEY=mock-key .venv/bin/python -m scripts.mock_upstream --port 9100
```

mock 会模拟四个服务、`X-api-key` 校验、`tools/list`、`tools/call`、限流、超时和 schema 漂移等场景。实现位于 `scripts/mock_upstream.py`。

## 5. 端到端冒烟

先启动 mock，再运行：

```bash
PYTHONPATH=. .venv/bin/python scripts/smoke_e2e.py
```

冒烟覆盖：安装探活、发布门禁、管理员登录、401/302/CSRF、目录同步、工具审批、`tools/list`、真实调用、策略拒绝、参数拒绝和业务数据时间证据。

## 6. 路由检查

```bash
.venv/bin/python scripts/inspect_routes.py
```

该脚本导出当前 ASGI 路由，适合在新增页面或 OAuth 端点后核对路径，避免出现 `/mcp/mcp` 或 `/.well-known` 被遮蔽等问题。

## 7. 备份与恢复 CLI

```bash
.venv/bin/python scripts/backup_sqlite.py backup
.venv/bin/python scripts/backup_sqlite.py list
.venv/bin/python scripts/backup_sqlite.py verify <backup-id>
```

恢复必须停机执行：

```bash
.venv/bin/python scripts/backup_sqlite.py restore <backup-id> <target-db> --i-stopped-the-gateway
```

## 8. 管理员恢复

```bash
.venv/bin/python scripts/bootstrap_admin.py --name admin --reset
```

按提示输入新口令，或使用受控的 `ADMIN_PASSWORD` 环境变量。不要将真实口令写入 shell 历史。

## 9. 调试建议

- 使用 `trace_id` 串联 MCP 调用、审计和上游 request_id。
- 先看 `/health/live`，再看 `/health/ready`，最后看后台「诊断」页。
- 上游 5xx 可能被 MCP 客户端包装为 JSON-RPC `-32603`，排障时同时检查原始 HTTP 状态与协议错误码。
- 修改工具 schema 后必须重新同步并重新审批；仅描述变化不会触发冻结。
- 修改 OAuth 元数据路径后，务必通过公网 HTTPS 验证 `/.well-known/oauth-protected-resource/mcp` 与 `/.well-known/oauth-authorization-server`。
- 不要在日志中打印完整环境变量、Authorization、Cookie 或 API Key。

## 10. 提交前清单

```bash
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
gitleaks dir . --redact --no-banner --no-color   # 可选，本机安装后
git status --short
git diff --check
```

更多约定见 [贡献指南](../CONTRIBUTING.md)。
