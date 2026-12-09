"""F18: an existing database is sealed to an encrypted backup before migrations.

Applying pending migrations to a database that already holds data requires
BACKUP_FERNET_KEY: the gateway takes an encrypted snapshot first, and refuses
to boot to SAFE_MODE rather than migrating without a rollback point. The
fixture simulates a v002 database facing the pending 003 migration.
"""

from __future__ import annotations

import asyncio
import sqlite3

from app.storage.db import Database
from tests.support import GatewayHarness, make_settings


async def _prepare_v002_database(path) -> None:
    """Fully migrate, then roll the bookkeeping back so 003 is pending."""
    db = Database(path)
    await db.connect()
    try:
        await db.migrate()
        await db.execute("DROP TABLE IF EXISTS login_ip_failures")
        await db.execute("DELETE FROM schema_migrations WHERE version=3")
        await db.execute(
            "INSERT INTO app_settings(key,value_json,updated_at) "
            "VALUES('legacy_marker','\"pre-migration\"','2026-09-01T00:00:00+00:00')"
        )
    finally:
        await db.close()


def _open(path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    return conn


def test_pending_detection_on_brand_new_database(tmp_path):
    db = Database(tmp_path / "fresh" / "state.sqlite3")

    async def run():
        await db.connect()
        try:
            assert await db.has_existing_data() is False
            pending = await db.pending_migration_versions()
            assert 1 in pending and 3 in pending
        finally:
            await db.close()

    asyncio.run(run())


def test_boot_refuses_migration_without_backup_key(tmp_path, mock_base):
    db_path = tmp_path / "data" / "state.sqlite3"
    asyncio.run(_prepare_v002_database(db_path))
    settings = make_settings(tmp_path, mock_base, backup_fernet_key="")
    h = GatewayHarness(settings)
    try:
        assert h.svc.state == "SAFE_MODE"
        conn = _open(db_path)
        try:
            # 003 was never applied: the IP throttle table is still missing.
            names = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        finally:
            conn.close()
        assert "login_ip_failures" not in names
        assert 3 not in applied
        assert not settings.backup_dir.exists() or not list(settings.backup_dir.iterdir())
    finally:
        h.close()


def test_boot_takes_encrypted_snapshot_before_migrating(tmp_path, mock_base):
    db_path = tmp_path / "data" / "state.sqlite3"
    asyncio.run(_prepare_v002_database(db_path))
    settings = make_settings(tmp_path, mock_base)
    h = GatewayHarness(settings)
    try:
        conn = _open(db_path)
        try:
            backups = conn.execute(
                "SELECT filename FROM backups WHERE created_by='system:pre-migration' "
                "AND encrypted=1"
            ).fetchall()
            applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
            legacy = conn.execute(
                "SELECT value_json FROM app_settings WHERE key='legacy_marker'"
            ).fetchone()
            names = {
                r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
        finally:
            conn.close()
        assert len(backups) == 1
        assert 3 in applied
        assert "login_ip_failures" in names
        assert legacy is not None and legacy[0] == '"pre-migration"'
        assert (settings.backup_dir / backups[0][0]).is_file()
    finally:
        h.close()
