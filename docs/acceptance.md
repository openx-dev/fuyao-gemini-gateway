# 验收记录（T-001 ~ T-024）

**结论：可自动化的 21 项全部通过（142 个 pytest 用例 + 17 项端到端冒烟）；
T-019/T-020/T-021 为 Gemini 真机验收，属条件性项，需在生产环境用真实扶摇 Key 与
Google OAuth 凭据按 [runbook §10](runbook.md#10-真机验收t-019--t-020--t-021) 执行。**

复现方式：

```bash
.venv/bin/python -m pytest tests/ -q                      # 142 passed
# 端到端冒烟（另起 mock）：
MOCK_REQUIRE_KEY=mock-key .venv/bin/python -m scripts.mock_upstream --port 9100 &
PYTHONPATH=. .venv/bin/python scripts/smoke_e2e.py       # 17/17
# 本地自签 TLS 真机形态：
bash scripts/run_local_tls.sh
```

## 验收矩阵

| 编号 | 验收点（PRD） | 类别 | 结果 | 自动化证据 |
| --- | --- | --- | --- | --- |
| T-001 | OAuth 发现；匿名 /mcp 返回 401 与正确 WWW-Authenticate | 协议 | ✅ 通过 | tests/integration/test_oauth_bridge.py（AS metadata 200、受保护资源文档、未认证 401 + `Bearer scope=… resource_metadata=…`） |
| T-002 | DCR + 授权码 PKCE 后 tools/list 正常 | 协议 | ✅ 通过 | 同文件：POST /register 201（native/none/无 secret/固定 scope）；S256 →302 /consent；缺 challenge、plain 被拒 |
| T-003 | 非白名单 sub → 403 且不能 tools/list | 安全 | ✅ 通过 | tests/security/test_subject_allowlist.py |
| T-004 | 原始 Key 不出现在日志/错误/JSON/导出 | 安全 | ✅ 通过 | tests/security/test_secret_leak.py |
| T-005 | 上游只收到网关注入的 X-api-key，无 OAuth Token/Cookie | 安全 | ✅ 通过 | tests/integration/test_header_isolation.py（真实 loopback HTTP 抓取上游所见头） |
| T-006 | 任意第三方/动态 URL 被拒绝（SSRF） | 安全 | ✅ 通过 | tests/unit/test_config.py（loopback 越权路径、内网 IP、file://、非官方 host、非 https 全拒） |
| T-007 | 新工具默认 enabled=0；schema 变动待审 | 治理 | ✅ 通过 | tests/integration/test_gateway_flow.py（14 工具 pending） |
| T-008 | 跨服务同名工具具备唯一 public_name | 治理 | ✅ 通过 | tests/contract/test_policy_contract.py |
| T-009 | 停用服务后其工具从 tools/list 消失 | 治理 | ✅ 通过 | tests/contract/test_policy_contract.py |
| T-010 | 不符 inputSchema 的参数被拒且不触发上游 | 调用 | ✅ 通过 | test_gateway_flow.py（`INPUT_INVALID`） |
| T-011 | 429/业务码 4001 仅退避重试一次，不伪造数据 | 韧性 | ✅ 通过 | tests/integration/test_resilience_flow.py（瞬时失败第 2 次返回真实价 1688.0；持续失败 UPSTREAM_LIMITED、arrivals==2、审计 503 + request_id） |
| T-012 | 超时转可理解错误，不泄漏堆栈/敏感头 | 韧性 | ✅ 通过 | 同文件（0.4s 超时×2+退避，UPSTREAM_TIMEOUT，审计 504/ERROR） |
| T-013 | 部分故障：meta DOWN 时 a_share 可用，健康 DEGRADED，恢复后自愈 | 韧性 | ✅ 通过 | 同文件（三阶段：全 UP → meta 502 注入 DOWN/DEGRADED/告警/余服务可用/死服务 CONNECTION_ERROR → 恢复 UP、告警清空） |
| T-014 | trace_id 关联调用、上游 request_id 与最终状态；审计可脱敏导出 | 可观测 | ✅ 通过 | tests/integration/test_trace_freshness.py + T-011 审计断言；tests/integration/test_audit_export.py（F11：过滤生效、下载头/no-store、无 mock-key/sk-/Bearer、导出动作自身写 AUDIT_EXPORT/OK/actor_hash、trace_id 精确过滤） |
| T-015 | 无 CSRF 的变更请求被拒 | 安全 | ✅ 通过 | tests/security/test_csrf_and_setup.py、冒烟「CSRF rejection 403」 |
| T-016 | 重启后保留 DCR 注册信息，原 client_id 仍可授权 | 持久化 | ✅ 通过 | test_oauth_bridge.py（冷重启：/register 所得 client_id 重启后 /authorize 仍 302 /consent，加密 KV 落 SQLite） |
| T-017 | 备份通过完整性验证，恢复后权限/工具一致 | 持久化 | ✅ 通过 | tests/integration/test_backup_restore.py（在线 .enc 0600/Fernet、integrity_check、恢复后 enabled 策略数一致、异密钥拒绝）；scripts/backup_sqlite.py CLI 实测 |
| T-018 | 无 Redis/Nginx/Postgres 等中间件依赖 | 部署 | ✅ 通过 | tests/unit/test_no_external_middleware.py（未安装、清单无、代码无 import/DSN、本地 sqlite 文件） |
| T-019 | Gemini Web Custom App 授权并真实检索 | 真机 | ⏸ 条件性 | 需真实 Key + 公网 HTTPS + Google 凭据；按 runbook §10 执行 |
| T-020 | Android Gemini App @应用名 真实查询 | 真机 | ⏸ 条件性 | 同上 |
| T-021 | macOS 原生不支持时网页可用并明确提示 | 真机 | ⏸ 条件性 | 接入页 /admin/connect 已给出浏览器路径 |
| T-022 | 新 Key 验证失败继续使用旧 Key，可回滚 | 安全 | ✅ 通过 | tests/integration/test_key_rotation.py（错误口令 403；坏 Key 四服务全失败→KEY_INVALID/kept_old_key，旧 Key 调用仍成功；.key.bak 不产生；有效 Key 轮换后热重建；离线 rollback_file 还原） |
| T-023 | 区分查询时刻与源数据时点，不把网关时间称行情时间 | 数据质量 | ✅ 通过 | test_trace_freshness.py（business_data_time 原样 2026-10-09、responded_at 为当前且非行情时间、缺失为 null、审计列落库） |
| T-024 | 超并发排队/限流且 SQLite 无 database locked | 容量 | ✅ 通过 | test_resilience_flow.py（per-tool=1、20 并发全部成功、20 个 seq 齐全、耗时≥串行下界、审计无 LOCK 码） |

## 附加自动化覆盖

- 单元：配置/SSRF、错误分类、熔断/令牌桶、审计脱敏、目录、schema 校验（含逗号分隔
  标的串同样受 MAX_TICKER_COUNT 约束）、时间语义、密钥/轮换/Fernet、Argon2 与
  CSRF、KV 加密 blob 结构
- 安全：后台会话与 CSRF、sub 白名单、密钥泄漏扫描、KV 加密；空白
  `TRUSTED_GOOGLE_SUB` 允许首次 MCP 请求被拒后记录候选并审批冷启动
- 工具注解：`tests/unit/test_tool_annotations.py` 验证 READ_ONLY 工具输出
  `readOnlyHint/destructiveHint/idempotentHint`，REVIEW 工具不冒充只读
- PRD 功能缺口补测（深度 F01~F18 审计后新增）：
  - **F01-02 发布门禁**：tests/integration/test_setup_gate.py——错 Key 下 setup 返回
    400 UPSTREAM_UNREACHABLE/kept_unpublished + 四服务 failures，/health/ready 503，
    /admin/setup 仍可重试；正确 Key 才发布且 ready 200
  - **F05 分阶段诊断**：tests/integration/test_diagnostics.py——8 个检查项齐全，
    dev 模式 6 个 Google/TLS 项 SKIP（非误报 FAIL），两次 trace_id 唯一
  - **F09-02 错 Key 不重试**：tests/integration/test_wrong_key_no_retry.py——运行时
    轮换坏 Key 后 401 仅触达上游 1 次（arrivals 增量恰为 1），ToolError 为
    UPSTREAM_UNAUTHORIZED/CONNECTION_ERROR 且不含坏 Key，恢复后成功
  - **F11 脱敏导出**：tests/integration/test_audit_export.py（见 T-014）
  - **F17 账号级限流**：tests/integration/test_subject_rate_limit.py——per-subject
    令牌桶（rate=1/s、burst=2）：第 3 次本地拒绝 GATEWAY_RATE_LIMIT/429，上游
    arrivals 不增，审计 DENIED/429；补充窗口后恢复
  - **F01 探活错误分类**：tests/unit/test_raw_http_probe.py（404 端点/401·403 Key
    权限/429 限流/TLS/网络五类）+ test_setup_gate.py（错 Key 探活返回 category=auth）
  - **F03 说明变更差异**：test_discovery_contract.py——仅文案变更计 desc_changed=1、
    changed=0 且不冻结已批工具，目录文案已刷新
  - **F10 P95/失败率/磁盘门禁**：tests/unit/test_health_stats.py（nearest-rank
    P95、failure_rate、denied_24h、disk_low 告警置位/恢复）+
    tests/integration/test_disk_guard.py（写操作 503 DB_READONLY、读不受影响、
    审计在低磁盘下仍落库）
  - **F11 工具/账号过滤**：tests/integration/test_audit_filters.py——按公开名
    （解析 tool_id）与账号哈希前缀过滤，页面与脱敏导出一致
  - **F14 备份下载/清理**：tests/integration/test_backup_download.py——下载仅
    Fernet 密文（可解密回 SQLite 头、明文不落浏览器）、删除后 404、无会话 401
  - **F17 per-IP 登录限速**：tests/security/test_ip_login_throttle.py——10 次/15
    分钟后 429、计数落库重启不清、窗口过期重置、空 IP 豁免
  - **F18 迁移前加密备份**：tests/unit/test_pre_migration_backup.py——空库免备份、
    存量库缺 BACKUP_FERNET_KEY 拒迁 SAFE_MODE、有 Key 先落 system:pre-migration
    快照再迁移且原数据保留
- 端到端冒烟：安装向导探活 → 建管理员（含发布门禁）→ 401/302/CSRF → 同步 14 工具 →
  pending → 审批 → tools/list 仅 2 个 → 真实调用 → POLICY_DENIED →
  INPUT_INVALID → data_time 证据，共 17/17

## 真机验收前检查清单

- [ ] PUBLIC_BASE_URL 为公网 https，TLS 证书受信
- [ ] /health/ready 返回 READY；/admin 诊断 8 项 PASS（未配 Google 凭据时相关项为 SKIP）
- [ ] TRUSTED_GOOGLE_SUB 已包含本人 sub，或本人已在首次 MCP 请求被拒后从候选列表批准
- [ ] 至少审批一个只读检索工具（如 meta_get_meta_tickers_search）
- [ ] 非白名单 Google 账号验证被拒并留 DENIED 审计
