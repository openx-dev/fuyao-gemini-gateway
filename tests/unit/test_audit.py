"""Unit: sensitive-data redaction and safe argument digests."""

from __future__ import annotations

import json

from app.observability.audit import (
    new_trace_id,
    redact,
    safe_args_digest,
    sha256_text,
    stable_hash,
)


def test_redact_nested_sensitive_keys():
    payload = {
        "code": "600519.SH",
        "fuyao_api_key": "sk-secret-123",
        "nested": {"Authorization": "Bearer abc", "ok": 1},
        "items": [{"client_secret": "s"}, {"date": "2026-10-09"}],
    }
    out = redact(payload)
    assert out["code"] == "600519.SH"
    assert out["fuyao_api_key"] == "***REDACTED***"
    assert out["nested"]["Authorization"] == "***REDACTED***"
    assert out["items"][0]["client_secret"] == "***REDACTED***"
    assert out["items"][1]["date"] == "2026-10-09"


def test_redact_bearer_in_free_text():
    assert redact("Bearer ya29.abcdef") == "***REDACTED***"
    assert redact("sk-live-1234") == "***REDACTED***"
    assert redact("贵州茅台") == "贵州茅台"


def test_safe_args_digest_keeps_only_allowlist():
    digest = json.loads(
        safe_args_digest(
            {
                "code": "600519.SH",
                "fuyao_api_key": "sk-should-not-appear",
                "start_date": "2026-10-01",
            }
        )
    )
    assert digest["safe"] == {"code": "600519.SH", "start_date": "2026-10-01"}
    assert digest["arg_count"] == 3
    assert "sk-should-not-appear" not in json.dumps(digest)
    assert digest["args_sha256"] == sha256_text(
        json.dumps(
            {
                "code": "600519.SH",
                "fuyao_api_key": "sk-should-not-appear",
                "start_date": "2026-10-01",
            },
            ensure_ascii=False,
            sort_keys=True,
            default=str,
        )
    )


def test_trace_and_stable_hash():
    t = new_trace_id()
    assert t.startswith("trace_") and len(t) == 38
    assert stable_hash("sub-1") == stable_hash("sub-1")
    assert stable_hash("sub-1") != stable_hash("sub-2")
    assert "sub-1" not in stable_hash("sub-1")
