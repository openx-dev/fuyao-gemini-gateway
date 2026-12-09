"""Encrypted SQLite backup / restore SOP for operators.

Subcommands:
    generate-key                print a new Fernet key (for BACKUP_FERNET_KEY)
    backup                      take an online sealed snapshot
    list                        list sealed snapshots with verification flags
    verify FILE                 read-only integrity check of one snapshot
    restore FILE DEST           decrypt + restore a snapshot to DEST sqlite path

Restore is OFFLINE only: stop the gateway systemd unit first and pass
--i-stopped-the-gateway as an acknowledgement.

    export FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env
    python scripts/backup_sqlite.py backup
    sudo systemctl stop fuyao-gateway
    python scripts/backup_sqlite.py restore \\
        /var/lib/fuyao-gateway/backups/bak_xxx.enc \\
        /var/lib/fuyao-gateway/state.sqlite3 --i-stopped-the-gateway
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _manager():
    from app.config import get_settings
    from app.registry import init_services
    from app.storage.backup import BackupManager

    svc = init_services(get_settings())
    mgr = BackupManager(svc.db, svc.settings.backup_dir, svc.fernet_backup)
    return svc, mgr


async def _cmd_backup() -> int:
    svc, mgr = _manager()
    await svc.db.connect()
    await svc.db.migrate()
    try:
        result = await mgr.create_backup(created_by="cli")
        print(f"backup={result['backup_id']} file={result['filename']} "
              f"verified={result['verified']} bytes={result['size_bytes']}")
        return 0 if result["verified"] else 3
    finally:
        await svc.db.close()


async def _cmd_list() -> int:
    svc, mgr = _manager()
    await svc.db.connect()
    await svc.db.migrate()
    try:
        rows = await mgr.list_backups()
        for b in rows:
            print(f"{b['created_at']}  {b['filename']}  "
                  f"verified={b['verified']}  {b['size_bytes']}B  by={b['created_by']}")
        print(f"{len(rows)} backup(s) in {mgr.dir}")
        return 0
    finally:
        await svc.db.close()


def _cmd_verify(filename: str) -> int:
    _, mgr = _manager()
    ok, reason = mgr.verify_file(mgr.dir / Path(filename).name)
    print("OK" if ok else f"FAIL: {reason}")
    return 0 if ok else 4


def _cmd_restore(filename: str, dest: str, stopped: bool) -> int:
    if not stopped:
        print("refusing to restore: stop the gateway first and pass "
              "--i-stopped-the-gateway", file=sys.stderr)
        return 2
    _, mgr = _manager()
    if Path(dest).resolve() == Path(mgr.db.path).resolve():
        print("refusing to restore directly onto the live path while this CLI "
              "holds a reference; confirm the service is stopped and rerun",
              file=sys.stderr)
        return 2
    result = mgr.restore_offline(Path(filename).name, Path(dest))
    print(f"restored -> {result['restored_to']} ({result['bytes']} bytes), "
          f"integrity_check=ok")
    return 0


def _cmd_generate_key() -> int:
    from cryptography.fernet import Fernet

    print(Fernet.generate_key().decode())
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Fuyao Gateway SQLite backup SOP")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("generate-key")
    sub.add_parser("backup")
    sub.add_parser("list")
    p_verify = sub.add_parser("verify")
    p_verify.add_argument("filename")
    p_restore = sub.add_parser("restore")
    p_restore.add_argument("filename")
    p_restore.add_argument("dest")
    p_restore.add_argument("--i-stopped-the-gateway", action="store_true")
    args = parser.parse_args()

    if args.cmd == "generate-key":
        return _cmd_generate_key()
    if args.cmd == "backup":
        return asyncio.run(_cmd_backup())
    if args.cmd == "list":
        return asyncio.run(_cmd_list())
    if args.cmd == "verify":
        return _cmd_verify(args.filename)
    if args.cmd == "restore":
        return _cmd_restore(args.filename, args.dest, args.i_stopped_the_gateway)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
