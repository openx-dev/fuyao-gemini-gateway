"""Pytest fixtures: session-wide official mock upstreams + gateway harness."""

from __future__ import annotations

import pytest

from tests.support import GatewayHarness, make_settings, serve_asgi


@pytest.fixture(scope="session")
def mock_base() -> str:
    """The four-service mock from scripts/mock_upstream.py, key enforced."""
    import os

    from scripts import mock_upstream

    os.environ["MOCK_REQUIRE_KEY"] = "mock-key"
    with serve_asgi(mock_upstream.build_starlette()) as url:
        yield url


@pytest.fixture
async def db(tmp_path):
    """A migrated, connected standalone database for security/unit tests."""
    from app.storage.db import Database

    database = Database(tmp_path / "data" / "state.sqlite3")
    await database.connect()
    await database.migrate()
    try:
        yield database
    finally:
        await database.close()


@pytest.fixture
def settings(tmp_path, mock_base):
    return make_settings(tmp_path, mock_base)


@pytest.fixture
def harness(settings):
    h = GatewayHarness(settings)
    h.setup_admin()
    h.login()
    h.sync()
    yield h
    h.close()
