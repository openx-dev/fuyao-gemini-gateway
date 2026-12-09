"""Unit: token bucket, circuit breaker, retry/backoff policy."""

from __future__ import annotations

import time

import pytest

from app.constants import ERR_GATEWAY_RATE_LIMIT, ERR_UPSTREAM_LIMITED
from app.mcp.resilience import CircuitBreaker, ResilienceHub, TokenBucket
from app.observability.errors import GatewayError


async def test_token_bucket_burst_then_refill():
    bucket = TokenBucket(rate_per_sec=10, burst=2)
    ok1, _ = await bucket.take()
    ok2, _ = await bucket.take()
    ok3, retry_after = await bucket.take()
    assert (ok1, ok2) == (True, True)
    assert ok3 is False and retry_after > 0
    time.sleep(0.25)
    ok4, _ = await bucket.take()
    assert ok4 is True


async def test_circuit_opens_after_threshold_and_half_opens():
    br = CircuitBreaker(fail_threshold=3, cooldown_seconds=0.2)
    assert br.allow()
    for _ in range(3):
        await br.record_failure()
    assert not br.allow()
    assert br.retry_after() > 0
    time.sleep(0.22)
    assert br.allow()  # half-open probe allowed
    await br.record_success()
    assert br.allow()


async def test_hub_rate_limit_budget_raises_gateway_error():
    hub = ResilienceHub(oauth_rate_per_sec=1.0)
    # burst = rate*2 = 2 -> drain it
    for _ in range(2):
        await hub.check_oauth_budget("t")
    with pytest.raises(GatewayError) as ei:
        await hub.check_oauth_budget("t")
    assert ei.value.code == ERR_GATEWAY_RATE_LIMIT


def test_retry_policy_only_idempotent_limited_or_timeout():
    hub = ResilienceHub()
    assert hub.should_retry_once(ERR_UPSTREAM_LIMITED)
    assert hub.should_retry_once("UPSTREAM_TIMEOUT")
    assert not hub.should_retry_once("UPSTREAM_UNAUTHORIZED")
    assert not hub.should_retry_once("INPUT_INVALID")


def test_jittered_backoff_bounded():
    hub = ResilienceHub()
    for _ in range(50):
        b = hub.jittered_backoff(None)
        assert 0.5 <= b < 1.0
    assert hub.jittered_backoff(0.2) <= 0.2
    assert hub.jittered_backoff(10) <= 5.0
