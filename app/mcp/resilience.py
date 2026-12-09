"""Concurrency caps, token-bucket rate limits, circuit breaker and retry (M10).

Single-process / single-worker primitives only (asyncio). Key admin lockout is
persisted separately in SQLite; these in-memory controls protect upstream calls.
"""

from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass, field

from ..constants import (
    ERR_CIRCUIT_OPEN,
    ERR_GATEWAY_RATE_LIMIT,
    ERR_UPSTREAM_LIMITED,
)
from ..observability.errors import GatewayError


class TokenBucket:
    def __init__(self, rate_per_sec: float, burst: float) -> None:
        self.capacity = float(burst)
        self.tokens = float(burst)
        self.rate = rate_per_sec
        self.updated = time.monotonic()
        self.lock = asyncio.Lock()

    async def take(self, tokens: float = 1.0) -> tuple[bool, float]:
        async with self.lock:
            now = time.monotonic()
            self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            if self.tokens >= tokens:
                self.tokens -= tokens
                return True, 0.0
            retry_after = (tokens - self.tokens) / self.rate if self.rate > 0 else 1.0
            return False, retry_after


@dataclass
class CircuitBreaker:
    fail_threshold: int = 5
    cooldown_seconds: float = 30.0
    failures: int = 0
    opened_at: float | None = None
    last_probe: float = 0.0
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        # Half-open: after cooldown, let traffic probe the upstream again.
        return time.monotonic() - self.opened_at >= self.cooldown_seconds

    def retry_after(self) -> float:
        if self.opened_at is None:
            return 0.0
        return max(0.0, self.cooldown_seconds - (time.monotonic() - self.opened_at))

    async def record_success(self) -> None:
        async with self._lock:
            self.failures = 0
            self.opened_at = None

    async def record_failure(self) -> None:
        async with self._lock:
            self.failures += 1
            if self.failures >= self.fail_threshold:
                self.opened_at = time.monotonic()

    async def reset_if_probing(self) -> None:
        # Called after a successful half-open probe.
        await self.record_success()


class ResilienceHub:
    def __init__(
        self,
        *,
        global_concurrency: int = 4,
        per_tool_concurrency: int = 2,
        call_timeout: float = 12.0,
        connect_timeout: float = 5.0,
        oauth_rate_per_sec: float = 2.0,
        subject_rate_per_sec: float = 2.0,
    ) -> None:
        self.global_sem = asyncio.Semaphore(global_concurrency)
        self.per_tool_limit = per_tool_concurrency
        self._tool_sems: dict[str, asyncio.Semaphore] = {}
        self.call_timeout = call_timeout
        self.connect_timeout = connect_timeout
        self.breakers: dict[str, CircuitBreaker] = {}
        self.oauth_bucket = TokenBucket(oauth_rate_per_sec, burst=oauth_rate_per_sec * 2)
        # Per-account inbound budget (PRD-F17): trusted Google subjects are a
        # small fixed set, so one lazy token bucket per sub is bounded memory.
        self.subject_rate_per_sec = subject_rate_per_sec
        self._subject_buckets: dict[str, TokenBucket] = {}
        self._lock = asyncio.Lock()

    async def tool_semaphore(self, key: str) -> asyncio.Semaphore:
        async with self._lock:
            if key not in self._tool_sems:
                self._tool_sems[key] = asyncio.Semaphore(self.per_tool_limit)
            return self._tool_sems[key]

    async def breaker(self, service_id: str) -> CircuitBreaker:
        async with self._lock:
            if service_id not in self.breakers:
                self.breakers[service_id] = CircuitBreaker()
            return self.breakers[service_id]

    async def check_circuit(self, service_id: str, trace_id: str) -> None:
        br = await self.breaker(service_id)
        if not br.allow():
            raise GatewayError(
                ERR_CIRCUIT_OPEN,
                trace_id=trace_id,
                retry_after=br.retry_after(),
            )

    async def check_oauth_budget(self, trace_id: str) -> None:
        ok, retry_after = await self.oauth_bucket.take()
        if not ok:
            raise GatewayError(ERR_GATEWAY_RATE_LIMIT, trace_id=trace_id, retry_after=retry_after)

    async def check_subject_budget(self, subject: str, trace_id: str) -> None:
        """Account-level inbound rate limit for tool calls (PRD-F17)."""
        async with self._lock:
            bucket = self._subject_buckets.get(subject)
            if bucket is None:
                rate = self.subject_rate_per_sec
                bucket = TokenBucket(rate, burst=max(2, int(rate * 2)))
                self._subject_buckets[subject] = bucket
        ok, retry_after = await bucket.take()
        if not ok:
            raise GatewayError(ERR_GATEWAY_RATE_LIMIT, trace_id=trace_id, retry_after=retry_after)

    def jittered_backoff(self, retry_after: float | None) -> float:
        if retry_after:
            return min(retry_after, 5.0)
        return min(0.5 + random.uniform(0, 0.4), 1.5)

    def should_retry_once(self, error_code: str) -> bool:
        # Only idempotent reads; 429/timeout allowed once (design 9 / F09).
        return error_code in {ERR_UPSTREAM_LIMITED, "UPSTREAM_TIMEOUT"}
