"""Dynamic JSON-Schema parameter validation plus gateway safety limits (M09).

Schema is always the live discovered upstream inputSchema (never guessed). Extra
gateway limits constrain ticker counts, date ranges, array sizes and response
size. Invalid parameters are rejected before any outbound request.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

import jsonschema

from ..constants import (
    ERR_INPUT_INVALID,
    MAX_ARRAY_ITEMS,
    MAX_DATE_RANGE_DAYS,
    MAX_RESPONSE_BYTES,
    MAX_TICKER_COUNT,
)
from ..observability.errors import GatewayError

_TICKER_KEYS = {"code", "codes", "thscode", "ths_code", "symbol", "symbols", "ticker", "tickers"}
_DATE_KEYS = {"start_date", "end_date", "date", "trade_date"}


def validate_arguments(input_schema: dict[str, Any], arguments: Any, trace_id: str) -> None:
    if arguments is None:
        arguments = {}
    if not isinstance(arguments, dict):
        raise GatewayError(ERR_INPUT_INVALID, "参数必须是对象", trace_id=trace_id)
    # 1) upstream-declared JSON schema
    try:
        jsonschema.validate(instance=arguments, schema=input_schema)
    except jsonschema.ValidationError as exc:
        path = ".".join(str(p) for p in exc.absolute_path) or "(root)"
        raise GatewayError(
            ERR_INPUT_INVALID,
            f"参数无效：{path} {exc.message}",
            trace_id=trace_id,
        ) from None

    # 2) gateway safety limits
    for key, value in arguments.items():
        lk = key.lower()
        if lk in _TICKER_KEYS:
            if isinstance(value, (list, tuple)):
                count = len(value)
            elif isinstance(value, str) and "," in value:
                count = len([s for s in value.split(",") if s.strip()])
            else:
                count = 1
            if count > MAX_TICKER_COUNT:
                raise GatewayError(
                    ERR_INPUT_INVALID,
                    f"单次标的数量超过上限 {MAX_TICKER_COUNT}",
                    trace_id=trace_id,
                )
        if isinstance(value, list) and len(value) > MAX_ARRAY_ITEMS:
            raise GatewayError(
                ERR_INPUT_INVALID,
                f"数组长度超过上限 {MAX_ARRAY_ITEMS}",
                trace_id=trace_id,
            )
    _check_date_range(arguments, trace_id)


def _check_date_range(arguments: dict[str, Any], trace_id: str) -> None:
    start = arguments.get("start_date")
    end = arguments.get("end_date")
    if not (start and end):
        return
    try:
        ds = _to_date(start)
        de = _to_date(end)
    except (ValueError, TypeError):
        return  # let schema handle format problems
    if ds and de and (de < ds or (de - ds).days > MAX_DATE_RANGE_DAYS):
        raise GatewayError(
            ERR_INPUT_INVALID,
            f"日期区间非法或超过 {MAX_DATE_RANGE_DAYS} 天上限",
            trace_id=trace_id,
        )


def _to_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        v = value[:10].replace("/", "-")
        return date.fromisoformat(v)
    return None


def response_size_ok(payload: bytes) -> bool:
    return len(payload) <= MAX_RESPONSE_BYTES
