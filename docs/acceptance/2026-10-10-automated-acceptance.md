# 自动化验收执行记录 — 2026-10-10

- 执行机：macOS 26.7.1（aarch64），Python 3.12.11
- 被测件：Fuyao Gemini Gateway（FastMCP 4.1.0 / mcp 2.3.0 / starlette 1.7.0）
- 上游：tests/support 内置四服务 FastMCP 应用 + scripts/mock_upstream.py（14 工具，强制 X-api-key）
- 结论：**125 passed**；smoke_e2e **17/17**；T-001~T-018、T-022~T-024 全部通过；
  T-019/T-020/T-021 条件性阻断（真机 + 真实凭据）

> 本文保留当日验收证据；当前测试数量与结论以 [../acceptance.md](../acceptance.md) 为准。

## 第三轮：F01~F18 逐项审计收口（105 → 125，+20）

第二轮后再次逐条对照 PRD 功能/反馈规则与异常矩阵，修复 8 项剩余缺口：

| 缺口 | 修复 | 证据用例 |
| --- | --- | --- |
| F01 探活无法区分 404 端点错误与 401/403 Key 权限问题（MCP 传输把非 JSON 错误体抹平为 -32603） | `raw_http_probe()` 单次真实 urllib POST 读取原始 HTTP 状态，分类 endpoint_not_found/auth/quota/tls/network 并给中文 hint；setup-probe 在 DOWN 时追加探测并返回 http_status/category/hint，向导表格新增「诊断提示」列；UP 时不增加请求 | test_raw_http_probe.py（4：404/401/429/拒连）、test_setup_gate.py（+1） |
| F03 仅 description 变更与 schema 漂移不可区分 | sync_one 增加 desc_changed 计数：文案变化只更新目录文案，**不冻结**已批工具；schema 变化仍冻结；同步结果与 sync_runs.diagnostics_json 带 desc_changed，上游页展示「说明变更 N（不冻结）」 | test_discovery_contract.py（+1） |
| F10 仪表盘缺 P95/失败率/OAuth 拒绝数/磁盘阈值 | stats() 每服务输出 calls/errors/avg_ms/p95_ms（nearest-rank）/failure_rate，顶层 denied_24h（AUTH_SUBJECT_DENIED 24h）、disk_low；新增 check_disk()（DISK_FREE_MIN_MB，默认 200 MiB）：低磁盘开告警并置 disk_low；仪表盘展示 P95/失败率/拒绝 KPI/磁盘横幅 | test_health_stats.py（2）、test_disk_guard.py（2） |
| F10 磁盘写满保护缺失 | `_guard_api` 对写操作在 disk_low 时返回 503 DB_READONLY（审计写入不受影响）；启动时先做一次磁盘检测 | test_disk_guard.py（2：写 503/读 200/恢复后可写、低磁盘下审计仍落库） |
| F11 审计不能按工具/账号过滤 | list_events 增加 tool（公开名→tool_id 子查询）与 subject（actor_hash 前缀）参数，页面与脱敏导出均支持 | test_audit_filters.py（1：页面过滤+导出过滤） |
| F14 加密备份只能生成不能下载/清理 | `GET /api/backups/{id}/download`（仅 .enc 密文、no-store、留审计）与 `DELETE /api/backups/{id}`（删文件+记录，不动活库）；设置页加「下载密文/删除」 | test_backup_download.py（3：密文可解密回 SQLite/删除 404/无会话 401） |
| F15 接入页缺 Mac 原生「未获官方确认」提示 | connect.html 增补条件性验证 T-019 说明（diagnostics.html 已有） | 页面人工核对 |
| F17 只有账号级锁定，缺 per-IP 爆破限速 | 新增 login_ip_failures 表（迁移 003）+ 10 次/15 分钟 IP 限速，登录第 11 次 429；计数持久化，重启不清；窗口过期自动重置；成功登录清零 | test_ip_login_throttle.py（3：HTTP 429+重启持久化、窗口重置、空 IP 豁免） |
| F18 存量库迁移前无强制备份 | db.pending_migration_versions()/has_existing_data()；_boot 在有数据且有待应用迁移时强制要求 BACKUP_FERNET_KEY，先落 created_by=system:pre-migration 加密快照再迁移，否则 SAFE_MODE 不迁移；空库免备份 | test_pre_migration_backup.py（3：空库检测/无 Key 拒迁/有 Key 先备份后迁移且数据保留） |

复验：

```text
$ .venv/bin/ruff check app/ tests/ && ruff format --check app/ tests/  -> All checks passed!
$ .venv/bin/python -m pytest tests/
125 passed in ~29s
$ PYTHONPATH=. python scripts/smoke_e2e.py   -> 17/17
```

## 2026-10-10 第二轮：F01~F18 深度审计后的增补

逐项对照 PRD F01~F18 与 AT 验收子项复查，发现并修复 4 个真实功能缺口 + 1 个输入
校验缺陷，新增 8 个 pytest 用例（97 → 105）：

