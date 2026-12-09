# 运维手册（Runbook）

> 安装与宝塔部署见 [部署指南](deployment.md)，完整配置见 [配置参考](configuration.md)，逐模块实现见 [代码导览](code-walkthrough.md)。

## 1. 前置条件

- 一台 Linux（或 macOS 本地体验），Python 3.12+
- 一个解析到本机的 HTTPS 域名（Gemini/Google OAuth 要求公网可信 TLS）
- 扶摇 API Key；Google Cloud OAuth 客户端（Client ID / Secret）
- 不需要：Redis、Nginx、PostgreSQL、Docker。网关可自行终止 TLS，也可放在 Nginx/Caddy/宝塔反代之后

## 2. 安装（systemd）

```bash
sudo useradd -r -s /usr/sbin/nologin -d /var/lib/fuyao-gateway fuyao
sudo install -d -o fuyao -g fuyao -m 750 /var/lib/fuyao-gateway
sudo install -d -o fuyao -g fuyao -m 750 /var/lib/fuyao-gateway/backups
sudo install -d -o root -g fuyao -m 750 /etc/fuyao-gateway
sudo install -d -o root -g fuyao -m 750 /etc/fuyao-gateway/tls

sudo cp -r . /opt/fuyao-gateway
cd /opt/fuyao-gateway
sudo python3 -m venv .venv && sudo .venv/bin/pip install --upgrade pip && sudo .venv/bin/pip install .

# 放置 TLS 证书（fullchain + privkey，key 建议 root:fuyao 0640）
sudo cp deploy/env.sample /etc/fuyao-gateway/gateway.env
sudo chmod 600 /etc/fuyao-gateway/gateway.env
sudo vi /etc/fuyao-gateway/gateway.env          # 见 §3
sudo chown root:fuyao /etc/fuyao-gateway/tls/*.pem
sudo chmod 640 /etc/fuyao-gateway/tls/*.pem

sudo cp deploy/fuyao-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fuyao-gateway
sudo journalctl -u fuyao-gateway -f
```

浏览器打开 `https://<域名>/admin/setup`，按向导：确认四上游探活 →
创建管理员（口令 ≥10 位）→ 同步目录 → 工具页审批只读工具 → 接入页复制 MCP URL。

> **发布门禁**：提交安装时服务端会先复查关键配置，再对四个上游各做一次真实
> tools/list 探活。任一失败（典型：扶摇 Key 错误）安装即被拒绝
>（`UPSTREAM_UNREACHABLE`/`kept_unpublished=true`），不会创建管理员、不会发布，
> `/health/ready` 保持 503；修正配置后在同一页面重试即可。

> 主机防火墙/安全组仅放行 `8443/tcp`（或你改的端口）。网关可自行终止 TLS；如必须换 443，直接改 unit 的 `--port 443`，并在 `[Service]` 中增加 `AmbientCapabilities=CAP_NET_BIND_SERVICE` 与 `CapabilityBoundingSet=CAP_NET_BIND_SERVICE`。也可以使用 Nginx/Caddy 反代，由入口终止 TLS。

## 3. 配置项（/etc/fuyao-gateway/gateway.env）

