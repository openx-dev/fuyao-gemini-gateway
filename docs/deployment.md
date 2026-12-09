# 部署指南

本文覆盖四种场景：本地 mock 体验、systemd 直出 TLS、宝塔 Python 项目管理器 + Nginx 反代、以及升级/卸载。生产环境不要启用任何 `ALLOW_DEV_*` 或 `DEV_MCP_SUBJECT` 开关。

## 1. 系统要求

| 项目 | 要求 |
| --- | --- |
| 操作系统 | Linux 2.6.32+；macOS 仅建议本地开发 |
| Python | 3.12 或更高版本 |
| 内存 | 建议 1 GiB 以上 |
| 磁盘 | 建议至少 1 GiB 可用；数据库与备份目录需可写 |
| 网络 | 出站 HTTPS；入站仅开放管理页面所需端口 |
| 域名 | 生产必须使用公网可信 HTTPS 域名 |
| 凭据 | 扶摇 API Key、Google OAuth Web Client ID/Secret |

不需要 Redis、PostgreSQL、消息队列或 Docker。若使用 Nginx/Caddy/宝塔反代，TLS 由入口终止，网关仍以单 worker 运行。

## 2. 本地 Mock 体验

```bash
git clone <your-repo-url>
cd fuyao-gemini-gateway
PYTHON_BIN=python3.12 bash scripts/run_local_tls.sh
```

脚本会：

1. 创建 `.venv` 并安装项目；
2. 在 `data/tls/` 生成自签证书；
3. 仅在 `.env` 不存在时生成本地开发配置；
4. 启动四个 mock 上游；
5. 在前台启动网关。

访问：

- 初始化：<https://127.0.0.1:8443/admin/setup>
- MCP：`https://127.0.0.1:8443/mcp`
- 就绪检查：<https://127.0.0.1:8443/health/ready>

按 `Ctrl+C` 停止，mock 进程会由 trap 清理。本地配置和运行数据位于 `.env` 与 `data/`，均被 `.gitignore` 排除。

## 3. Google Cloud OAuth 配置