| 缺口 | 修复 | 证据用例 |
| --- | --- | --- |
| F11 审计只能页面查看，无脱敏导出 | `GET /admin/api/audit/export`：复用过滤器、上限 10000、附件下载/no-store、redact 脱敏、导出自身留 AUDIT_EXPORT 审计；审计页加「脱敏导出」按钮 | test_audit_export.py（2） |
| F05 诊断仅 5 项粗检 | 扩为五阶段链路 8 项（db/config/TLS 真实证书校验/oauth 元数据/受保护资源/DCR 201+none/PKCE S256+缺 challenge 回跳/401 门），dev 无 Google 凭据时 6 项 SKIP 而非误报 | test_diagnostics.py（1） |
| F01-02 错 Key 也能完成安装发布 | setup 增加发布门禁：missing_critical_config + HealthMonitor 四上游探活，任一失败 400 且 kept_unpublished、不建管理员；dev loopback 豁免 Google 三项 | test_setup_gate.py（2：错 Key 拒绝/正确 Key 发布） |
| F09-02 错 Key（401）重试行为未被证明 | 运行时轮换坏 Key 实测上游仅触达 1 次（401 非重试类别），错误经 -32603 因果链分类为 CONNECTION_ERROR/UPSTREAM_UNAUTHORIZED 且不含坏 Key | test_wrong_key_no_retry.py（1） |
| F17 账号级限流定义但从未接线 | ResilienceHub 增加 per-subject 令牌桶（GATEWAY_SUBJECT_RATE_PER_SEC，默认 2/s），guards 在 schema 校验后、熔断前执行；超限本地 429 拒，不到上游 | test_subject_rate_limit.py（1） |
| 逗号分隔标的字符串绕过 MAX_TICKER_COUNT（死变量 count） | validation.py 修正计数逻辑，列表/元组与逗号串统一受限 | test_validation.py（+1） |

另：全项目 ruff 历史告警 55 项清零（check + format），并修正熔断 half-open 注释、
zip(strict=True)、`raise ... from None` 等健壮性细节；行为保持等价。

复验：

```text
$ .venv/bin/ruff check app/ tests/          -> All checks passed!
$ .venv/bin/python -m pytest tests/ -q
105 passed in ~26s
```

## 命令与结果（首轮）

```text
$ .venv/bin/python -m pytest tests/ -q
........................................................................ [ 74%]
.........................                                                [100%]
97 passed in 21.75s
```

```text
$ PYTHONPATH=. .venv/bin/python scripts/smoke_e2e.py
[PASS] liveness 200
[PASS] setup page before install
[PASS] setup probe meta UP
[PASS] setup create admin
[PASS] setup-probe disabled after install
[PASS] api 401 without session
[PASS] admin login 302
[PASS] CSRF rejection 403
[PASS] catalog sync discovered added=14
[PASS] new tools pending pending=14
[PASS] approve meta_get_meta_tickers_search
[PASS] approve a_share_get_a_share_prices_snapshot
[PASS] tools/list only approved (2)
[PASS] approved call returns real data
[PASS] unapproved -> POLICY_DENIED
[PASS] bad params -> INPUT_INVALID
[PASS] snapshot has data_time
=== 17/17 checks passed ===
```

## 本地自签 TLS 实测（bash scripts/run_local_tls.sh）

```text
GET   https://127.0.0.1:8443/health/live  -> 200 {"status":"alive"}
GET   https://127.0.0.1:8443/admin/setup -> 200
POST  /admin/api/setup                   -> 200
POST  /admin/api/catalog/sync            -> 200 added=14
PUT   /policies/tools/<meta tid>         -> 200
MCP over TLS tools/list                  -> ['meta_get_meta_tickers_search']
MCP over TLS tools/call(茅台)            -> is_error=False
  payload: {"request_id":"mock-meta-req-0001","data_time":"2026-10-09T15:00:00+08:00",
            "matches":[["600519.SH","贵州茅台","SH"]],
            "_gateway_metadata":{"provider":"同花顺扶摇金融数据 API", ...}}
```

说明：本地模式未配 Google 凭据，`/.well-known/oauth-protected-resource/mcp`
不挂载（OAuth 关闭），MCP 经 DEV_MCP_SUBJECT loopback 直通；生产配置 GOOGLE_*
后该表面由 T-001/T-002 用例覆盖。

## 备份/恢复 CLI 实测

```text
$ bootstrap_admin.py --name admin --password ********      -> admin created
$ backup_sqlite.py backup
  backup=bak_573f… file=bak_573f….enc verified=True bytes=218552
$ backup_sqlite.py verify bak_573f….enc                     -> OK
$ backup_sqlite.py restore bak_573f….enc /tmp/…/r.sqlite3 --i-stopped-the-gateway
  restored ... integrity_check=ok
$ sqlite3 restored.sqlite3: integrity ok, admin_accounts=1
```

## 阻断项

| 编号 | 阻断原因 | 解除条件 |
| --- | --- | --- |
| T-019/T-020/T-021 | 需 Gemini 真实客户端、Google OAuth 已发布凭据、真实扶摇 Key 与公网可信 TLS | 按 docs/runbook.md §10 在生产执行并回填本记录 |