| 变量 | 必填 | 说明 |
| --- | --- | --- |
| PUBLIC_BASE_URL | 是 | 外部 HTTPS 根 URL，无尾斜杠 |
| FUYAO_API_KEY | 二选一 | 扶摇 Key；或留空改用 0600 Key 文件 |
| GOOGLE_CLIENT_ID / SECRET | 是 | Google OAuth 客户端凭据 |
| TRUSTED_GOOGLE_SUB | 否 | 逗号分隔的 Google sub 白名单；留空时，未授权账号在首次 MCP 请求被拒后进入候选审批 |
| GATEWAY_JWT_SIGNING_KEY | 是 | 网关令牌签名密钥，≥32 随机字符 |
| OAUTH_STORAGE_FERNET_KEY | 是 | KV 加密密钥，Fernet 生成 |
| BACKUP_FERNET_KEY | 是 | 备份加密密钥，Fernet 生成 |
| APP_DB_PATH | 建议 | 默认 data/state.sqlite3；生产 `/var/lib/fuyao-gateway/state.sqlite3` |
| TLS_CERT_FILE / TLS_KEY_FILE | 直出 TLS 时必填 | 证书与私钥；使用反代时可留空 |
| UPSTREAM_CALL_TIMEOUT_SECONDS / PROBE_INTERVAL_SECONDS | 否 | 调用超时/探活间隔；`UPSTREAM_CONNECT_TIMEOUT_SECONDS` 当前未实际生效 |
| AUDIT_RETENTION_DAYS | 否 | 仅保存保留天数；当前版本无内置定时清理任务 |
| GATEWAY_SUBJECT_RATE_PER_SEC | 否 | 每个受信 Google 账号的工具调用令牌桶速率（1~50，默认 2；突发容量 = max(2, ⌊2×速率⌋)）。超限本地 429 拒绝，不触达上游；审计 DENIED/GATEWAY_RATE_LIMIT |
| DISK_FREE_MIN_MB | 否 | DB 卷剩余空间低水位（0~100000，默认 200 MiB）。低于阈值开 OPEN 告警并暂停后台配置写（503 DB_READONLY，审计照写）；空间恢复后自动解除。0 关闭 |

生成密钥：

```bash
/opt/fuyao-gateway/.venv/bin/python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
python -c "import secrets; print(secrets.token_urlsafe(48))"   # JWT key
```

开发开关 `ALLOW_DEV_HTTP / ALLOW_MOCK_UPSTREAMS / DEV_MCP_SUBJECT` **严禁**出现在
生产环境文件中。

## 4. 日常巡检

```bash
curl -s https://127.0.0.1:8443/health/live            # 进程
curl -s https://<域名>/health/ready | python -m json.tool
sudo journalctl -u fuyao-gateway --since "-1h" | grep -Ei "error|SAFE_MODE|DEGRADED"
```

后台「仪表盘」看四上游 UP/DEGRADED 与 OPEN 告警、每服务 24h 调用/P95 延迟/失败率、
OAuth 拒绝数与磁盘低水位横幅；「诊断」页跑五阶段链路 8 项
自检（db/配置/TLS 证书/OAuth 元数据与受保护资源/DCR/PKCE 回调/401 门；未配 Google
凭据的环境相关项显示 SKIP）；「审计」页按 trace_id / 服务 / 结果 / 工具公开名 /
账号哈希前缀过滤，并可**脱敏导出 JSON**（服务端 redact，不含 Key/Token，
导出动作本身留 AUDIT_EXPORT 审计）。
路由清单：
`FUYAO_GATEWAY_ENV=... .venv/bin/python scripts/inspect_routes.py`。

## 5. 扶摇 Key 轮换（在线，推荐）

后台「设置 → 密钥轮换」：输入新 Key + 管理员口令复核。系统先对四个上游分别
tools/list 实测；**任一失败即拒绝，旧 Key 保持有效**，审计留 `KEY_ROTATE/ERROR`。
全部成功后原子写入 0600 文件（旧文件备份为 `fuyao_api_key.key.bak`）并热重建
Provider，无需重启。成功审计为 `KEY_ROTATE/OK`。

离线应急（忘记后台口令等）：

```bash
sudo systemctl stop fuyao-gateway
sudo -u fuyao env FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  /opt/fuyao-gateway/.venv/bin/python /opt/fuyao-gateway/scripts/bootstrap_admin.py \
    --import-fuyao-key-file /path/to/new-key.txt
sudo systemctl start fuyao-gateway
```

回滚一次轮换：将数据目录下 `fuyao_api_key.key.bak` 覆盖回 `fuyao_api_key`
（0600），重启；或调用 `SecretStore.rollback_file()`。

## 6. 备份与恢复

备份内容是**整个 SQLite**（含目录、策略、审计、加密后的 OAuth KV），密钥本身
不落库；备份文件再经 BACKUP_FERNET_KEY 密封（0600 `.enc`）。

