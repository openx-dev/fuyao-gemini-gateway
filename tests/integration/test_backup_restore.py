"""T-017: encrypted online backup, integrity verification, offline restore.

The admin surface may create/read backups but can never overwrite the live
database. Restore is an offline SOP executed against the sealed file; the
restored database must pass integrity_check and contain the same committed
state. A backup sealed by another key must fail verification.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from cryptography.fernet import Fernet

from app.storage.backup import BackupManager

pytestmark = pytest.mark.t("T-017")

SQLITE_HEADER = b"SQLite format 3\x00"


def _live_counts(db_path: str) -> dict:
    conn = sqlite3.connect(db_path)
    try:
        return {
            "tools": conn.execute("SELECT COUNT(*) FROM discovered_tools").fetchone()[0],
            "policies_enabled": conn.execute(
                "SELECT COUNT(*) FROM tool_policy WHERE enabled=1"
            ).fetchone()[0],
            "migrations": conn.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0],
        }
    finally:
        conn.close()


def test_backup_create_verify_restore_and_wrong_key_rejected(harness, tmp_path):
    h = harness
    # Two approved policies give us committed, restorable state to compare.
    h.approve("meta_get_meta_tickers_search")
    h.approve("a_share_get_a_share_prices_snapshot")
    live_before = _live_counts(h.settings.app_db_path)
    assert live_before["tools"] == 14 and live_before["policies_enabled"] == 2

    # 1) online encrypted backup via the admin API (consistent WAL snapshot)
    r = h.client.post("/admin/api/backups/create", headers=h.headers)
    assert r.status_code == 200, r.text
    created = r.json()["data"]
    assert created["verified"] is True
    filename = created["filename"]
    assert filename.endswith(".enc")

    enc_path = Path(h.settings.backup_dir) / filename
    token = enc_path.read_bytes()
    mode = enc_path.stat().st_mode & 0o777
    assert mode == 0o600
    # The on-disk artifact is a Fernet envelope, never a plaintext database.
    assert not token.startswith(SQLITE_HEADER)
    assert b"discovered_tools" not in token[:200]

    # 2) it is listed with recorded digest and verification flags
    listing = h.client.get("/admin/api/backups").json()["data"]["items"]
    record = next(b for b in listing if b["filename"] == filename)
    assert record["encrypted"] == 1 and record["verified"] == 1
    assert record["sha256"] == created["sha256"]

    # 3) read-only verification succeeds against the recorded snapshot
    mgr = BackupManager(h.svc.db, h.settings.backup_dir, h.svc.fernet_backup)
    ok, reason = mgr.verify_file(enc_path)
    assert ok, reason

    # 4) offline restore SOP into a brand-new path reproduces committed state
    dest = tmp_path / "restore" / "state.sqlite3"
    result = mgr.restore_offline(filename, dest)
    restored = sqlite3.connect(str(dest))
    try:
        assert restored.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert _live_counts(str(dest)) == live_before
    finally:
        restored.close()
    assert result["bytes"] > 0

    # 5) a backup sealed by another Fernet key is rejected, not half-restored
    alien = tmp_path / "alien.enc"
    alien.write_bytes(Fernet(Fernet.generate_key()).encrypt(b"not the real backup"))
    ok2, reason2 = mgr.verify_file(alien)
    assert ok2 is False and reason2

    # 6) the live database path is never the restore destination from the UI:
    #    restore_offline only writes the caller-supplied path; live DB intact
    assert _live_counts(h.settings.app_db_path) == live_before
