"""T-011/T-012/T-013/T-024: retry/backoff, timeout, partial failure, load.

All upstreams here are purpose-built local FastMCP apps served on random
loopback ports, so failure injection and timing are deterministic.
"""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from tests.support import (
    GatewayHarness,
    build_upstream_starlette,
    make_settings,
    serve_asgi,
)

DATA_TIME = "2026-10-09T15:00:00+08:00"


def _a_share(handler) -> FastMCP:
    app = FastMCP("a_share")
    app.tool(name="get_a_share_prices_snapshot")(handler)
    return app


def _four_apps(a_share):
    return {
        "a_share": a_share,
        "index": FastMCP("index"),
        "fund": FastMCP("fund"),
        "meta": FastMCP("meta"),
    }


async def _call_snapshot(h, code):
    async with h.mcp_client() as cli:
        return await cli.call_tool("a_share_get_a_share_prices_snapshot", {"code": code})


async def _call_meta(h, keyword):
    async with h.mcp_client() as cli:
        return await cli.call_tool("meta_get_meta_tickers_search", {"keyword": keyword})


@pytest.mark.t("T-011")
async def test_429_retries_once_with_backoff_and_never_fabricates(tmp_path):
    """Business 4001 -> one jittered retry; transient failure yields real data,
    persistent failure surfaces UPSTREAM_LIMITED with no invented values."""
    arrivals = {"once": 0, "always": 0}

    def handler(code: str) -> dict:
        if code == "RATE429ONCE":
            arrivals["once"] += 1
            if arrivals["once"] == 1:
                raise RuntimeError(json.dumps({"code": "4001", "request_id": "req-429-1"}))
            return {
                "request_id": "req-ok-2",
                "data_time": DATA_TIME,
                "code": code,
                "last_price": 1688.0,
            }
        if code == "RATE429ALWAYS":
            arrivals["always"] += 1
            raise RuntimeError(
                json.dumps({"code": "4001", "request_id": f"req-429-x-{arrivals['always']}"})
            )
        return {"request_id": "req-plain", "data_time": DATA_TIME, "code": code}

    with serve_asgi(
        build_upstream_starlette(_four_apps(_a_share(handler)), required_key="mock-key")
    ) as url:
        settings = make_settings(tmp_path, url)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            h.approve("a_share_get_a_share_prices_snapshot")

            # --- transient 4001: second attempt returns genuine upstream data
            started = time.perf_counter()
            res = await _call_snapshot(h, "RATE429ONCE")
            elapsed = time.perf_counter() - started
            assert arrivals["once"] == 2  # exactly one retry reached upstream
            assert elapsed >= 0.45  # jittered backoff (0.5~0.9s) actually applied
            body = json.loads(res.content[0].text)
            assert body["request_id"] == "req-ok-2"
            assert body["last_price"] == 1688.0  # real upstream value, not invented
            assert body["_gateway_metadata"]["upstream_request_id"] == "req-ok-2"

            # --- persistent 4001: classified error, zero fabricated data
            with pytest.raises(ToolError, match="UPSTREAM_LIMITED"):
                await _call_snapshot(h, "RATE429ALWAYS")
            assert arrivals["always"] == 2  # still only one retry

            row = (
                await h.svc.auditor.list_events(
                    event_type="TOOL_CALL", outcome="ERROR", page_size=5
                )
            )[0][0]
            assert row["upstream_code"] == "UPSTREAM_LIMITED"
            assert row["upstream_request_id"] == "req-429-x-2"
            assert row["http_status"] == 503


@pytest.mark.t("T-012")
async def test_upstream_timeout_is_classified_and_retried_once(tmp_path):
    async def slow_handler(code: str) -> dict:
        await asyncio.sleep(1.0)
        return {"request_id": "slow", "data_time": DATA_TIME, "code": code}

    with serve_asgi(
        build_upstream_starlette(_four_apps(_a_share(slow_handler)), required_key="mock-key")
    ) as url:
        settings = make_settings(tmp_path, url, call_timeout=0.4)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            h.approve("a_share_get_a_share_prices_snapshot")

            started = time.perf_counter()
            with pytest.raises(ToolError, match="UPSTREAM_TIMEOUT"):
                await _call_snapshot(h, "600519.SH")
            elapsed = time.perf_counter() - started
            # two attempts (timeout is retryable once) + one jittered backoff
            assert 0.75 <= elapsed < 4.0

            row = (await h.svc.auditor.list_events(event_type="TOOL_CALL", page_size=5))[0][0]
            assert row["upstream_code"] == "UPSTREAM_TIMEOUT"
            assert row["http_status"] == 504
            assert row["outcome"] == "ERROR"


