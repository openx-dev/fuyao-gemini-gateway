-- F17: per-IP admin login failure throttling. Key bans persist in SQLite so a
-- gateway restart never clears an active brute-force lockout (AT-F17-02).
CREATE TABLE IF NOT EXISTS login_ip_failures (
    ip           TEXT PRIMARY KEY,
    fail_count   INTEGER NOT NULL DEFAULT 0,
    first_at     TEXT NOT NULL,
    last_at      TEXT NOT NULL
);
