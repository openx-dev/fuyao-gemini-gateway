-- Fuyao Gemini Gateway - initial schema (design section 7).
-- All timestamps are UTC ISO8601+00:00. Write transactions use BEGIN IMMEDIATE.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA busy_timeout = 5000;

CREATE TABLE IF NOT EXISTS schema_migrations (
  version INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_accounts (
  id TEXT PRIMARY KEY,
  login_name TEXT NOT NULL UNIQUE,
  password_hash TEXT NOT NULL,
  is_active INTEGER NOT NULL DEFAULT 1,
  failed_attempts INTEGER NOT NULL DEFAULT 0,
  locked_until TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS admin_sessions (
  id_hash TEXT PRIMARY KEY,
  admin_id TEXT NOT NULL REFERENCES admin_accounts(id),
  csrf_secret_hash TEXT NOT NULL,
  created_at TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS upstream_servers (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  url TEXT NOT NULL UNIQUE,
  enabled INTEGER NOT NULL DEFAULT 1,
  health_state TEXT NOT NULL DEFAULT 'UNKNOWN',
  last_probe_at TEXT,
  last_success_at TEXT,
  last_latency_ms INTEGER,
  last_error_code TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discovered_tools (
  tool_id TEXT PRIMARY KEY,
  upstream_id TEXT NOT NULL REFERENCES upstream_servers(id),
  original_name TEXT NOT NULL,
  public_name TEXT NOT NULL UNIQUE,
  description TEXT,
  input_schema_json TEXT NOT NULL,
  input_schema_sha256 TEXT NOT NULL,
  risk_level TEXT NOT NULL DEFAULT 'REVIEW',
  lifecycle_state TEXT NOT NULL DEFAULT 'DISCOVERED',
  first_seen_at TEXT NOT NULL,
  last_seen_at TEXT NOT NULL,
  UNIQUE(upstream_id, original_name)
);

CREATE TABLE IF NOT EXISTS tool_policy (
  tool_id TEXT PRIMARY KEY REFERENCES discovered_tools(tool_id),
  enabled INTEGER NOT NULL DEFAULT 0,
  approved_schema_sha256 TEXT,
  approved_by TEXT,
  approved_at TEXT,
  reason TEXT,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS policy_revisions (
  revision_id TEXT PRIMARY KEY,
  revision_no INTEGER NOT NULL UNIQUE,
  policy_json TEXT NOT NULL,
  policy_sha256 TEXT NOT NULL,
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS oauth_authorized_subjects (
  google_sub TEXT PRIMARY KEY,
  display_email TEXT,
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_kv (
  namespace TEXT NOT NULL,
  key_hash TEXT NOT NULL,
  encrypted_value BLOB NOT NULL,
  expires_at TEXT,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(namespace, key_hash)
);
CREATE INDEX IF NOT EXISTS idx_auth_kv_expiry ON auth_kv(expires_at);

CREATE TABLE IF NOT EXISTS audit_events (
  id TEXT PRIMARY KEY,
  trace_id TEXT NOT NULL,
  event_type TEXT NOT NULL,
  actor_hash TEXT,
  service_id TEXT,
  tool_id TEXT,
  outcome TEXT NOT NULL,
  http_status INTEGER,
  upstream_code TEXT,
  upstream_request_id TEXT,
  elapsed_ms INTEGER,
  safe_args_digest TEXT,
  policy_revision_no INTEGER,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_trace ON audit_events(trace_id);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_events(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_tool_time ON audit_events(tool_id, created_at);

CREATE TABLE IF NOT EXISTS sync_runs (
  id TEXT PRIMARY KEY,
  triggered_by TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  result TEXT NOT NULL,
  added_count INTEGER NOT NULL DEFAULT 0,
  changed_count INTEGER NOT NULL DEFAULT 0,
  removed_count INTEGER NOT NULL DEFAULT 0,
  diagnostics_json TEXT
);

CREATE TABLE IF NOT EXISTS backups (
  id TEXT PRIMARY KEY,
  filename TEXT NOT NULL,
  sha256 TEXT NOT NULL,
  encrypted INTEGER NOT NULL DEFAULT 1,
  verified INTEGER NOT NULL DEFAULT 0,
  size_bytes INTEGER NOT NULL DEFAULT 0,
  created_by TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_events (
  id TEXT PRIMARY KEY,
  alert_type TEXT NOT NULL,
  severity TEXT NOT NULL,
  target_id TEXT,
  status TEXT NOT NULL DEFAULT 'OPEN',
  summary TEXT NOT NULL,
  created_at TEXT NOT NULL,
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_alert_status ON alert_events(status);

-- Gateway runtime flags (setup completion, published policy flag).
INSERT INTO app_settings(key, value_json, updated_at)
VALUES ('setup_complete', 'false', CURRENT_TIMESTAMP)
ON CONFLICT(key) DO NOTHING;