def _healthy_apps() -> dict:
    """Fresh FastMCP instances per server (locks bind to one event loop)."""
    apps = {sid: FastMCP(sid) for sid in ("a_share", "index", "fund", "meta")}

    @apps["a_share"].tool
    def get_a_share_prices_snapshot(code: str) -> dict:
        return {"request_id": "ashare-ok", "data_time": DATA_TIME, "code": code}

    @apps["meta"].tool
    def get_meta_tickers_search(keyword: str) -> dict:
        return {"request_id": "meta-ok", "data_time": DATA_TIME, "matches": []}

    return apps


@pytest.mark.t("T-013")
async def test_one_dead_upstream_degrades_without_taking_others_down(tmp_path):
    # v1: all four healthy; sync + approve cross-service tools
    with serve_asgi(build_upstream_starlette(_healthy_apps(), required_key="mock-key")) as url1:
        settings = make_settings(tmp_path, url1)
        h = GatewayHarness(settings)
        h.setup_admin()
        h.login()
        h.sync()
        h.approve("a_share_get_a_share_prices_snapshot")
        h.approve("meta_get_meta_tickers_search")
        try:
            await _call_snapshot(h, "600519.SH")

            # v2: meta mount answers 502 (simulated outage). Probes are driven
            # through the admin API so all DB writes share one event loop.
            with serve_asgi(
                build_upstream_starlette(
                    _healthy_apps(), required_key="mock-key", block_services={"meta"}
                )
            ) as url2:
                h.settings.mock_upstream_base = url2
                by = {sid: h.probe(sid)["status"] for sid in ("a_share", "index", "fund", "meta")}
                assert by == {"a_share": "UP", "index": "UP", "fund": "UP", "meta": "DOWN"}
                status = h.status()
                assert status["state"] == "DEGRADED"
                assert status["health"]["overall"] == "DEGRADED"
                assert any(a["target_id"] == "meta" for a in status["alerts"])

                # surviving services still serve real data
                res = await _call_snapshot(h, "600519.SH")
                assert "ashare-ok" in res.content[0].text

                # dead service is a classified failure, not a fabricated quote
                with pytest.raises(ToolError, match="CONNECTION_ERROR"):
                    await _call_meta(h, "茅台")

            # v3: meta comes back -> health and alerts recover
            with serve_asgi(
                build_upstream_starlette(_healthy_apps(), required_key="mock-key")
            ) as url3:
                h.settings.mock_upstream_base = url3
                for sid in ("a_share", "index", "fund", "meta"):
                    assert h.probe(sid)["status"] == "UP"
                status = h.status()
                assert status["state"] == "UP"
                assert status["alerts"] == []
                res = await _call_meta(h, "茅台")
                assert "meta-ok" in res.content[0].text
        finally:
            h.close()


@pytest.mark.t("T-024")
async def test_high_concurrency_queues_without_database_locked(tmp_path):
    executions = {"n": 0}

    async def slow_handler(code: str) -> dict:
        executions["n"] += 1
        await asyncio.sleep(0.15)
        return {"request_id": "c", "data_time": DATA_TIME, "code": code, "seq": executions["n"]}

    with serve_asgi(
        build_upstream_starlette(_four_apps(_a_share(slow_handler)), required_key="mock-key")
    ) as url:
        # per-tool concurrency 1 forces a queue; 20 calls must serialise safely.
        settings = make_settings(tmp_path, url, global_concurrency=2, per_tool_concurrency=1)
        with GatewayHarness(settings) as h:
            h.setup_admin()
            h.login()
            h.sync()
            h.approve("a_share_get_a_share_prices_snapshot")

            async def burst():
                async with h.mcp_client() as cli:
                    return await asyncio.gather(
                        *[
                            cli.call_tool(
                                "a_share_get_a_share_prices_snapshot",
                                {"code": f"600{i:03d}.SH"},
                            )
                            for i in range(20)
                        ],
                        return_exceptions=True,
                    )

            started = time.perf_counter()
            results = await burst()
            elapsed = time.perf_counter() - started

            assert not any(isinstance(r, BaseException) for r in results), [
                r for r in results if isinstance(r, BaseException)
            ]
            assert all(not r.is_error for r in results)
            seqs = {json.loads(r.content[0].text)["seq"] for r in results}
            assert seqs == set(range(1, 21))  # every queued call really executed
            assert elapsed >= 20 * 0.15 * 0.9  # per-tool=1 => serialised

            rows, total = await h.svc.auditor.list_events(
                event_type="TOOL_CALL", outcome="OK", page_size=100
            )
            assert total >= 20
            assert all("LOCK" not in (r["upstream_code"] or "") for r in rows)