```bash
export FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env
cd /opt/fuyao-gateway
# 在线备份（不中断服务，sqlite online backup API）
.venv/bin/python scripts/backup_sqlite.py backup
.venv/bin/python scripts/backup_sqlite.py list
.venv/bin/python scripts/backup_sqlite.py verify bak_xxx.enc

# 恢复仅离线执行；CLI 禁止直接覆盖它正在引用的活库路径，
# 因此先恢复到临时文件，停机校验后再替换。
sudo systemctl stop fuyao-gateway
sudo -u fuyao env FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  .venv/bin/python scripts/backup_sqlite.py restore \
    bak_xxx.enc /var/lib/fuyao-gateway/state.restored.sqlite3 --i-stopped-the-gateway
sudo mv /var/lib/fuyao-gateway/state.restored.sqlite3 /var/lib/fuyao-gateway/state.sqlite3
sudo rm -f /var/lib/fuyao-gateway/state.sqlite3-wal /var/lib/fuyao-gateway/state.sqlite3-shm
sudo chown fuyao:fuyao /var/lib/fuyao-gateway/state.sqlite3
sudo systemctl start fuyao-gateway
```

后台「设置 → SQLite 加密备份」可直接**下载密文 `.enc`**（浏览器拿不到明文，
下载动作留审计）或删除旧快照（仅删文件与记录，不影响活库）。

异地保存：把 `.enc` 与 **BACKUP_FERNET_KEY** 分开保管；丢密钥则备份不可解。
建议用 cron/systemd timer 在低峰每日备份，并将 `.enc` 同步到对象存储（拉模式）。

**迁移前自动快照（F18）**：升级后启动时若检测到待应用的 schema 迁移且库中已有
数据，系统会先用本密钥落一份 `created_by=system:pre-migration` 的加密备份再迁移；
未配置 BACKUP_FERNET_KEY 时拒绝迁移并进入 SAFE_MODE——所以生产升级前务必确认该
密钥存在（`backups` 表可查到自动快照记录）。

## 7. 管理员账号恢复

```bash
sudo systemctl stop fuyao-gateway
FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  .venv/bin/python scripts/bootstrap_admin.py --name admin --reset
# 按提示输入新口令（或用 ADMIN_PASSWORD 环境变量）
sudo systemctl start fuyao-gateway
```

## 8. 常见故障

| 现象 | 处置 |
| --- | --- |
| 启动日志 `not published … missing=n` | env 缺关键项；补齐后重启或访问 /admin/setup |
| SAFE_MODE | DB 不可写或加密密钥非法；看 journal、校验 Fernet key |
| 某上游 DOWN 其余 UP（DEGRADED） | 上游侧问题；网关继续服务其余三家；恢复后自动 UP |
| 工具突然不可见 | 上游 schema 变更导致 hash 漂移被冻结；重新同步、重新审批 |
| 429 UPSTREAM_LIMITED 增多 | 上游限流；调小并发或错峰；网关本身只重试一次 |
| MCP 401 无 resource_metadata | 非 HTTPS 或 GOOGLE_* 未配；检查 PUBLIC_BASE_URL 与证书 |
| 忘记管理员口令 | §7 离线重置 |
| 账号锁死 15 分钟 | 同一账号连续 5 次失败触发；等待或用 §7 重置 |
| 登录页提示「失败次数过多，请 15 分钟后再试」（429） | 同一 IP 15 分钟内 10 次失败的 per-IP 限速（独立于账号锁，计数持久化）；等待窗口过期或清理 `login_ip_failures` 表对应行 |
| 后台保存配置返回 503 DB_READONLY | 磁盘剩余低于 DISK_FREE_MIN_MB；清理 DB 卷空间（审计不受影响），下次探测（≤PROBE_INTERVAL_SECONDS）自动解除 |
| 升级后 SAFE_MODE 且日志提示 pre-migration | 存量库有待应用迁移但缺 BACKUP_FERNET_KEY；补齐密钥后重启，系统会先加密快照再迁移 |

## 9. 升级

```bash
cd /opt/fuyao-gateway
sudo -u fuyao env FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  .venv/bin/python scripts/backup_sqlite.py backup   # 先备份
sudo git pull && sudo .venv/bin/pip install .
sudo systemctl restart fuyao-gateway
sudo .venv/bin/python -m pytest tests/ -q     # 可选：在隔离环境回归
```

迁移在启动 lifespan 自动执行（`app/storage/migrations/`，版本表
`schema_migrations`）。

## 10. 真机验收（T-019 / T-020 / T-021）

