"""Shared fixtures for the Python example tests."""

import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest


@pytest.fixture
def record_requests():
    """Start local HTTP servers that record each request's Authorization header."""
    servers = []

    def start() -> tuple[int, list[str | None]]:
        seen: list[str | None] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append(self.headers.get("Authorization"))
                self.send_error(502)

            do_GET = do_POST

            def log_message(self, *_args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return server.server_port, seen

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def proxied_stack(record_requests, monkeypatch):
    """Run a fake local stack with HTTP_PROXY pointing at a second server."""
    stack_port, stack_seen = record_requests()
    proxy_port, proxy_seen = record_requests()
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{proxy_port}")
    return f"http://127.0.0.1:{stack_port}/mcp/", stack_seen, proxy_seen
