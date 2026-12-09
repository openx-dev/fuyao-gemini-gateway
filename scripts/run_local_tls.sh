#!/usr/bin/env bash
# One-click local run: self-signed TLS + mock Fuyao upstreams + dev subject.
# No Google OAuth credentials or real key are needed; everything stays on
# loopback. DO NOT use this script for production.
#
# Usage:
#   bash scripts/run_local_tls.sh
# Then open https://127.0.0.1:8443/admin/setup (accept the self-signed cert).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PYTHON_BIN="${PYTHON_BIN:-python3}"
PORT="${PORT:-8443}"
MOCK_PORT="${MOCK_PORT:-9100}"

# 1) Python environment
if [[ ! -d ".venv" ]]; then
  "$PYTHON_BIN" -m venv .venv
  .venv/bin/pip install --quiet --upgrade pip
  .venv/bin/pip install --quiet -e .
fi

# 2) Self-signed certificate for loopback TLS
TLS_DIR="$ROOT/data/tls"
CERT="$TLS_DIR/fullchain.pem"
KEY="$TLS_DIR/privkey.pem"
if [[ ! -f "$CERT" || ! -f "$KEY" ]]; then
  mkdir -p "$TLS_DIR"
  openssl req -x509 -newkey rsa:2048 -nodes -days 825 \
    -keyout "$KEY" -out "$CERT" \
    -subj "/CN=127.0.0.1" \
    -addext "subjectAltName=IP:127.0.0.1,DNS:localhost" >/dev/null 2>&1
  chmod 600 "$KEY"
  echo "[run_local] generated self-signed cert: $CERT"
fi

# 3) Local-only .env (never overwrites an existing configuration)
ENV_FILE="$ROOT/.env"
if [[ ! -f "$ENV_FILE" ]]; then
  FERNET1="$(.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  FERNET2="$(.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())')"
  JWTK="$(.venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(48))')"
  umask 077
  cat > "$ENV_FILE" <<EOF
PUBLIC_BASE_URL=https://127.0.0.1:${PORT}
APP_DB_PATH=$ROOT/data/state.sqlite3
TLS_CERT_FILE=$CERT
TLS_KEY_FILE=$KEY
FUYAO_API_KEY=mock-key
GATEWAY_JWT_SIGNING_KEY=$JWTK
OAUTH_STORAGE_FERNET_KEY=$FERNET1
BACKUP_FERNET_KEY=$FERNET2
TRUSTED_GOOGLE_SUB=sub-local-dev
ALLOW_DEV_HTTP=1
ALLOW_MOCK_UPSTREAMS=1
MOCK_UPSTREAM_BASE=http://127.0.0.1:${MOCK_PORT}
DEV_MCP_SUBJECT=1
EOF
  echo "[run_local] wrote local dev env: $ENV_FILE"
fi

# 4) Start mock upstreams, guaranteed cleanup on exit
MOCK_PID=""
cleanup() {
  [[ -n "$MOCK_PID" ]] && kill "$MOCK_PID" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

MOCK_REQUIRE_KEY=mock-key MOCK_PORT="$MOCK_PORT" \
  .venv/bin/python -m scripts.mock_upstream >/dev/null 2>&1 &
MOCK_PID=$!

# Wait briefly for the mock to accept connections
for _ in $(seq 1 50); do
  if curl -sk -o /dev/null "http://127.0.0.1:${MOCK_PORT}/_saw/a_share" 2>/dev/null; then
    break
  fi
  sleep 0.1
done

echo "[run_local] gateway:  https://127.0.0.1:${PORT}/admin/setup"
echo "[run_local] mcp:      https://127.0.0.1:${PORT}/mcp"
echo "[run_local] health:   https://127.0.0.1:${PORT}/health/ready"

# 5) Run the gateway in the foreground (single worker)
FUYAO_GATEWAY_ENV="$ENV_FILE" exec .venv/bin/python scripts/serve.py \
  --host 127.0.0.1 --port "$PORT"
