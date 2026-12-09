# 发布检查清单

发布新版本前逐项确认。任何涉及密钥、数据库、备份、真实域名或个人信息的文件都不得进入提交。

## 1. 功能与质量

- [ ] `.venv/bin/ruff check app scripts tests` 通过；
- [ ] `.venv/bin/python -m bandit -q -r app scripts --severity-level high` 通过；
- [ ] `.venv/bin/python -m pytest tests/ -q` 全部通过；
- [ ] `PYTHONPATH=. .venv/bin/python scripts/smoke_e2e.py` 通过；
- [ ] 涉及 OAuth 时，两个 `/.well-known/oauth-*` 元数据地址均返回 200 JSON；
- [ ] 涉及 schema/迁移时，存量库升级与恢复路径已验证；
- [ ] 涉及打包时，wheel 包含全部子包、模板、静态文件与 SQL 迁移。

## 2. 敏感信息

- [ ] `gitleaks dir . --redact --no-banner --no-color` 零命中；
- [ ] `git status --short` 不包含 `.env`、`data/`、私钥、数据库、备份、`.venv`、缓存或内部 `.docx`；
- [ ] `git diff --cached` 不包含真实 API Key、OAuth Secret、JWT/Fernet 密钥、生产 IP/域名、个人邮箱；
- [ ] 截图中没有令牌、Cookie、密码或未脱敏日志。

## 3. 文档

- [ ] README 快速开始可复现；
- [ ] 部署、配置、开发、二开、代码导览链接有效；
- [ ] API、架构、runbook 与当前实现一致；
- [ ] CHANGELOG 已更新；
- [ ] LICENSE 与 NOTICE 存在。

## 4. Git 与 GitHub

- [ ] 从 `main` 创建发布提交；
- [ ] 提交信息符合 conventional commit；
- [ ] 推送前确认 remote 指向预期仓库；
- [ ] GitHub CI 通过；
- [ ] 创建版本标签，例如 `v1.0.0`；
- [ ] GitHub Release 包含变更摘要、升级注意事项和已知限制；
- [ ] 发布后重新 clone 到临时目录，确认没有遗漏文件或意外敏感文件。

## 5. 发布后验证

```bash
git clone <repo-url> /tmp/fuyao-release-check
cd /tmp/fuyao-release-check
python3.12 -m venv .venv
.venv/bin/pip install -e ".[dev]"
.venv/bin/ruff check app scripts tests
.venv/bin/python -m pytest tests/ -q
```
