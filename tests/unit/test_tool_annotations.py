from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastmcp.tools.base import Tool

from app.constants import RISK_READ_ONLY, RISK_REVIEW
from app.policy.guards import GatewayPolicyMiddleware
from app.policy.service import ApprovedTool


def _tool(name: str) -> Tool:
    async def _fn(q: str) -> dict:
        return {}

    return Tool.from_function(_fn, name=name)


class _FakePolicy:
    def __init__(self, tools: dict[str, ApprovedTool]) -> None:
        self._tools = tools

    def public_names(self) -> set[str]:
        return set(self._tools)

    def get(self, name: str) -> ApprovedTool | None:
        return self._tools.get(name)


class _FakeAllowlist:
    async def is_allowed(self, sub: str | None) -> bool:
        return True

    async def remember_candidate(self, sub: str, email) -> None:
        pass


class _FakeAuditor:
    async def record(self, **kwargs) -> None:
        pass


def _middleware(policy: _FakePolicy) -> GatewayPolicyMiddleware:
    return GatewayPolicyMiddleware(
        policy=policy,
        allowlist=_FakeAllowlist(),
        auditor=_FakeAuditor(),
        resilience=SimpleNamespace(),
        published=lambda: True,
        subject_provider=lambda: "sub-1",
    )


@pytest.mark.asyncio
async def test_read_only_tools_get_skippable_annotations() -> None:
    ro = ApprovedTool(
        tool_id="t1",
        service_id="index",
        original_name="snapshot",
        public_name="index_snapshot",
        schema_sha256="h1",
        input_schema={},
        risk_level=RISK_READ_ONLY,
    )
    rw = ApprovedTool(
        tool_id="t2",
        service_id="svc",
        original_name="order",
        public_name="svc_order",
        schema_sha256="h2",
        input_schema={},
        risk_level=RISK_REVIEW,
    )
    tools = [_tool("index_snapshot"), _tool("svc_order"), _tool("hidden_tool")]
    mw = _middleware(_FakePolicy({"index_snapshot": ro, "svc_order": rw}))

    ctx = SimpleNamespace(message=SimpleNamespace(name="list"))
    result = await mw.on_list_tools(ctx, lambda _c: _anext(tools))

    by_name = {t.name: t for t in result}
    assert set(by_name) == {"index_snapshot", "svc_order"}
    assert by_name["index_snapshot"].annotations.read_only_hint is True
    assert by_name["index_snapshot"].annotations.destructive_hint is False
    assert by_name["index_snapshot"].annotations.idempotent_hint is True
    # REVIEW-class tools must never claim to be read-only.
    assert by_name["svc_order"].annotations.read_only_hint is None


async def _anext(items):
    return items
