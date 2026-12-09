# Fuyao Gemini Gateway · 扶摇 Gemini 金融数据连接网关

一个可自托管的**认证桥接 + 只读金融工具治理**网关：把同花顺扶摇的四个 MCP 上游（A 股行情、指数、基金、元数据）安全接入 Gemini Custom Apps。

- 对 **Gemini**：提供 MCP Streamable HTTP + OAuth 2.0（DCR / PKCE S256）授权服务。
- 对 **扶摇**：调用时只在服务端注入 `X-api-key`；管理员轮换 Key 时通过 HTTPS 后台提交，Key 不进入 Gemini 或上游响应。
- 对 **管理员**：提供中文后台，完成安装发布、目录同步、工具审批、白名单、密钥轮换、加密备份、审计、诊断与监控。

> 本项目是独立开源项目，不是同花顺、扶摇、Google 或 Gemini 的官方产品。使用扶摇 API 需自行持有有效凭据并遵守上游服务条款。

## 核心能力

| 领域 | 能力 |
| --- | --- |
| 协议 | MCP Streamable HTTP、OAuth 2.0、DCR、PKCE S256、Google 身份桥接 |
| 接入 | Gemini 默认 DCR 路径；高级手工公共客户端路径；多 Google 账号白名单 |
| 治理 | 工具目录同步、风险分类、schema 冻结、默认不暴露、审批与策略回滚 |
| 安全 | SSRF 固定白名单、请求头隔离、Argon2id、CSRF、登录限流、Fernet 加密 |
| 韧性 | 并发闸、超时、熔断、有限重试、账号级限流、2 MiB 响应上限 |
| 可观测 | 全链路 trace、脱敏审计、P95/失败率、磁盘低水位、五阶段诊断 |
| 运维 | SQLite WAL、加密备份、密文下载、离线恢复、迁移前自动快照 |

## 架构一览

```mermaid
flowchart LR
    G[Gemini Custom App] -->|MCP + OAuth| F[FastMCP / ASGI]
    F --> P[GatewayPolicyMiddleware]
    P -->|服务端注入 X-api-key| U[4 个扶摇 MCP 上游]
    F --> A[中文管理后台]
    F --> H[健康检查]
    P --> D[(SQLite WAL)]
    A --> D
```

单 worker 运行，策略快照、熔断器和信号量保存在进程内；持久状态保存在 SQLite。无需 Redis、PostgreSQL 或额外消息队列。

## 本地快速体验

不需要真实扶摇 Key 或 Google OAuth 凭据。脚本会创建虚拟环境、生成自签 TLS 证书、启动四个 mock 上游和网关：

```bash
PYTHON_BIN=python3.12 bash scripts/run_local_tls.sh
```

打开 <https://127.0.0.1:8443/admin/setup>（接受自签证书），然后：

1. 创建管理员；
2. 同步工具目录；
3. 在「工具」页审批只读工具；
4. 使用开发 subject 直通模式调用 MCP。

详细说明见 [本地开发](docs/development.md)。

## 生产部署

前置条件：

- Linux、Python 3.12+；
- 一个解析到服务器的公网域名与可信 TLS 证书；
- 扶摇 API Key；
- Google Cloud OAuth Web 客户端（Client ID / Secret）。

最小部署流程：

```bash
sudo useradd -r -s /usr/sbin/nologin -d /var/lib/fuyao-gateway fuyao
sudo install -d -o fuyao -g fuyao /var/lib/fuyao-gateway /etc/fuyao-gateway/tls
sudo cp -r . /opt/fuyao-gateway
cd /opt/fuyao-gateway
sudo python3.12 -m venv .venv
sudo .venv/bin/pip install .
sudo cp deploy/env.sample /etc/fuyao-gateway/gateway.env
sudo chmod 600 /etc/fuyao-gateway/gateway.env
# 编辑 gateway.env，放置 TLS 证书
sudo cp deploy/fuyao-gateway.service /etc/systemd/system/
sudo systemctl enable --now fuyao-gateway
```

打开 `https://<你的域名>/admin/setup` 完成初始化。Google OAuth 回调必须精确配置为：

```text
https://<你的域名>/auth/callback
```

部署方式、宝塔 Python 项目管理器、反向代理、升级与卸载见 [部署指南](docs/deployment.md)；全部配置项见 [配置参考](docs/configuration.md)。

## Gemini 接入

初始化并审批工具后，在 Gemini Custom App 中填写：

```text
https://<你的域名>/mcp
```

默认走 DCR，Client ID / Client Secret 留空。首次连接会经过网关确认页和 Google 登录；新 Google 账号首次调用被拒后会进入候选列表，管理员在「安全与备份」页批准后即可重试。

## 文档索引

| 文档 | 内容 |
| --- | --- |
| [部署指南](docs/deployment.md) | 本地、systemd、宝塔、TLS、反向代理、升级与卸载 |
| [配置参考](docs/configuration.md) | 环境变量、密钥生成、配置优先级与安全建议 |
| [开发指南](docs/development.md) | 开发环境、测试分层、mock、smoke 与调试 |
| [二次开发指南](docs/customization.md) | 新上游、工具策略、后台页面、迁移、错误与审计扩展 |
| [代码导览](docs/code-walkthrough.md) | 启动、MCP、OAuth、后台、数据模型逐模块讲解 |
| [架构说明](docs/architecture.md) | 模块映射、调用链路、数据模型与安全设计 |
| [接口说明](docs/api.md) | MCP、OAuth、管理 API 与健康检查 |
| [运维手册](docs/runbook.md) | 巡检、备份恢复、密钥轮换、故障处置与真机验收 |
| [验收记录](docs/acceptance.md) | 自动化验收矩阵与证据 |
| [发布检查清单](docs/release-checklist.md) | 质量、敏感信息、文档与 GitHub 发布门禁 |
| [贡献指南](CONTRIBUTING.md) | 开发约定、测试与 PR 流程 |
| [安全策略](SECURITY.md) | 私密漏洞报告与部署安全基线 |

## 测试

```bash
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
```

端到端冒烟（另起 mock 上游）：

```bash
MOCK_REQUIRE_KEY=mock-key .venv/bin/python -m scripts.mock_upstream --port 9100 &
PYTHONPATH=. .venv/bin/python scripts/smoke_e2e.py
```

测试目录：`tests/unit`（单元）、`tests/contract`（治理契约）、`tests/integration`（集成）、`tests/security`（安全）。

## 目录结构

```text
app/                应用源码（配置、MCP、OAuth、策略、存储、后台、健康）
scripts/            启动、mock、smoke、备份、管理员恢复等工具
tests/              单元、契约、集成与安全测试
deploy/             systemd unit 与环境变量模板
assets/             项目 Logo
docs/               架构、API、部署、运维、二开与代码讲解
.github/workflows/   CI
```

## 许可证

本项目采用 [Apache License 2.0](LICENSE)。详见 [NOTICE](NOTICE)。
