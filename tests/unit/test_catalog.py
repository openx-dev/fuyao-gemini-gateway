"""Unit: canonical tool identity, naming, risk classification."""

from __future__ import annotations

from app.catalog.discovery import classify_risk, public_name, schema_hash, tool_id


def test_identities_deterministic():
    tid1 = tool_id("meta", "get_meta_tickers_search")
    tid2 = tool_id("meta", "get_meta_tickers_search")
    assert tid1 == tid2 and len(tid1) == 64
    assert tool_id("a_share", "get_meta_tickers_search") != tid1


def test_public_name_namespacing():
    assert public_name("meta", "ping") == "meta_ping"
    assert public_name("a_share", "ping") == "a_share_ping"


def test_schema_hash_order_insensitive():
    h1 = schema_hash({"type": "object", "properties": {"a": {}}})
    h2 = schema_hash({"properties": {"a": {}}, "type": "object"})
    assert h1 == h2
    assert schema_hash({"type": "object", "properties": {"b": {}}}) != h1


def test_risk_classification_read_only_vs_review():
    assert classify_risk("get_a_share_prices_snapshot") == "READ_ONLY"
    assert classify_risk("get_meta_tickers_search") == "READ_ONLY"
    assert classify_risk("submit_order") == "REVIEW"
    assert classify_risk("create_backtest_task") == "REVIEW"
    assert classify_risk("delete_position") == "REVIEW"