1. 打开 [Google Cloud Console](https://console.cloud.google.com/)，创建或选择一个项目。
2. 打开 [Google Auth Platform](https://console.cloud.google.com/auth/overview)，User type 选择 **External**，填写应用名称、支持邮箱和开发者联系邮箱。
3. 在 **Audience / Test users** 中加入需要接入的 Gmail。Testing 状态下只有测试用户可登录；长期开放可点击 **Publish App**。
4. 打开 [Credentials](https://console.cloud.google.com/apis/credentials)，创建 **OAuth client ID → Web application**。
5. 在 **Authorized redirect URIs** 精确添加：

```text
https://<你的域名>/auth/callback
```

6. 将 Client ID 与 Client Secret 写入私有环境文件。Google Auth Platform 的 Branding 页可上传项目 Logo。

OAuth 客户端注册本身不收费，也不需要启用付费 API。不要启用不必要的敏感 scope；本项目只使用 `openid` 与 `userinfo.email`。

## 4. systemd 直出 TLS

### 4.1 创建账号与目录

```bash
sudo useradd -r -s /usr/sbin/nologin -d /var/lib/fuyao-gateway fuyao
sudo install -d -o fuyao -g fuyao -m 750 /var/lib/fuyao-gateway
sudo install -d -o fuyao -g fuyao -m 750 /var/lib/fuyao-gateway/backups
sudo install -d -o root -g fuyao -m 750 /etc/fuyao-gateway
sudo install -d -o root -g fuyao -m 750 /etc/fuyao-gateway/tls
```

### 4.2 安装源码与依赖

```bash
sudo cp -r . /opt/fuyao-gateway
sudo chown -R root:root /opt/fuyao-gateway
cd /opt/fuyao-gateway
sudo python3.12 -m venv .venv
sudo .venv/bin/pip install --upgrade pip
sudo .venv/bin/pip install .
```

### 4.3 配置环境与证书

```bash
sudo cp deploy/env.sample /etc/fuyao-gateway/gateway.env
sudo chmod 600 /etc/fuyao-gateway/gateway.env
sudo vi /etc/fuyao-gateway/gateway.env
```

至少配置：

- `PUBLIC_BASE_URL=https://<你的域名>`
- `FUYAO_API_KEY`
- `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET`
- `GATEWAY_JWT_SIGNING_KEY`
- `OAUTH_STORAGE_FERNET_KEY` / `BACKUP_FERNET_KEY`
- `APP_DB_PATH=/var/lib/fuyao-gateway/state.sqlite3`
- `TLS_CERT_FILE` / `TLS_KEY_FILE`

`TRUSTED_GOOGLE_SUB` 可留空；未授权账号在首次 MCP 请求被拒后进入候选审批流程。密钥生成方法见 [配置参考](configuration.md)。

放置证书：

```bash
sudo cp fullchain.pem /etc/fuyao-gateway/tls/fullchain.pem
sudo cp privkey.pem /etc/fuyao-gateway/tls/privkey.pem
sudo chown root:fuyao /etc/fuyao-gateway/tls/*.pem
sudo chmod 640 /etc/fuyao-gateway/tls/*.pem
```

### 4.4 启动

```bash
sudo cp deploy/fuyao-gateway.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fuyao-gateway
sudo journalctl -u fuyao-gateway -f
```

默认监听 `0.0.0.0:8443`。防火墙/安全组只放行 `8443/tcp`。如需改为 443，可修改 unit 的 `--port 443`，并在 `[Service]` 中增加 `AmbientCapabilities=CAP_NET_BIND_SERVICE` 与 `CapabilityBoundingSet=CAP_NET_BIND_SERVICE`；也可以保留 8443，由 Nginx/Caddy 反代并终止 TLS。

### 4.5 初始化

打开 `https://<你的域名>/admin/setup`：

1. 确认四个上游探活均为 UP；
2. 创建管理员（口令至少 10 位）；
3. 同步目录；
4. 在「工具」页审批只读工具；
5. 在「连接指南」复制 MCP URL。

发布门禁会重新检查关键配置和四个上游。任一上游失败时不会创建管理员或发布，`/health/ready` 保持 503。

## 5. 宝塔 Python 项目管理器 + Nginx 反代

适合已使用宝塔、希望由面板管理进程和证书的部署方式。

### 5.1 上传源码

在宝塔「Python 项目」中添加 Python 项目：

- 项目路径：`/www/wwwroot/fuyao-gateway`
- Python 版本：3.12
- 启动方式：命令行 / `scripts/serve.py`
- 启动参数：`--host 127.0.0.1 --port 18501`
- 模块/框架：其他
- 安装方式：项目目录中的 `pyproject.toml` 或 `requirements.lock`

如果面板需要完整启动命令，使用：

```bash
/www/server/pyporject_evn/<项目环境>/bin/python -u /www/wwwroot/fuyao-gateway/scripts/serve.py --host 127.0.0.1 --port 18501
```

注意：命令行启动方式不会自动补齐 Python 解释器路径，必须使用虚拟环境内的完整路径。

### 5.2 配置环境变量

在项目环境变量或私有 `.env` 中配置：

```dotenv
PUBLIC_BASE_URL=https://finance.example.com
FUYAO_API_KEY=...
GOOGLE_CLIENT_ID=...
GOOGLE_CLIENT_SECRET=...
TRUSTED_GOOGLE_SUB=
GATEWAY_JWT_SIGNING_KEY=...
OAUTH_STORAGE_FERNET_KEY=...
BACKUP_FERNET_KEY=...
APP_DB_PATH=/www/wwwroot/fuyao-gateway/data/state.sqlite3
TLS_CERT_FILE=
TLS_KEY_FILE=
```

反代模式下 TLS 由 Nginx 终止，`TLS_CERT_FILE` / `TLS_KEY_FILE` 留空即可。`ALLOW_DEV_HTTP` 不要开启；网关会记录一条“未配置 TLS、仅适合作可信内网后端”的警告，这是预期行为。

修改环境变量后必须重启 Python 项目。

### 5.3 绑定域名与反向代理

1. 在项目中绑定 `finance.example.com`；
2. 为该域名申请 Let's Encrypt 证书；
3. 配置反向代理到 `http://127.0.0.1:18501`；
4. 开启 HTTP → HTTPS 跳转。

### 5.4 避免 ACME 规则遮蔽 OAuth 元数据

宝塔申请证书时常自动添加：

```nginx
# 目录以宝塔面板实际显示为准；java_node_ssl 只是常见示例。
location /.well-known/ {
    root /www/wwwroot/java_node_ssl;
}
```

这会遮蔽网关的 OAuth 元数据，导致 Gemini 报“不支持此 MCP 服务器使用的身份验证方法”。在站点 Nginx 配置中增加更长前缀的反代 location：

```nginx
location ^~ /.well-known/oauth-protected-resource {
    proxy_pass http://127.0.0.1:18501;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}

location ^~ /.well-known/oauth-authorization-server {
    proxy_pass http://127.0.0.1:18501;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
}
```

保存后执行 `nginx -t && nginx -s reload`。验证：

```bash
curl -i https://finance.example.com/.well-known/oauth-protected-resource/mcp
curl -i https://finance.example.com/.well-known/oauth-authorization-server
curl -i https://finance.example.com/mcp
```

前两个应返回 `200 application/json`；未认证的 `/mcp` 应返回 401，并带标准 `WWW-Authenticate` 头。

## 6. 其他反向代理

如果使用 Caddy，核心配置如下：

```caddy
finance.example.com {
    reverse_proxy 127.0.0.1:18501
}
```

Caddy 默认不会拦截 `/.well-known/oauth-*`。使用 Nginx 时务必保留第 5.4 节的两条 location。

## 7. 升级

```bash
cd /opt/fuyao-gateway
sudo -u fuyao env FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \
  .venv/bin/python scripts/backup_sqlite.py backup
sudo git pull
sudo .venv/bin/pip install .
sudo systemctl restart fuyao-gateway
sudo .venv/bin/python -m pytest tests/ -q
```

升级后检查：

```bash
curl -fsS https://finance.example.com/health/live
curl -fsS https://finance.example.com/health/ready
sudo journalctl -u fuyao-gateway --since "10 minutes ago"
```

存量数据库存在待应用迁移时，启动流程会先创建 `system:pre-migration` 加密快照；缺少 `BACKUP_FERNET_KEY` 会拒绝迁移并进入 SAFE_MODE。

## 8. 备份、恢复与卸载

备份恢复、管理员口令重置、密钥轮换与故障处置见 [运维手册](runbook.md)。

卸载 systemd 部署：

```bash
sudo systemctl disable --now fuyao-gateway
sudo rm /etc/systemd/system/fuyao-gateway.service
sudo rm -rf /opt/fuyao-gateway /etc/fuyao-gateway /var/lib/fuyao-gateway
sudo userdel fuyao
```

卸载前务必备份数据库、`BACKUP_FERNET_KEY` 和需要保留的审计数据。
