"""Unit: freshness metadata keeps query time separate from market-data time."""

from __future__ import annotations

from app.observability.timeutil import (
    freshness_metadata,
    parse_iso,
    to_shanghai,
    utcnow_iso,
)


def test_freshness_metadata_distinguishes_times():
    meta = freshness_metadata("trace_x", "a_share")
    assert "responded_at" in meta and "requested_at" in meta
    assert meta["trace_id"] == "trace_x"
    assert "非行情时间" in meta["time_note"]
    # business time field is deliberately not synthesised here
    assert "data_time" not in meta


def test_parse_and_format():
    dt = parse_iso("2026-10-09T07:00:00+00:00")
    assert dt is not None
    sh = to_shanghai(dt)
    assert sh.startswith("2026-10-09 15:00:00 +0800")
    assert parse_iso("garbage") is None
    assert parse_iso(utcnow_iso()) is not None
