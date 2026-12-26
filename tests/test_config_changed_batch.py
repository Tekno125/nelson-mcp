# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Options-dialog batch saves (``changes=``) reach every module handler.

The dialog writes most fields as one batch event; Http/Debug/Tunnel
used to read only the single-key shape (``key=``), so live toggles
from the dialog silently did nothing until restart -- including the
HTTP access token and allowed origins.
"""

from types import SimpleNamespace

from plugin.framework import http_server
from plugin.framework.http_routes import HttpRouteRegistry
from plugin.modules.debug import DebugModule
from plugin.modules.http import HttpModule
from plugin.modules.tunnel import TunnelModule


class Cfg:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


def _services(cfg):
    return SimpleNamespace(config=SimpleNamespace(proxy_for=lambda name: cfg))


class FakeServer:
    def __init__(self, running):
        self._running = running

    def is_running(self):
        return self._running


def _http_module(cfg, server=None, config_api=False):
    events = []
    module = HttpModule.__new__(HttpModule)
    module.name = "http"
    module._services = _services(cfg)
    module._server = server
    module._config_api_registered = config_api
    module._start_server = lambda services: events.append("start")
    module._stop_server = lambda: events.append("stop")
    module._register_config_routes = lambda: events.append("register_routes")
    module._unregister_config_routes = lambda: events.append("unregister_routes")
    return module, events


def test_http_batch_enables_server(monkeypatch):
    monkeypatch.setattr(http_server, "set_allowed_origins", lambda v: None)
    monkeypatch.setattr(http_server, "set_auth_token", lambda v: None)
    module, events = _http_module(Cfg(enabled=True))
    module._on_config_changed(
        changes=[{"key": "http.enabled", "value": True, "old_value": False}])
    assert events == ["start"]


def test_http_batch_restarts_a_dead_handle():
    module, events = _http_module(Cfg(enabled=True), server=FakeServer(False))
    module._on_config_changed(changes=[{"key": "http.enabled", "value": True}])
    assert events == ["start"]


def test_http_batch_does_not_restart_a_running_server():
    module, events = _http_module(Cfg(enabled=True), server=FakeServer(True))
    module._on_config_changed(changes=[{"key": "http.enabled", "value": True}])
    assert events == []


def test_http_batch_applies_origins_token_and_config_api(monkeypatch):
    seen = {}
    monkeypatch.setattr(http_server, "set_allowed_origins",
                        lambda v: seen.__setitem__("origins", v))
    monkeypatch.setattr(http_server, "set_auth_token",
                        lambda v: seen.__setitem__("token", v))
    cfg = Cfg(enabled=False, allowed_origins="https://x.test",
              auth_token="sekret", host="localhost", enable_config_api=True)
    module, events = _http_module(cfg)
    module._on_config_changed(changes=[
        {"key": "http.allowed_origins", "value": "https://x.test"},
        {"key": "http.auth_token", "value": "sekret"},
        {"key": "http.enable_config_api", "value": True},
    ])
    assert seen == {"origins": "https://x.test", "token": "sekret"}
    assert events == ["register_routes"]


def test_http_single_key_and_unrelated_batch():
    module, events = _http_module(Cfg(enabled=True))
    module._on_config_changed(key="http.enabled")
    assert events == ["start"]
    module2, events2 = _http_module(Cfg(enabled=True))
    module2._on_config_changed(
        changes=[{"key": "writer.max_content_chars", "value": 5}])
    assert events2 == []


def test_debug_batch_toggles_routes():
    events = []
    module = DebugModule.__new__(DebugModule)
    module.name = "debug"
    module._services = _services(Cfg(enable_api=True))
    module._routes_registered = False
    module._register_routes = lambda services: events.append("register")
    module._unregister_routes = lambda services: events.append("unregister")
    module._on_config_changed(
        changes=[{"key": "debug.enable_api", "value": True}])
    assert events == ["register"]


def test_debug_api_is_not_registered_by_default():
    routes = HttpRouteRegistry()
    module = DebugModule()
    module.initialize(SimpleNamespace(
        config=SimpleNamespace(proxy_for=lambda _name: Cfg(enable_api=False)),
        http_routes=routes,
        events=SimpleNamespace(subscribe=lambda *_args, **_kwargs: None),
    ))
    assert routes.match("GET", "/api/debug") is None
    assert routes.match("POST", "/api/debug") is None


def test_tunnel_batch_restarts_once():
    calls = []
    manager = SimpleNamespace(
        stop_tunnel=lambda: calls.append("stop"),
        start_tunnel=lambda: calls.append("start"))
    module = TunnelModule.__new__(TunnelModule)
    module.name = "tunnel"
    module._services = _services(Cfg(auto_start=True))
    module._manager = manager
    module._on_config_changed(changes=[
        {"key": "tunnel.auto_start", "value": True},
        {"key": "tunnel.provider", "value": "bore"},
    ])
    assert calls == ["stop", "start"]
