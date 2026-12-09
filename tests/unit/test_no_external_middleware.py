"""T-018: the deployment is strictly single-process + SQLite.

No Redis, Nginx, PostgreSQL/MySQL, message broker or cache server may be
required, installed as a dependency, imported or connected to by app code.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.t("T-018")

ROOT = Path(__file__).resolve().parents[2]

FORBIDDEN_MODULES = [
    "redis",
    "psycopg2",
    "psycopg",
    "pymysql",
    "mysql.connector",
    "pymemcache",
    "celery",
    "kombu",
    "rq",
    "aio_pika",
    "pika",
    "elasticsearch",
]
FORBIDDEN_TOKENS = [
    "redis",
    "psycopg",
    "postgres",
    "pymysql",
    "mysql",
    "nginx",
    "celery",
    "memcached",
    "rabbitmq",
]
# Actual wiring: imports or network DSNs (prose mentions do not count).
_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([\w.]+)", re.M)
_DSN_RE = re.compile(r"(?:redis|rediss|postgres(?:ql)?|mysql|amqp)://", re.I)


def _absent(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is None
    except (ImportError, ValueError):
        return True


def test_forbidden_infrastructure_packages_not_installed():
    for name in FORBIDDEN_MODULES:
        assert _absent(name), f"{name} must not be installed"


def test_dependency_manifests_stay_sqlite_only():
    manifests = ["pyproject.toml", "requirements.lock"]
    for rel in manifests:
        text = (ROOT / rel).read_text(encoding="utf-8").lower()
        for token in FORBIDDEN_TOKENS:
            assert token not in text, f"{token} forbidden in {rel}"
    # The declared storage driver is SQLite.
    assert "aiosqlite" in (ROOT / "requirements.lock").read_text()


def test_application_code_never_wires_external_middleware():
    app_dir = ROOT / "app"
    for py in app_dir.rglob("*.py"):
        text = py.read_text(encoding="utf-8")
        for match in _IMPORT_RE.finditer(text):
            root_mod = match.group(1).split(".")[0]
            assert root_mod not in {
                "redis",
                "psycopg2",
                "psycopg",
                "pymysql",
                "pymemcache",
                "celery",
                "kombu",
                "pika",
                "aio_pika",
                "elasticsearch",
            }, f"forbidden import in {py.relative_to(ROOT)}: {match.group(0)}"
        assert not _DSN_RE.search(text), f"external DSN referenced in {py}"


def test_persistence_is_a_local_sqlite_file(tmp_path):
    import os

    from app.config import Settings

    os.environ["FUYAO_GATEWAY_ENV"] = str(tmp_path / "gateway.env")
    s = Settings()
    assert s.db_path.name == "state.sqlite3"
    assert "://" not in str(s.db_path)
    assert s.backup_dir.parent == s.db_path.parent
