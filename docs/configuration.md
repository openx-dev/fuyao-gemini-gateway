# 配置参考

## 1. 配置加载顺序

`Settings` 使用 pydantic-settings 加载配置，优先级为：

1. 进程环境变量；
2. 一个环境文件：优先读取 `FUYAO_GATEWAY_ENV` 指定的文件；未设置该变量时，才回退到项目根目录 `.env`。

这两个来源不会叠加成三层配置。生产环境建议把配置放在仓库之外，例如：

```bash
export FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env
chmod 600 /etc/fuyao-gateway/gateway.env
```

环境变量名称不区分大小写。不要在仓库内提交真实 `.env`。

## 2. 必填配置

| 变量 | 说明 | 示例 |
| --- | --- | --- |
| `PUBLIC_BASE_URL` | Gemini/Google 访问的外部 HTTPS 根 URL，不能有尾斜杠 | `https://finance.example.com` |
| `FUYAO_API_KEY` | 扶摇上游 API Key；也可留空并使用 DB 同目录的 0600 Key 文件 | `sk-...` |
| `GOOGLE_CLIENT_ID` | Google Cloud OAuth Web application Client ID | `123...apps.googleusercontent.com` |
| `GOOGLE_CLIENT_SECRET` | 对应 OAuth Client Secret | `GOCSPX-...` |
| `GATEWAY_JWT_SIGNING_KEY` | 网关访问令牌签名密钥，建议至少 32 个随机字符 | `secrets.token_urlsafe(48)` |
| `OAUTH_STORAGE_FERNET_KEY` | OAuth client/token KV 加密密钥 | `Fernet.generate_key()` |
| `BACKUP_FERNET_KEY` | SQLite 加密备份密钥 | `Fernet.generate_key()` |

生产环境缺少 Public URL、扶摇 Key、Google Client ID/Secret 或三类加密密钥时会进入 SAFE/setup 模式。

`TRUSTED_GOOGLE_SUB` **不是生产必填项**。留空时，完成 Google 登录的账号可以继续 OAuth 授权；在其首次调用 MCP `tools/list` 或 `tools/call` 被白名单拒绝后，网关把该账号记录为候选，由管理员在后台批准。

## 3. Google 白名单

```dotenv
TRUSTED_GOOGLE_SUB=sub-one,sub-two,sub-three
```

- 多个 `sub` 使用英文逗号分隔；
- 信任锚是 Google `sub`，不是邮箱；
- 后台批准/停用会实时生效，不需要重启；
- 新账号首次调用被拒后自动进入候选列表；
- 已批准账号不应再被候选记录覆盖或降级。

## 4. 存储与 TLS

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `APP_DB_PATH` | 项目根目录 `data/state.sqlite3` | SQLite 主库路径；生产建议 `/var/lib/fuyao-gateway/state.sqlite3` |
| `TLS_CERT_FILE` | 空 | 网关直接终止 TLS 时的证书链 |
| `TLS_KEY_FILE` | 空 | 对应私钥；权限建议 0640 |

`ADMIN_PUBLIC_ORIGIN` 在当前版本中没有实际用途，示例配置不再提供；管理后台统一使用 `PUBLIC_BASE_URL`。

派生路径：

- 扶摇 Key 文件：`<APP_DB_PATH 所在目录>/fuyao_api_key`
- 加密备份：`<APP_DB_PATH 所在目录>/backups/`
- 数据库 WAL/SHM：与 SQLite 主库同目录

反代部署时 `TLS_CERT_FILE` / `TLS_KEY_FILE` 可以留空，但 `PUBLIC_BASE_URL` 仍必须是外部 HTTPS 地址。

## 5. 并发、超时与限流

| 变量 | 默认值 | 范围 | 说明 |
| --- | --- | --- | --- |
| `UPSTREAM_MAX_CONCURRENCY` | 4 | 1–64 | 全局上游并发上限 |
| `UPSTREAM_PER_TOOL_CONCURRENCY` | 2 | 1–16 | 单工具并发上限 |
| `UPSTREAM_CALL_TIMEOUT_SECONDS` | 12 | >0–60 | 单次上游调用超时 |
| `UPSTREAM_CONNECT_TIMEOUT_SECONDS` | 5 | >0–30 | 保留字段；当前版本尚未接入实际连接超时，修改不会改变上游连接行为 |
| `GATEWAY_SUBJECT_RATE_PER_SEC` | 2 | >0–50 | 每个受信 Google 账号的令牌桶速率；突发容量约为 2 倍 |
| `PROBE_INTERVAL_SECONDS` | 300 | 30–86400 | 健康探活间隔 |
| `DISK_FREE_MIN_MB` | 200 | 0–100000 | DB 卷低水位阈值；低于阈值暂停非审计写 API |

超过账号级限流会返回 `GATEWAY_RATE_LIMIT`，不会触达上游。磁盘低水位返回 `DB_READONLY`，审计写入仍可继续。

## 6. 日志与审计

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `LOG_LEVEL` | `INFO` | Python 日志级别 |
| `AUDIT_RETENTION_DAYS` | 90 | 审计保留天数，1–3650；当前版本仅保存该值，没有内置定时清理任务 |

审计参数只保留白名单摘要与 SHA256，不保存原始 Key、Token、Authorization、Cookie 或完整敏感参数。需要清理历史审计时，应由运维按保留策略自行执行 SQL 或外部定时任务，并先完成备份。

## 7. 启动器参数

`scripts/serve.py` 还读取两个环境变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `GATEWAY_HOST` | `0.0.0.0` | 监听地址；宝塔反代建议 `127.0.0.1` |
| `GATEWAY_PORT` | `8443` | 监听端口 |

也可以使用命令行参数覆盖：

```bash
.venv/bin/python scripts/serve.py --host 127.0.0.1 --port 18501
```

## 8. 生成密钥

```bash
# JWT 签名密钥
python -c "import secrets; print(secrets.token_urlsafe(48))"

# OAuth KV Fernet 密钥
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"

# 备份 Fernet 密钥（必须单独生成）
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

三个值必须稳定保存。更换 `OAUTH_STORAGE_FERNET_KEY` 会导致既有 OAuth KV 无法解密；更换 `BACKUP_FERNET_KEY` 会导致既有备份无法恢复。

## 9. 开发开关

| 变量 | 默认值 | 作用 |
| --- | --- | --- |
| `ALLOW_DEV_HTTP` | `0` | 允许 loopback HTTP/自签 TLS 开发模式 |
| `ALLOW_MOCK_UPSTREAMS` | `0` | 允许上游指向 loopback mock |
| `MOCK_UPSTREAM_BASE` | `http://127.0.0.1:9100` | mock 上游根地址 |
| `DEV_MCP_SUBJECT` | `0` | 用首个受信 sub 直通 MCP，仅用于本地测试 |

这些开关必须同时满足 loopback/开发条件，且严禁出现在生产环境。

## 10. 配置排障

```bash
# 查看当前生效配置中的缺失项（不要打印真实密钥）
FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  .venv/bin/python -c "from app.config import get_settings; print(get_settings().missing_critical_config())"

# 校验 Fernet 与 JWT 材料格式
FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  .venv/bin/python -c "from app.config import get_settings; from app.startup import validate_keys; print(validate_keys(get_settings()))"
```

如果修改后行为未变化，先确认服务已重启，并检查是否被进程环境变量覆盖。
