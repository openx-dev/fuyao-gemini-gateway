"""F01: raw HTTP probe distinguishes endpoint (404) from auth (401/403) faults.

The MCP transport flattens every non-JSON error body into -32603, so the setup
wizard needs one plain HTTP POST that reads the real status code.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app.health.probes import raw_http_probe


class _StatusHandler(BaseHTTPRequestHandler):
    status = 404

    def do_POST(self):  # noqa: N802
        self.send_response(self.status)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"message":"error"}')

    def log_message(self, *args):  # silence test server output
        pass


@pytest.fixture
def status_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StatusHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


async def test_404_classified_as_endpoint_error(status_server):
    _StatusHandler.status = 404
    url = f"http://127.0.0.1:{status_server.server_address[1]}/mcp"
    r = await raw_http_probe(url, "some-key", timeout=5)
    assert r["http_status"] == 404
    assert r["category"] == "endpoint_not_found"
    assert "404" in r["hint"]


async def test_401_classified_as_auth_problem(status_server):
    _StatusHandler.status = 401
    url = f"http://127.0.0.1:{status_server.server_address[1]}/mcp"
    r = await raw_http_probe(url, "bad-key", timeout=5)
    assert r["category"] == "auth"
    assert "Key" in r["hint"]


async def test_429_classified_as_quota(status_server):
    _StatusHandler.status = 429
    url = f"http://127.0.0.1:{status_server.server_address[1]}/mcp"
    r = await raw_http_probe(url, "some-key", timeout=5)
    assert r["category"] == "quota"


async def test_connection_refused_classified_as_network():
    r = await raw_http_probe("http://127.0.0.1:1/mcp", "", timeout=1)
    assert r["http_status"] is None
    assert r["category"] == "network"
