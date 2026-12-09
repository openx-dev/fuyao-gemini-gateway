"""Upstream MCP ProxyClient factory and per-service manager (M05).

Each of the four services gets an independent ProxyClient over Streamable HTTP.
The X-api-key is injected server side; incoming client headers (Authorization /
Cookie) are never forwarded (PRD-F07 / design 10.5 header isolation).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Any

from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.providers.proxy import ProxyClient, ProxyProvider
from fastmcp.server.transforms import Namespace

from ..config import Settings
from ..constants import SERVICE_IDS
from .resilience import ResilienceHub


class UpstreamManager:
    def __init__(self, settings: Settings, resilience: ResilienceHub) -> None:
        self.settings = settings
        self.resilience = resilience
        self._key = ""
        self._clients: dict[str, ProxyClient] = {}
        self._providers: dict[str, ProxyProvider] = {}
        self._lock = asyncio.Lock()

    def set_key(self, key: str) -> None:
        self._key = key

    def build_client(self, service_id: str, key: str | None = None) -> ProxyClient:
        url = self.settings.upstream_url(service_id)
        self.settings.assert_url_allowed(url)
        transport = StreamableHttpTransport(url, headers={"X-api-key": key or self._key})
        # forward_incoming_headers=False guarantees no Authorization/Cookie leak.
        return ProxyClient(transport, forward_incoming_headers=False)

    def get_client(self, service_id: str) -> ProxyClient:
        """Return a client, rebuilding after a key rotation."""
        if service_id not in self._clients:
            self._clients[service_id] = self.build_client(service_id)
        return self._clients[service_id]

    def get_provider(self, service_id: str) -> ProxyProvider:
        if service_id not in self._providers:
            # The factory builds a FRESH client per component call (the
            # ProxyProvider contract); the client context is entered/exited by
            # ProxyTool.run itself, so a cached long-lived instance is neither
            # needed nor safe under concurrent calls. Key rotation therefore
            # only has to update self._key.
            provider = ProxyProvider(
                lambda sid=service_id: self.build_client(sid),
                cache_ttl=self.settings.probe_interval_seconds,
            )
            # Global unique public name: "<service>_<original>".
            self._providers[service_id] = provider.wrap_transform(Namespace(service_id))
        return self._providers[service_id]

    def all_providers(self, enabled: set[str] | None = None) -> list[ProxyProvider]:
        ids = enabled if enabled is not None else SERVICE_IDS
        return [self.get_provider(sid) for sid in SERVICE_IDS if sid in ids]

    async def rebuild_all(self, new_key: str | None = None) -> None:
        """Apply a rotated key. Per-call clients pick it up automatically; only
        defensively close any clients cached for direct/admin use."""
        async with self._lock:
            old = list(self._clients.values())
            self._clients.clear()
            if new_key is not None:
                self._key = new_key
            for client in old:
                with contextlib.suppress(Exception):
                    await client.close()

    async def discover(self, service_id: str, key: str | None = None) -> list[Any]:
        """Raw tools/list against one upstream (admin/sync/rotate validation).

        Uses a short-lived connected client; never shares call auth context.
        """
        client = self.build_client(service_id, key)
        async with client:
            return await client.list_tools()

    async def close(self) -> None:
        for client in self._clients.values():
            with contextlib.suppress(Exception):
                await client.close()
        self._clients.clear()
        self._providers.clear()
