"""Offline admin bootstrapping / recovery CLI.

Run while the gateway process is stopped (it opens the SQLite database
directly). Supports first-install admin creation, password reset, and placing
the Fuyao upstream key into the 0600 key file.

Examples:
    # create the first admin (fails once one already exists, unless --reset)
    FUYAO_GATEWAY_ENV=/etc/fuyao-gateway/gateway.env \\
        python scripts/bootstrap_admin.py --name admin --password '...'

    # reset a forgotten password
    python scripts/bootstrap_admin.py --name admin --password '...' --reset

    # install/rotate the upstream key file out-of-band
    python scripts/bootstrap_admin.py --import-fuyao-key-file path/to/key.txt
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import stat
import sys
from pathlib import Path

# Allow running both as `python scripts/bootstrap_admin.py` and `-m`.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


async def _manage_admin(name: str, password: str, reset: bool) -> int:
    from app.config import get_settings
    from app.registry import init_services

    svc = init_services(get_settings())
    await svc.db.connect()
    await svc.db.migrate()
    try:
        exists = await svc.admin_auth.has_admin()
        if exists and not reset:
            print("An admin already exists. Re-run with --reset to change a password.")
            return 2
        if reset:
            await svc.admin_auth.reset_password(name, password)
            action = "password reset"
        else:
            await svc.admin_auth.create_admin(name, password)
            action = "admin created"
        print(f"{action}: {name}")
        return 0
    finally:
        await svc.db.close()


def _import_fuyao_key(src: str) -> int:
    from app.config import get_settings
    from app.security.secrets import SecretStore

    raw = Path(src).read_text(encoding="utf-8").strip()
    if not raw:
        print("source key file is empty", file=sys.stderr)
        return 2
    settings = get_settings()
    store = SecretStore("", settings.key_file_path)
    store.persist_to_file(raw)
    mode = stat.S_IMODE(os.stat(settings.key_file_path).st_mode)
    print(f"installed Fuyao key -> {settings.key_file_path} (mode {mode:o})")
    print("restart the gateway and rotate again from the admin UI to keep audit")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Fuyao Gateway admin bootstrap")
    parser.add_argument("--name", help="admin login name")
    parser.add_argument("--password",
                        help="admin password (prompted if omitted; or ADMIN_PASSWORD env)")
    parser.add_argument("--reset", action="store_true",
                        help="reset an existing admin's password")
    parser.add_argument("--import-fuyao-key-file", metavar="PATH",
                        help="write the key in PATH into the 0600 key file")
    args = parser.parse_args()

    if args.import_fuyao_key_file:
        return _import_fuyao_key(args.import_fuyao_key_file)

    if not args.name:
        parser.error("--name is required")
    password = args.password or os.environ.get("ADMIN_PASSWORD") or getpass.getpass(
        "admin password: ")
    if len(password) < 10:
        print("password must be at least 10 characters", file=sys.stderr)
        return 2
    return asyncio.run(_manage_admin(args.name, password, args.reset))


if __name__ == "__main__":
    raise SystemExit(main())
