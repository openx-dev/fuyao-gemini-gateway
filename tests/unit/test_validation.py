"""Unit: JSON-schema parameter validation + gateway safety limits."""

from __future__ import annotations

import pytest

from app.constants import MAX_ARRAY_ITEMS, MAX_DATE_RANGE_DAYS, MAX_TICKER_COUNT
from app.mcp.validation import response_size_ok, validate_arguments
from app.observability.errors import GatewayError

STR_SCHEMA = {
    "type": "object",
    "properties": {"code": {"type": "string"}},
    "required": ["code"],
}


def test_valid_arguments_pass():
    validate_arguments(STR_SCHEMA, {"code": "600519.SH"}, "t1")


def test_wrong_type_rejected():
    with pytest.raises(GatewayError) as ei:
        validate_arguments(STR_SCHEMA, {"code": 12345}, "t1")
    assert ei.value.code == "INPUT_INVALID"


def test_missing_required_rejected():
    with pytest.raises(GatewayError):
        validate_arguments(STR_SCHEMA, {}, "t1")


def test_too_many_tickers_rejected():
    schema = {"type": "object", "properties": {"codes": {"type": "array"}}}
    args = {"codes": [f"{i}.SH" for i in range(MAX_TICKER_COUNT + 1)]}
    with pytest.raises(GatewayError, match="标的数量"):
        validate_arguments(schema, args, "t1")


def test_comma_separated_ticker_string_also_capped():
    schema = {"type": "object", "properties": {"codes": {"type": "string"}}}
    ok = {"codes": ",".join(f"{i}.SH" for i in range(MAX_TICKER_COUNT))}
    validate_arguments(schema, ok, "t1")
    too_many = {"codes": ",".join(f"{i}.SH" for i in range(MAX_TICKER_COUNT + 1))}
    with pytest.raises(GatewayError, match="标的数量"):
        validate_arguments(schema, too_many, "t1")


def test_array_length_cap():
    schema = {"type": "object", "properties": {"items": {"type": "array"}}}
    with pytest.raises(GatewayError, match="数组长度"):
        validate_arguments(schema, {"items": list(range(MAX_ARRAY_ITEMS + 1))}, "t1")


def test_date_range_reversed_or_too_wide():
    schema = {
        "type": "object",
        "properties": {"start_date": {"type": "string"}, "end_date": {"type": "string"}},
    }
    with pytest.raises(GatewayError, match="日期区间"):
        validate_arguments(schema, {"start_date": "2026-10-09", "end_date": "2026-01-01"}, "t1")
    with pytest.raises(GatewayError, match="日期区间"):
        validate_arguments(schema, {"start_date": "2020-01-01", "end_date": "2026-10-09"}, "t1")
    assert MAX_DATE_RANGE_DAYS >= 365 * 5


def test_non_object_arguments_rejected():
    with pytest.raises(GatewayError):
        validate_arguments(STR_SCHEMA, ["not", "dict"], "t1")  # type: ignore[arg-type]


def test_response_size_guard():
    assert response_size_ok(b"x" * 1024)
    assert not response_size_ok(b"x" * (2 * 1024 * 1024 + 1))
