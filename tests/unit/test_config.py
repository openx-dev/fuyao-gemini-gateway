"""Unit: fixed upstream allow-list / SSRF guard and config gating."""

from __future__ import annotations

import pytest

from app.constants import OFFICIAL_HOST, OFFICIAL_UPSTREAMS
from tests.support import make_settings


def test_official_urls_are_fixed_https():
    for url in OFFICIAL_UPSTREAMS.values():
        assert url.startswith(f"https://{OFFICIAL_HOST}/mcp/")


@pytest.mark.t("T-006")
def test_ssrf_blocks_arbitrary_urls(tmp_path):
    s = make_settings(tmp_path, "http://127.0.0.1:9100")
    # mock mode: only loopback + /<service> is allowed
    s.assert_url_allowed("http://127.0.0.1:9100/meta/")
    for bad in [
        "http://127.0.0.1:9100/../etc/passwd",
        "http://127.0.0.1:9100/admin",
        "http://10.0.0.1:9100/meta/",
        "http://evil.example.com/meta/",
        "file:///etc/passwd",
        "http://127.0.0.1:9100/meta/../../secret",
    ]:
        with pytest.raises(ValueError):
            s.assert_url_allowed(bad)


@pytest.mark.t("T-006")
def test_production_mode_only_allows_official_https(tmp_path):
    s = make_settings(tmp_path, "http://127.0.0.1:9100")
    s.allow_mock_upstreams = False
    s.assert_url_allowed(OFFICIAL_UPSTREAMS["meta"])
    # Regression: service ids use underscores but upstream paths use hyphens
    # (a_share -> /mcp/a-share, index -> /mcp/a-share-index).
    for url in OFFICIAL_UPSTREAMS.values():
        s.assert_url_allowed(url)
    for bad in [
        "https://evil.example.com/mcp/meta",
        "http://fuyao.aicubes.cn/mcp/meta",  # https required
        "https://fuyao.aicubes.cn/mcp/unknown",
        "https://fuyao.aicubes.cn/other/meta",
    ]:
        with pytest.raises(ValueError):
            s.assert_url_allowed(bad)


def test_upstream_url_resolution(tmp_path):
    s = make_settings(tmp_path, "http://127.0.0.1:9100")
    assert s.upstream_url("meta") == "http://127.0.0.1:9100/meta/"
    s.allow_mock_upstreams = False
    assert s.upstream_url("meta") == OFFICIAL_UPSTREAMS["meta"]
    with pytest.raises(ValueError):
        s.upstream_url("not_a_service")


def test_http_base_url_rejected_without_dev_flag(tmp_path):
    import pydantic

    from app.config import Settings

    with pytest.raises(pydantic.ValidationError):
        Settings(
            public_base_url="http://gw.example.com",
            allow_dev_http=False,
            _env_file=str(tmp_path / "none.env"),
        )
    # loopback http still requires the explicit dev flag
    with pytest.raises(pydantic.ValidationError):
        Settings(
            public_base_url="http://127.0.0.1:8901",
            allow_dev_http=False,
            _env_file=str(tmp_path / "none.env"),
        )


def test_trusted_subs_and_missing_config(tmp_path):
    s = make_settings(tmp_path, "http://127.0.0.1:9100", trusted_google_sub=" sub-a , sub-b ,, ")
    assert s.trusted_subs() == ["sub-a", "sub-b"]
    s.public_base_url = ""
    s.google_client_id = ""
    # Google credentials are mandatory in production (exempt only in dev mode).
    s.allow_dev_http = False
    missing = s.missing_critical_config()
    assert "public_base_url" in missing
    assert "google_client_id" in missing
    assert "google_client_secret" in missing


def test_empty_trusted_sub_allows_candidate_cold_start(tmp_path):
    s = make_settings(
        tmp_path,
        "http://127.0.0.1:9100",
        trusted_google_sub="",
        public_base_url="https://gateway.example.com",
        google_client_id="test-client-id",
        google_client_secret="test-client-secret",
    )
    s.allow_dev_http = False

    assert s.trusted_subs() == []
    # The first user signs in, is recorded as a candidate, and is approved in
    # the admin UI. Requiring a pre-seeded sub here would make that flow
    # impossible without editing the private env file and restarting.
    assert "trusted_google_sub" not in s.missing_critical_config()
