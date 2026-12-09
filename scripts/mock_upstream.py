"""Four mock Fuyao MCP upstreams for local development / tests ONLY.

Serves namespaced FastMCP apps that mimic the real four services with a subset
of the official tool names and clearly-labelled synthetic data. Supports
failure injection via special arguments:
  - code "FORCE401"  -> tool raises an unauth error
  - code "FORCE429"  -> tool raises a rate-limit style error
  - code "FORCEBIG"  -> returns an oversized payload
Run:  python -m scripts.mock_upstream --port 9100
"""

from __future__ import annotations

import argparse
import json
import os
from contextlib import AsyncExitStack, asynccontextmanager

import uvicorn
from fastmcp import FastMCP
from starlette.applications import Starlette
from starlette.routing import Mount

# All payloads carry an explicit mock business timestamp so the gateway's
# freshness distinction (data time vs query time) can be demonstrated.
MOCK_DATA_DATE = "2026-10-09T15:00:00+08:00"

a_share = FastMCP("a_share")
index = FastMCP("index")
fund = FastMCP("fund")
meta = FastMCP("meta")

TICKERS = {
    "600519.SH": {"name": "贵州茅台", "market": "SH"},
    "000001.SZ": {"name": "平安银行", "market": "SZ"},
    "300750.SZ": {"name": "宁德时代", "market": "SZ"},
}


def _err(code: str):
    raise RuntimeError(json.dumps({"code": code}, ensure_ascii=False))


@meta.tool
def get_meta_tickers_search(keyword: str) -> dict:
    """跨市场标的检索 / search tickers by keyword."""
    if keyword in {"FORCE401", "FORCE429", "FORCEBIG"}:
        _err(keyword)
    kw = keyword.strip()
    matches = []
    for tcode, info in TICKERS.items():
        if kw in info["name"] or kw in tcode:
            matches.append([tcode, info["name"], info["market"]])
    return {
        "request_id": "mock-meta-req-0001",
        "data_time": MOCK_DATA_DATE,
        "matches": matches or [[f"{kw}.XX", f"模拟标的({kw})", "MOCK"]],
    }


@meta.tool
def get_meta_tickers_list(page: int = 1, page_size: int = 20) -> dict:
    """标的目录分页 / paginated ticker catalog."""
    items = list(TICKERS.items())
    start = (page - 1) * page_size
    return {"request_id": "mock-meta-list", "data_time": MOCK_DATA_DATE,
            "items": [{"code": c, **i} for c, i in items[start:start + page_size]],
            "total": len(items)}


@a_share.tool
def get_a_share_prices_snapshot(code: str) -> dict:
    """A股行情快照 / A-share price snapshot."""
    if code == "FORCE401":
        _err("401")
    if code == "FORCE429":
        _err("4001")
    if code == "FORCEBIG":
        return {"blob": "x" * (3 * 1024 * 1024)}
    info = TICKERS.get(code, {"name": "模拟股票"})
    return {
        "request_id": "mock-ashare-snap",
        "data_time": MOCK_DATA_DATE,
        "code": code,
        "name": info.get("name"),
        "last_price": 1688.00,
        "pct_change": 1.23,
        "market_status": "CLOSED",
    }


@a_share.tool
def get_a_share_prices_historical(code: str, start_date: str, end_date: str,
                                  adjust: str = "qfq") -> dict:
    """A股历史K线 / historical daily K-line."""
    return {
        "request_id": "mock-ashare-hist",
        "code": code,
        "adjust": adjust,
        "columns": ["date", "open", "close", "high", "low", "volume"],
        "rows": [
            ["2026-10-08", 1670.1, 1680.2, 1690.0, 1665.0, 123456],
            ["2026-10-09", 1680.2, 1688.0, 1695.0, 1672.0, 132456],
        ],
        "data_time": MOCK_DATA_DATE,
    }


@a_share.tool
def get_a_share_valuations_snapshot(code: str) -> dict:
    """A股估值快照 / valuation snapshot."""
    return {"request_id": "mock-val", "code": code, "pe_ttm": 24.5, "pb": 8.1,
            "data_time": MOCK_DATA_DATE}


@a_share.tool
def get_a_share_calendar_trading_days(start_date: str, end_date: str) -> dict:
    """交易日历 / trading calendar."""
    return {"request_id": "mock-cal", "trading_days": ["2026-10-09", "2026-10-12"],
            "timezone": "Asia/Shanghai"}


@index.tool
def get_a_share_index_catalog_ths_index_list(keyword: str = "") -> dict:
    """THS指数目录 / THS index catalog."""
    return {"request_id": "mock-idx-cat",
            "items": [{"index_code": "885538.TI", "name": "白酒概念"}],
            "data_time": MOCK_DATA_DATE}


