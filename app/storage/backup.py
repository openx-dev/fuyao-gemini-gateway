"""Online SQLite backup, Fernet sealing, SHA-256 verification and restore drill.

The admin UI can *create* encrypted snapshots and verify them read-only; it can
never overwrite the live database. Real restore is an offline SOP (scripts).
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import sqlite3
from pathlib import Path

from ..observability.timeutil import utcnow_iso
from .db import new_id


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


class BackupManager:
    def __init__(self, db, backup_dir: Path, fernet, *, auditor=None) -> None:
        self.db = db
        self.dir = Path(backup_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.fernet = fernet
        self.auditor = auditor

    async def create_backup(self, *, created_by: str = "admin") -> dict:
        backup_id = new_id("bak_")
        plain = self.dir / f"{backup_id}.sqlite3"
        try:
            # Independent source connection + sqlite online backup API: a
            # consistent WAL snapshot even while the writer is in use.
            src = sqlite3.connect(str(self.db.path))
            dst = sqlite3.connect(str(plain))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            raw_bytes = plain.read_bytes()
            digest_plain = hashlib.sha256(raw_bytes).hexdigest()
            token = self.fernet.encrypt(raw_bytes)
            enc_path = self.dir / f"{backup_id}.enc"
            fd = os.open(enc_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as fh:
                fh.write(token)
            os.remove(plain)
            sha = hashlib.sha256(token).hexdigest()
            verified, _ = self.verify_file(enc_path, expected_plain_digest=digest_plain)
            size = enc_path.stat().st_size
            await self.db.execute(
                "INSERT INTO backups(id,filename,sha256,encrypted,verified,size_bytes,"
                "created_by,created_at) VALUES(?,?,?,1,?,?,?,?)",
                (
                    backup_id,
                    enc_path.name,
                    sha,
                    1 if verified else 0,
                    size,
                    created_by,
                    utcnow_iso(),
                ),
            )
            return {
                "backup_id": backup_id,
                "filename": enc_path.name,
                "sha256": sha,
                "verified": verified,
                "size_bytes": size,
            }
        finally:
            if plain.exists():
                with contextlib.suppress(OSError):
                    os.remove(plain)

    def verify_file(
        self, enc_path: Path, *, expected_plain_digest: str | None = None
    ) -> tuple[bool, str | None]:
        """Read-only integrity check: decrypt to a temp DB and run PRAGMA checks."""
        import tempfile

        try:
            token = Path(enc_path).read_bytes()
            plain = self.fernet.decrypt(token)
            if expected_plain_digest and hashlib.sha256(plain).hexdigest() != expected_plain_digest:
                return False, "plaintext digest mismatch"
            with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tmp:
                tmp.write(plain)
                tmp_path = tmp.name
            try:
                conn = sqlite3.connect(tmp_path)
                ok = conn.execute("PRAGMA integrity_check").fetchone()[0]
                conn.close()
                return ok == "ok", None if ok == "ok" else str(ok)
            finally:
                os.remove(tmp_path)
        except Exception as exc:
            return False, f"{type(exc).__name__}: {str(exc)[:120]}"

    async def list_backups(self) -> list[dict]:
        rows = await self.db.fetch_all(
            "SELECT id,filename,sha256,encrypted,verified,size_bytes,created_by,created_at "
            "FROM backups ORDER BY created_at DESC"
        )
        return [dict(r) for r in rows]

    def restore_offline(self, enc_filename: str, dest: Path) -> dict:
        """Offline SOP only (scripts/backup_sqlite.py); never called by the UI."""
        import tempfile

        enc_path = self.dir / enc_filename
        token = enc_path.read_bytes()
        plain = self.fernet.decrypt(token)
        with tempfile.NamedTemporaryFile(suffix=".sqlite3", delete=False) as tmp:
            tmp.write(plain)
            src_path = tmp.name
        try:
            src = sqlite3.connect(src_path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dst = sqlite3.connect(str(dest))
            src.backup(dst)
            integrity = dst.execute("PRAGMA integrity_check").fetchone()[0]
            src.close()
            dst.close()
        finally:
            os.remove(src_path)
        if integrity != "ok":
            raise RuntimeError(f"restored database failed integrity check: {integrity}")
        return {"restored_to": str(dest), "bytes": len(plain)}
