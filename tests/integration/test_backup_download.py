"""F14: sealed backups can be downloaded (ciphertext only) and deleted."""

from __future__ import annotations

from pathlib import Path


def test_backup_download_returns_sealed_ciphertext(harness):
    h = harness
    r = h.client.post("/admin/api/backups/create", headers=h.headers)
    assert r.status_code == 200, r.text
    bid = r.json()["data"]["backup_id"]

    r = h.client.get(f"/admin/api/backups/{bid}/download")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert "no-store" in r.headers["cache-control"]
    # Fernet tokens are gAAAAA...; the download must never expose plaintext SQL.
    body = r.content
    assert body[:1] == b"g"
    assert b"SQLite format 3" not in body
    # Round-trip: the bytes decrypt back to a valid SQLite database.
    plain = h.svc.fernet_backup.decrypt(body)
    assert plain[:16] == b"SQLite format 3\x00"


def test_backup_delete_removes_file_and_row(harness):
    h = harness
    r = h.client.post("/admin/api/backups/create", headers=h.headers)
    bid = r.json()["data"]["backup_id"]
    filename = r.json()["data"]["filename"]
    enc = Path(h.svc.settings.backup_dir) / filename
    assert enc.is_file()

    r = h.client.delete(f"/admin/api/backups/{bid}", headers=h.headers)
    assert r.status_code == 200
    assert r.json()["data"]["deleted"] == bid
    assert not enc.exists()

    assert h.client.get(f"/admin/api/backups/{bid}/download").status_code == 404


def test_backup_download_requires_session(tmp_path, mock_base):
    from tests.support import GatewayHarness, make_settings

    h = GatewayHarness(make_settings(tmp_path, mock_base))
    h.setup_admin()
    try:
        h.client.cookies.clear()
        r = h.client.get("/admin/api/backups/bak_nonexistent/download")
        assert r.status_code == 401
    finally:
        h.close()