@index.tool
def get_a_share_index_constituents_ths_stock_list(index_code: str, page: int = 1,
                                                  page_size: int = 20) -> dict:
    """指数成分股 / index constituents."""
    return {"request_id": "mock-idx-con", "index_code": index_code,
            "items": [{"code": "600519.SH", "name": "贵州茅台", "weight": 12.34}],
            "data_time": MOCK_DATA_DATE}


@index.tool
def get_a_share_index_prices_snapshot(index_code: str) -> dict:
    """指数行情快照 / index price snapshot."""
    return {"request_id": "mock-idx-snap", "index_code": index_code, "last": 4521.3,
            "pct_change": 0.56, "data_time": MOCK_DATA_DATE}


@index.tool
def get_a_share_index_prices_historical(index_code: str, start_date: str, end_date: str) -> dict:
    """指数历史K线 / index historical K-line."""
    return {"request_id": "mock-idx-hist", "index_code": index_code,
            "rows": [["2026-10-09", 4500.1, 4521.3]], "data_time": MOCK_DATA_DATE}


@fund.tool
def get_fund_profile_detail(code: str) -> dict:
    """基金基本资料 / fund profile."""
    return {"request_id": "mock-fund-profile", "code": code, "name": "模拟混合型基金",
            "fund_type": "混合型", "established": "2018-06-01",
            "data_time": MOCK_DATA_DATE}


@fund.tool
def get_fund_performance_nav(code: str, start_date: str | None = None,
                             end_date: str | None = None) -> dict:
    """基金净值 / fund NAV."""
    return {"request_id": "mock-fund-nav", "code": code,
            "nav": 1.2345, "acc_nav": 2.3456, "nav_date": "2026-10-09",
            "disclosure_note": "净值披露可能滞后一个交易日"}


@fund.tool
def get_fund_portfolio_holdings(code: str, report_date: str | None = None) -> dict:
    """基金重仓股 / top holdings."""
    return {"request_id": "mock-fund-hold", "code": code,
            "items": [{"stock_code": "600519.SH", "name": "贵州茅台", "weight": 9.8}],
            "report_date": report_date or "2026-06-30"}


@fund.tool
def get_fund_market_snapshot(code: str) -> dict:
    """基金行情快照 / fund market snapshot."""
    return {"request_id": "mock-fund-mkt", "code": code, "last_price": 1.123,
            "data_time": MOCK_DATA_DATE}


APPS = {"a_share": a_share, "index": index, "fund": fund, "meta": meta}

# Test/debug: remember the last request headers each upstream received so the
# header-isolation test (T-005) can verify what actually crossed the wire.
SAW_HEADERS: dict[str, list[dict[str, str]]] = {name: [] for name in APPS}


def _required_key() -> str:
    return os.environ.get("MOCK_REQUIRE_KEY", "").strip()


def build_starlette() -> Starlette:
    sub_apps = {name: srv.http_app(path="/") for name, srv in APPS.items()}
    mounts = [Mount(f"/{name}", app=sub, name=name) for name, sub in sub_apps.items()]

    from starlette.requests import Request
    from starlette.responses import JSONResponse

    @asynccontextmanager
    async def lifespan(app):
        async with AsyncExitStack() as stack:
            for sub in sub_apps.values():
                await stack.enter_async_context(sub.router.lifespan_context(sub))
            yield

    async def debug_saw(request: Request) -> JSONResponse:
        service = request.path_params["service"]
        if service not in SAW_HEADERS:
            return JSONResponse({"error": "unknown"}, status_code=404)
        return JSONResponse({"requests": SAW_HEADERS[service][-20:]})

    async def debug_reset(request: Request) -> JSONResponse:
        for v in SAW_HEADERS.values():
            v.clear()
        return JSONResponse({"reset": True})

    async def capture(request: Request, call_next):
        # Identify the upstream by the first path segment (a_share/index/fund/meta).
        first = request.url.path.strip("/").split("/")[0]
        if first in SAW_HEADERS and request.method in {"POST", "GET", "DELETE"}:
            SAW_HEADERS[first].append({k.lower(): v for k, v in request.headers.items()})
            required = _required_key()
            if (
                required
                and request.method == "POST"
                and request.headers.get("x-api-key") != required
            ):
                return JSONResponse(
                    {"code": 401, "message": "missing or bad X-api-key"},
                    status_code=401,
                )
        return await call_next(request)

    from starlette.middleware import Middleware as StarletteMiddleware
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.routing import Route

    return Starlette(
        routes=[
            Route("/_saw/{service}", debug_saw, methods=["GET"]),
            Route("/_saw-reset", debug_reset, methods=["POST", "GET"]),
            *mounts,
        ],
        lifespan=lifespan,
        middleware=[StarletteMiddleware(BaseHTTPMiddleware, dispatch=capture)],
    )



def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=int(os.environ.get("MOCK_PORT", "9100")))
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    print(f"Mock Fuyao upstreams on http://{args.host}:{args.port}/{{a_share,index,fund,meta}}")
    uvicorn.run(build_starlette(), host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
