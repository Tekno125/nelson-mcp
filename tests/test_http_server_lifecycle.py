# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""HTTP server start/stop races and socket lifecycle.

Deterministic interleavings (events/barriers, no timing luck):
- a stop finishing after a concurrent start must not null the handle
  to the new running server (phantom listener);
- a stop requested while a start is still binding must not be lost;
- a failed SSL wrap must not leak the bound listening socket;
- a dead serve loop must free its socket for the next start.
"""

import io
import threading
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from plugin.framework import http_server as hs
from plugin.framework.http_routes import HttpRouteRegistry
from plugin.modules.http import HttpModule
from plugin.modules.http import ssl_certs
from plugin.modules.mcp import MCPModule


class Cfg:
    def get(self, key, default=None):
        return {"port": 8766, "host": "localhost"}.get(key, default)


def _services():
    return SimpleNamespace(
        config=SimpleNamespace(proxy_for=lambda name: Cfg()),
        events=None)


def _module():
    module = HttpModule.__new__(HttpModule)
    module.name = "http"
    module._services = _services()
    module._server = None
    module._start_lock = threading.Lock()
    module._registry = None
    return module


class FakeServer:
    def __init__(self, running=True, on_stop=None):
        self._running = running
        self.on_stop = on_stop
        self.stopped = False

    def is_running(self):
        return self._running

    def stop(self):
        # Mirror HttpServer.stop(): _running flips before shutdown blocks.
        self._running = False
        if self.on_stop:
            self.on_stop()
        self.stopped = True

    def get_status(self):
        return {"port": 8766, "host": "localhost",
                "url": "http://localhost:8766"}


def _fake_http_server_class(on_start=None):
    class FakeHttpServer:
        def __init__(self, **_kwargs):
            self._running = False
            self.stopped = False

        def start(self):
            if on_start:
                on_start()
            self._running = True

        def is_running(self):
            return self._running

        def stop(self):
            self._running = False
            self.stopped = True

        def get_status(self):
            return {"port": 8766, "host": "localhost",
                    "url": "http://localhost:8766"}

    return FakeHttpServer


def test_stop_completing_after_concurrent_start_keeps_new_handle():
    stop_entered = threading.Event()
    stop_release = threading.Event()
    old = FakeServer(True, on_stop=lambda: (stop_entered.set(),
                                            stop_release.wait(10)))
    module = _module()
    module._server = old
    stopper = threading.Thread(target=module._stop_server, daemon=True)
    stopper.start()
    assert stop_entered.wait(5)

    starter = threading.Thread(
        target=lambda: module._start_server(_services()), daemon=True)
    with patch.object(hs, "HttpServer", _fake_http_server_class()):
        starter.start()
        # The start must wait for the lock the stop holds; give it a
        # moment to reach the lock, then let the old stop finish.
        threading.Event().wait(0.2)
        stop_release.set()
        stopper.join(timeout=10)
        starter.join(timeout=10)

    assert module._server is not None
    assert module._server.is_running()
    module._server.stop()


def test_stop_requested_during_bind_is_not_lost():
    bind_entered = threading.Event()
    bind_release = threading.Event()

    def slow_bind():
        bind_entered.set()
        bind_release.wait(10)

    module = _module()
    with patch.object(hs, "HttpServer",
                      _fake_http_server_class(on_start=slow_bind)):
        starter = threading.Thread(
            target=lambda: module._start_server(_services()), daemon=True)
        starter.start()
        assert bind_entered.wait(5)
        stopper = threading.Thread(target=module._stop_server, daemon=True)
        stopper.start()
        threading.Event().wait(0.2)   # stop is queued on the lock now
        bind_release.set()
        starter.join(timeout=10)
        stopper.join(timeout=10)

    # The stop arrived after the start began, so it applies after it:
    # nothing is left running behind the caller's back.
    assert module._server is None


def test_ssl_wrap_failure_closes_the_bound_socket():
    class FakeSockServer:
        def __init__(self):
            self.socket = object()
            self.closed = False

        def server_close(self):
            self.closed = True

    class BoomCtx:
        def wrap_socket(self, _sock, server_side=True):
            raise RuntimeError("cert boom")

    fake = FakeSockServer()
    srv = hs.HttpServer(route_registry=None, port=8766, host="localhost",
                        use_ssl=True, auth_token="")
    with patch.object(hs.HttpServer, "_bind", return_value=fake), \
            patch.object(ssl_certs, "ensure_certs", return_value=("c", "k")), \
            patch.object(ssl_certs, "create_ssl_context",
                         return_value=BoomCtx()):
        with pytest.raises(RuntimeError, match="cert boom"):
            srv.start()
    assert fake.closed is True
    assert srv._server is None
    assert srv._running is False


def test_failed_bind_does_not_publish_globals(monkeypatch):
    seen = []
    monkeypatch.setattr(hs, "set_allowed_origins",
                        lambda v: seen.append(("origins", v)))
    monkeypatch.setattr(hs, "set_auth_token",
                        lambda v: seen.append(("token", v)))
    srv = hs.HttpServer(route_registry=None, port=8766, host="localhost",
                        auth_token="t")
    with patch.object(hs.HttpServer, "_bind",
                      side_effect=OSError(98, "in use")):
        with pytest.raises(OSError):
            srv.start()
    assert seen == []


def test_dead_serve_loop_frees_its_socket():
    class DyingServer:
        def __init__(self):
            self.closed = False

        def serve_forever(self):
            raise RuntimeError("accept boom")

        def server_close(self):
            self.closed = True

    dying = DyingServer()
    srv = hs.HttpServer(route_registry=None, port=8766, host="localhost")
    srv._server = dying
    srv._running = True
    srv._run()
    assert srv._running is False
    assert dying.closed is True


class _FakeHandler:
    def __init__(self, headers, body):
        self.headers = headers
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.sent = []

    def send_response(self, code):
        self.sent.append(code)

    def send_header(self, *_a):
        pass

    def end_headers(self):
        pass


def test_read_json_body_rejects_bad_content_length_without_reading():
    for cl in ("abc", "-5", str(hs.MAX_BODY_BYTES + 1)):
        handler = _FakeHandler({"Content-Length": cl}, b'{"a": 1}')
        assert hs.read_json_body(handler) is None
        assert handler.sent == [400]
        assert handler.rfile.tell() == 0


def test_read_json_body_rejects_non_utf8_and_parses_valid():
    handler = _FakeHandler({"Content-Length": "3"}, b"\xff\xfe\x00")
    assert hs.read_json_body(handler) is None
    assert handler.sent == [400]

    body = b'{"a": 1}'
    handler = _FakeHandler({"Content-Length": str(len(body))}, body)
    assert hs.read_json_body(handler) == {"a": 1}
    assert handler.sent == []


def test_config_api_routes_are_dispatched_on_main_thread():
    registry = HttpRouteRegistry()
    module = HttpModule.__new__(HttpModule)
    module._registry = registry

    module._register_config_routes()

    assert registry.match("GET", "/api/config").main_thread is True
    assert registry.match("POST", "/api/config").main_thread is True


def test_unregistering_mcp_restores_the_plain_health_route():
    routes = HttpRouteRegistry()
    routes.add("GET", "/health", hs.plain_health)
    # MCP takes /health over while registered (see _register_routes).
    routes.remove("GET", "/health")
    routes.add("GET", "/health", lambda *a: None, raw=True)

    module = SimpleNamespace(
        _custom_routes=[], _routes_registered=True, _protocol=object(),
        _unregister_custom_endpoints=lambda services: None)
    MCPModule._unregister_routes(
        module, SimpleNamespace(http_routes=routes))

    route = routes.match("GET", "/health")
    assert route is not None
    assert route.handler is hs.plain_health
    status, data = hs.plain_health(None, None, None)
    assert status == 200 and data["status"] == "healthy"
