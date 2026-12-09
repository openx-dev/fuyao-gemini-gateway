"""SQLite connection factory, migration runner and small DAO helpers.

Single file, WAL, foreign keys ON, busy_timeout=5000. One writer connection and
independent read connections; the deployment is strictly one worker.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import aiosqlite

from ..observability.timeutil import utcnow_iso

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"


def _connect(path: str | Path) -> aiosqlite.Connection:
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn  # type: ignore[return-value]


class Database:
    """Thin async wrapper owning one writer and lazily created readers."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._writer: aiosqlite.Connection | None = None
        # Serialize all multi-statement write transactions on the single writer.
        self._write_lock = asyncio.Lock()

    async def connect(self) -> None:
        # isolation_level=None -> explicit transaction control (BEGIN IMMEDIATE)
        # and true autocommit for single statements, avoiding nested-tx errors.
        self._writer = await aiosqlite.connect(str(self.path), isolation_level=None)
        self._writer.row_factory = sqlite3.Row
        await self._writer.execute("PRAGMA journal_mode=WAL")
        await self._writer.execute("PRAGMA foreign_keys=ON")
        await self._writer.execute("PRAGMA busy_timeout=5000")
        await self._writer.execute("PRAGMA synchronous=NORMAL")

    async def close(self) -> None:
        if self._writer is not None:
            await self._writer.close()
            self._writer = None

    # ---- migrations -------------------------------------------------------
    async def _ensure_migrations_table(self) -> None:
        assert self._writer is not None
        await self._writer.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations("
            "version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)"
        )
        await self._writer.commit()

    async def pending_migration_versions(self) -> list[int]:
        """Versions on disk not yet applied (does not apply anything)."""
        await self._ensure_migrations_table()
        applied = await self.fetch_all("SELECT version FROM schema_migrations")
        done = {r["version"] for r in applied}
        return [
            int(f.name.split("_", 1)[0])
            for f in sorted(MIGRATIONS_DIR.glob("*.sql"))
            if int(f.name.split("_", 1)[0]) not in done
        ]

    async def has_existing_data(self) -> bool:
        """True when the DB already holds application tables (skip backups on
        a brand-new database)."""
        row = await self.fetch_one(
            "SELECT COUNT(*) AS c FROM sqlite_master WHERE type='table' "
            "AND name NOT LIKE 'sqlite_%' AND name!='schema_migrations'"
        )
        return bool(row and int(row["c"]) > 0)

    async def migrate(self) -> list[int]:
        assert self._writer is not None
        await self._ensure_migrations_table()
        applied = await self.fetch_all("SELECT version FROM schema_migrations")
        done = {r["version"] for r in applied}
        newly: list[int] = []
        files = sorted(MIGRATIONS_DIR.glob("*.sql"))
        for f in files:
            version = int(f.name.split("_", 1)[0])
            if version in done:
                continue
            sql = f.read_text(encoding="utf-8")
            # strip the PRAGMA lines that cannot run inside a transaction
            stmts = [
                s.strip()
                for s in sql.split(";")
                if s.strip() and not s.strip().upper().startswith("PRAGMA")
            ]
            try:
                await self._writer.execute("BEGIN IMMEDIATE")
                for stmt in stmts:
                    if stmt:
                        await self._writer.execute(stmt)
                await self._writer.execute(
                    "INSERT INTO schema_migrations(version,name,applied_at) VALUES(?,?,?)",
                    (version, f.name, utcnow_iso()),
                )
                await self._writer.commit()
                newly.append(version)
            except Exception:
                await self._writer.rollback()
                raise
        return newly

    async def current_version(self) -> int:
        rows = await self.fetch_all("SELECT MAX(version) AS v FROM schema_migrations")
        return int(rows[0]["v"] or 0) if rows else 0

    # ---- low level --------------------------------------------------------
    @asynccontextmanager
    async def write_tx(self) -> AsyncIterator[aiosqlite.Connection]:
        """Serialize writers with an asyncio lock + BEGIN IMMEDIATE."""
        assert self._writer is not None
        conn = self._writer
        async with self._write_lock:
            await conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
                await conn.commit()
            except Exception:
                await conn.rollback()
                raise

    async def execute(self, sql: str, params: tuple = ()) -> int:
        assert self._writer is not None
        async with self._write_lock:
            cur = await self._writer.execute(sql, params)
            return cur.rowcount

    async def fetch_one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        assert self._writer is not None
        async with self._writer.execute(sql, params) as cur:
            return await cur.fetchone()

    async def fetch_all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        assert self._writer is not None
        async with self._writer.execute(sql, params) as cur:
            return list(await cur.fetchall())

    @asynccontextmanager
    async def read_conn(self) -> AsyncIterator[sqlite3.Connection]:
        """Independent read connection (snapshot/WAL allows concurrent reads)."""
        conn = _connect(self.path)
        try:
            conn.execute("PRAGMA query_only=ON")
            yield conn
        finally:
            conn.close()

    async def is_writable(self) -> bool:
        try:
            await self.fetch_one("SELECT 1")
            return True
        except sqlite3.Error:
            return False


def new_id(prefix: str = "") -> str:
    return f"{prefix}{uuid.uuid4().hex}" if prefix else uuid.uuid4().hex


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
