"""T-022: upstream key rotation validates before switching and supports rollback.

- A new key that fails live validation against any upstream is rejected; the
  old key stays active (proven by a successful governed call afterwards) and no
  .key.bak / key file is touched.
- Admin password re-confirmation is mandatory.
- Once validated (same working key here), the switch succeeds and providers are
  rebuilt without a restart.
- The offline rollback SOP restores the previous key file byte-for-byte.
"""

from __future__ import annotations

import pytest

from app.security.secrets import SecretStore

pytestmark = pytest.mark.t("T-022")


async def _meta_call_ok(h) -> None:
    async with h.mcp_client() as cli:
        res = await cli.call_tool("meta_get_meta_tickers_search", {"keyword": "茅台"})
        assert not res.is_error
        assert "600519.SH" in res.content[0].text


async def test_failed_rotation_keeps_old_key_and_traffic_flows(harness):
    h = harness
    h.approve("meta_get_meta_tickers_search")
    key_file = h.settings.key_file_path
    bak_file = key_file.with_suffix(".key.bak")

    # Password re-confirmation failure: nothing is validated, nothing changes.
    r = h.client.post(
        "/admin/api/credentials/rotate",
        headers=h.headers,
        json={"new_api_key": "sk-bad-key", "password": "wrong-password"},
    )
    assert r.status_code == 403, r.text
    assert not bak_file.exists()

    # Live validation fails on every upstream (mock enforces X-api-key).
    r = h.client.post(
        "/admin/api/credentials/rotate",
        headers=h.headers,
        json={"new_api_key": "sk-bad-key", "password": h.ADMIN_PW},
    )
    assert r.status_code == 400, r.text
    body = r.json()
    assert body["error"]["code"] == "KEY_INVALID"
    assert body["data"]["kept_old_key"] is True
    assert set(body["data"]["failures"]) == {"a_share", "index", "fund", "meta"}
    # No key file / backup was written during a rejected rotation.
    assert not bak_file.exists()

    # The rejected key must never have been used: old key still serves calls.
    await _meta_call_ok(h)

    # The failed attempt is audited as an error.
    rows, total = await h.svc.auditor.list_events(event_type="KEY_ROTATE", page_size=10)
    assert total >= 1
    assert rows[0]["outcome"] == "ERROR"

    # A valid key (same value) passes validation and switches source to file,
    # rebuilding providers; subsequent traffic keeps flowing.
    r = h.client.post(
        "/admin/api/credentials/rotate",
        headers=h.headers,
        json={"new_api_key": "mock-key", "password": h.ADMIN_PW},
    )
    assert r.status_code == 200, r.text
    assert r.json()["data"]["validated"] is True
    assert key_file.exists()
    assert h.svc.secrets.source == "file"
    await _meta_call_ok(h)


async def test_offline_rollback_restores_previous_key_file(tmp_path):
    key_file = tmp_path / "data" / "fuyao_api_key"
    store = SecretStore("", key_file)
    store.persist_to_file("old-working-key")
    store.load_from_file()

    store.rotate("new-working-key", validated=True)
    assert key_file.read_text(encoding="utf-8") == "new-working-key"
    bak = key_file.with_suffix(".key.bak")
    assert bak.exists()
    assert bak.read_text(encoding="utf-8") == "old-working-key"

    assert store.rollback_file() is True
    assert key_file.read_text(encoding="utf-8") == "old-working-key"
    assert not bak.exists()
    assert store.get() == "old-working-key"
