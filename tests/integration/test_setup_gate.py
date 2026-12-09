"""F01-02: setup must refuse to publish with a wrong upstream key.

The gate is enforced server-side: even if the browser submits the form, all
four upstreams must answer a live tools/list with the current key before the
first admin is created and the gateway flips to published.
"""

from __future__ import annotations

from fastmcp import FastMCP

from tests.support import (
    GatewayHarness,
    build_upstream_starlette,
    make_settings,
    serve_asgi,
)


def _apps() -> dict:
    apps = {sid: FastMCP(sid) for sid in ("a_share", "index", "fund", "meta")}

    @apps["a_share"].tool
    def get_a_share_prices_snapshot(code: str) -> dict:
        return {"code": code, "last_price": 1.0}

    @apps["meta"].tool
    def get_meta_tickers_search(keyword: str) -> dict:
        return {"keyword": keyword, "matches": []}

    return apps


def test_setup_blocked_when_key_rejected(tmp_path):
    with serve_asgi(build_upstream_starlette(_apps(), required_key="correct-key")) as url:
        # Gateway carries a wrong key: every upstream answers 401.
        settings = make_settings(tmp_path, url, fuyao_api_key="wrong-key")
        h = GatewayHarness(settings)
        try:
            r = h.client.post(
                "/admin/api/setup",
                json={"admin_name": "admin", "admin_password": "Sup3rSecret!!"},
            )
            assert r.status_code == 400, r.text
            body = r.json()
            assert body["error"]["code"] == "UPSTREAM_UNREACHABLE"
            assert body["data"]["kept_unpublished"] is True
            assert set(body["data"]["upstream_failures"]) == {"a_share", "index", "fund", "meta"}

            # Observable from outside: readiness stays down and the install
            # wizard is still offered (the first admin was never created).
            assert h.client.get("/health/ready").status_code == 503
            assert h.client.get("/admin/setup").status_code == 200
        finally:
            h.close()


def test_setup_probe_classifies_401_as_key_problem(tmp_path):
    """F01: the raw probe behind tools/list surfaces the real HTTP category so
    the wizard can say "key/permission problem" instead of a generic failure."""
    with serve_asgi(build_upstream_starlette(_apps(), required_key="correct-key")) as url:
        settings = make_settings(tmp_path, url, fuyao_api_key="wrong-key")
        h = GatewayHarness(settings)
        try:
            r = h.client.post("/admin/api/setup-probe/a_share")
            assert r.status_code == 502
            d = r.json()["data"]
            assert d["status"] == "DOWN"
            assert d["http_status"] == 401
            assert d["category"] == "auth"
            assert "Key" in d["hint"]
        finally:
            h.close()


def test_setup_publishes_when_all_upstreams_up(tmp_path):
    with serve_asgi(build_upstream_starlette(_apps(), required_key="mock-key")) as url:
        h = GatewayHarness(make_settings(tmp_path, url))
        try:
            h.setup_admin()  # live probes all UP -> 200 + published
            assert h.client.get("/health/ready").status_code == 200
        finally:
            h.close()