前置：生产 HTTPS、扶摇真实 Key、Google OAuth 凭据已配置
（`PUBLIC_BASE_URL` / `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` /
`GATEWAY_JWT_SIGNING_KEY`）。

### 10.1 Google Cloud Console（一次性）

1. APIs & Services → OAuth consent screen：User type 选 **External**
   （Internal 仅限 Workspace，Gemini 个人账号不可用）。
2. Publishing status 保持 **Testing** 时，必须把每个使用者 Gmail 加入
   Test users（上限 100，授权约 7 天后过期需重新同意）；多人长期使用点
   **Publish App** 转生产。
3. Credentials → Create Credentials → OAuth client ID → **Web application**，
   Authorized redirect URIs 精确填 `https://<域名>/auth/callback`。
4. 把 Client ID / Secret 写入环境并重启；后台「Gemini 接入」页的六项
   OAuth 自检应全部 PASS。

### 10.2 白名单冷启动（无需预先知道 sub）

方式 A：`TRUSTED_GOOGLE_SUB` 预先配置本人 sub。
方式 B：先发布，让使用者完成一次 Google 登录；其首次 MCP 调用被拒
（AUTH_SUBJECT_DENIED）后，sub 与邮箱自动落入后台「安全与备份 →
Google 授权账号」的**待审批**列表，管理员点「批准」实时生效，用户
重试 `@应用名` 即可，无需重新添加 Custom App 或重新授权。

### 10.3 在 Gemini 添加（默认走 DCR，凭据留空）

1. **T-019 Web**：Chrome 打开 gemini.google.com（个人账号、美国地区、
   英语界面、Keep Activity 已开启、年满 18 岁）→ 左下角 Menu →
   Settings → **Connected Apps → Custom apps → Add a custom app** →
   粘贴 `https://<域名>/mcp` → Next。网关支持 DCR，Gemini 自动发现
   `/.well-known/oauth-protected-resource/mcp` 与 AS 元数据并注册，
   **Advanced features 的 Client ID / Client Secret 保持留空**。
   完成 Google consent（Testing 状态会有未验证提示，Advanced → 继续），
   在对话框 `@应用名` 执行一次标的检索，确认真实行情且后台审计为 OK。
2. **T-020 Android**：同一 Google 账号登录 Android Gemini App，
   Custom App 随账号自动可用，直接 `@应用名` 重复同一查询。
3. **T-021 macOS**：官方未明确 Mac 原生 App 支持 Custom App；若入口
   不存在则以网页版为准（接入页已给出浏览器路径与提示）。

### 10.4 DCR 失败时的手工凭据路径（Advanced features）

仅当 Gemini 明确提示服务器不支持 Dynamic Client Registration 时使用：

1. 在 Gemini 对话框展开 **Advanced features → Show more**，复制其
   展示的重定向 URL（https 完整地址，Gemini 作为 OAuth 客户端的回调）。
2. 后台「Gemini 接入 → 兜底 · 手工凭据」粘贴该 URL（可加备注名）→
   注册客户端，得到一个 `manual_...` 开头的 **Client ID**。
3. 把该 Client ID 粘回 Gemini 的 Client ID 框；**Client Secret 留空**——
   网关只签发公共 Web 客户端（`token_endpoint_auth_method=none`，
   PKCE S256 仍强制），不存在也不应填写密钥。
4. 点 Next 完成授权；手工客户端持久化在加密 KV，重启不丢，可在同一
   面板吊销（吊销后立即无法再发起 authorize）。

断开路径：Gemini Settings → Connected Apps → Disconnect，或
myaccount.google.com/linkedapps 解除第三方授权。

非白名单账号可以完成 Google consent，但首次 MCP `tools/list` / `tools/call` 必须被拒
（AUTH_SUBJECT_DENIED）；审计有 DENIED 行，且该账号以 enabled=0/candidate=1 落库等待审批。

## 11. 卸载

```bash
sudo systemctl disable --now fuyao-gateway
sudo rm /etc/systemd/system/fuyao-gateway.service
sudo rm -rf /opt/fuyao-gateway /etc/fuyao-gateway /var/lib/fuyao-gateway
sudo userdel fuyao
```
