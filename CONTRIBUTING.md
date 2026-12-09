# 参与贡献

感谢你关注 Fuyao Gemini Gateway。本项目采用 Apache-2.0 许可证；提交 Pull Request 即表示你同意以相同许可证贡献代码。

## 开发环境

要求 Python 3.12+。推荐使用 `uv` 创建隔离环境：

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e ".[dev]"
```

也可以使用标准库：

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
```

## 提交前检查

```bash
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
```

如本机已安装 gitleaks，请同时执行：

```bash
gitleaks dir . --redact --no-banner --no-color
```

测试目录分为四层：

- `tests/unit`：配置、错误模型、密钥、韧性、时间与健康统计等单元测试；
- `tests/contract`：目录、工具命名、策略与 schema 契约；
- `tests/integration`：安装、OAuth、备份、审计、限流、磁盘保护等集成测试；
- `tests/security`：CSRF、会话、白名单、登录限流、密钥泄漏与加密存储。

## 代码约定

- 保持单 worker 架构，不要引入 Redis、PostgreSQL 或多进程共享状态。
- 客户端传入的 `Authorization`、`Cookie`、`X-api-key` 不得透传到扶摇上游。
- 新工具默认不暴露，必须经过目录同步、风险分类和管理员审批。
- 只读工具必须携带正确的 MCP `readOnlyHint` / `destructiveHint` / `idempotentHint` 注解。
- 新增错误必须归入既有错误模型，并确保对外文案不包含密钥、令牌、堆栈或内部路径。
- 新增审计事件必须脱敏；业务数据时间与网关处理时间必须分开表达。
- 不要提交真实 `.env`、API Key、OAuth Secret、JWT/Fernet 密钥、TLS 私钥、数据库、备份或截图内的隐私数据。

## 数据库迁移

迁移文件位于 `app/storage/migrations/`，按编号递增。修改 schema 时：

1. 新增迁移，不修改已经发布的历史迁移；
2. 确认存量库升级会在迁移前创建 `system:pre-migration` 加密快照；
3. 为新迁移补充单元或集成测试；
4. 在 `docs/architecture.md` 更新数据模型说明。

## Pull Request 流程

1. 从 `main` 创建功能分支；
2. 完成代码、测试和文档；
3. 使用 conventional commit，例如 `feat: add audit export filter`；
4. 在 PR 中说明问题、方案、验证命令和兼容性影响；
5. 不要附带真实密钥、生产域名、个人邮箱或未经脱敏的日志。

## 安全问题

请勿为未修复的安全漏洞创建公开 Issue。仓库创建后请使用 GitHub Security Advisories 私密报告，流程见 [SECURITY.md](SECURITY.md)。
