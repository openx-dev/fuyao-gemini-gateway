"""Unit: error precedence HTTP status -> MCP error -> Fuyao business code."""

from __future__ import annotations

import pytest

from app.constants import (
    ERR_CONNECTION_ERROR,
    ERR_DATA_CONTRACT,
    ERR_UPSTREAM_LIMITED,
    ERR_UPSTREAM_TIMEOUT,
    ERR_UPSTREAM_UNAUTHORIZED,
)
from app.observability.errors import (
    GatewayError,
    classify_http_status,
    extract_request_id,
)
from app.policy.guards import _extract_json, _walk_error


@pytest.mark.parametrize(
    "status,expected",
    [
        (401, ERR_UPSTREAM_UNAUTHORIZED),
        (403, "UPSTREAM_FORBIDDEN"),
        (408, ERR_UPSTREAM_TIMEOUT),
        (429, ERR_UPSTREAM_LIMITED),
        (502, ERR_CONNECTION_ERROR),
        (503, ERR_CONNECTION_ERROR),
        (504, ERR_CONNECTION_ERROR),
        (400, ERR_DATA_CONTRACT),
        (404, ERR_DATA_CONTRACT),
        (500, ERR_CONNECTION_ERROR),
    ],
)
def test_http_status_classification(status, expected):
    assert classify_http_status(status) == expected


def test_http_200_business_4001_is_rate_limit():
    assert classify_http_status(200, {"code": "4001"}) == ERR_UPSTREAM_LIMITED
    assert classify_http_status(200, {"code": 4001}) == ERR_UPSTREAM_LIMITED
    assert classify_http_status(200, {"error": {"code": 4001}}) == ERR_UPSTREAM_LIMITED


def test_http_200_clean_is_none():
    assert classify_http_status(200, {"code": 0, "data": {}}) is None
    assert classify_http_status(200, None) is None


def test_gateway_error_never_leaks_and_has_http_status():
    ge = GatewayError(ERR_UPSTREAM_LIMITED, retry_after=2.0)
    assert ge.http_status == 503
    assert "稍后" in ge.message
    assert "Traceback" not in str(ge)


def test_extract_request_id_common_shapes():
    assert extract_request_id({"request_id": "abc"}) == "abc"
    assert extract_request_id({"requestId": "r2"}) == "r2"
    assert extract_request_id({"trace_id": "t3"}) == "t3"
    assert extract_request_id({"other": 1}) is None


def test_extract_json_helper():
    assert _extract_json('boom {"code": "4001", "x": 1} tail') == {"code": "4001", "x": 1}
    assert _extract_json("no json") is None


def test_walk_error_follows_cause_chain():
    inner = RuntimeError("no route")
    inner.response = _FakeResponse(503, {"code": "x"})
    outer = RuntimeError("proxy failure")
    outer.__cause__ = inner
    status, body = _walk_error(outer)
    assert status == 503
    assert body == {"code": "x"}


class _FakeResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload
