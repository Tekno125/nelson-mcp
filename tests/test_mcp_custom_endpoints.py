# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Custom endpoint registration from stored config.

An endpoint whose tool lines are empty (or whose path is not under
/mcp/, or which is disabled) is skipped — no route is registered, so
clients get the HTTP layer's 404. These checks pin both halves of that
contract: valid entries register POST/GET/DELETE routes, skipped ones
register nothing and say why in the log instead of failing silently.
"""

import json
import logging
import pathlib
from types import SimpleNamespace

from plugin.framework.service_registry import ServiceRegistry
from plugin.framework.tool_registry import ToolRegistry
from plugin.modules.mcp import MCPModule, _write_reset_backup


class FakeRoutes:
    def __init__(self):
        self.added = []

    def add(self, method, path, handler, raw=False):
        self.added.append((method, path, handler))

    def add_many(self, routes):
        self.added.extend((method, path, handler)
                          for method, path, handler, _raw, _main in routes)

    def remove(self, method, path):
        pass

    def paths(self):
        return {(method, path) for method, path, _ in self.added}


class FakeConfigProxy:
    def __init__(self, endpoints_json):
        self._value = endpoints_json

    def get(self, key, default=None):
        if key == "custom_endpoints":
            return self._value
        return default


class FakeServices:
    def __init__(self, endpoints, routes):
        self.config = SimpleNamespace(
            proxy_for=lambda name: FakeConfigProxy(json.dumps(endpoints)))
        self.http_routes = routes
        self.tools = ToolRegistry(ServiceRegistry())

    def get(self, name):
        return None


def register(endpoints):
    routes = FakeRoutes()
    module = SimpleNamespace(name="mcp", _custom_routes=[],
                             _open_documents_endpoints=False)
    MCPModule._register_custom_endpoints(
        module, FakeServices(endpoints, routes))
    return module, routes


ALL_ENTRY = {
    "name": "all", "path": "/mcp/all", "enabled": True,
    "open_documents": True, "tools": "*",
}


def test_all_preset_entry_registers_open_documents_handler():
    module, routes = register([ALL_ENTRY])
    assert routes.paths() == {
        ("POST", "/mcp/all"), ("GET", "/mcp/all"), ("DELETE", "/mcp/all")}
    # routes.add receives bound methods; __self__ is the handler.
    handler = routes.added[0][2].__self__
    assert handler.open_documents
    assert handler._allows("text_read")
    assert handler._allows("calc_sheet")
    assert module._open_documents_endpoints


def test_empty_tools_endpoint_is_skipped_with_warning(caplog):
    entry = {
        "name": "compact", "path": "/mcp/writer/compact",
        "enabled": True, "compact": True, "tools": "",
    }
    with caplog.at_level(logging.WARNING, logger="nelson.mcp"):
        _, routes = register([entry])
    assert routes.added == []
    assert "no tool lines" in caplog.text
    assert "/mcp/writer/compact" in caplog.text


def test_bad_path_and_disabled_are_skipped_with_warnings(caplog):
    entries = [
        {"name": "bad", "path": "/writer", "enabled": True,
         "tools": "*"},
        {"name": "off", "path": "/mcp/off", "enabled": False,
         "tools": "text_*"},
    ]
    with caplog.at_level(logging.WARNING, logger="nelson.mcp"):
        _, routes = register(entries)
    assert routes.added == []
    assert "must start with /mcp/" in caplog.text
    assert "disabled" in caplog.text


def test_duplicate_paths_register_only_once(caplog):
    """Two entries with the same path are one endpoint: the second is
    skipped with a warning instead of registering the route twice."""
    entries = [ALL_ENTRY, dict(ALL_ENTRY, name="all-again")]
    with caplog.at_level(logging.WARNING, logger="nelson.mcp"):
        module, routes = register(entries)
    assert routes.paths() == {
        ("POST", "/mcp/all"), ("GET", "/mcp/all"), ("DELETE", "/mcp/all")}
    assert module._custom_routes == ["/mcp/all"]
    assert "duplicate" in caplog.text
    assert "already registered" in caplog.text


def test_mixed_config_registers_only_valid_entries(caplog):
    entries = [
        ALL_ENTRY,
        {"name": "compact", "path": "/mcp/writer/compact",
         "enabled": True, "compact": True, "tools": "# only a comment"},
    ]
    with caplog.at_level(logging.WARNING, logger="nelson.mcp"):
        module, routes = register(entries)
    assert routes.paths() == {
        ("POST", "/mcp/all"), ("GET", "/mcp/all"), ("DELETE", "/mcp/all")}
    assert module._custom_routes == ["/mcp/all"]
    assert "no tool lines" in caplog.text


def test_malformed_entries_are_skipped_without_stopping_valid_ones(caplog):
    entries = [
        ALL_ENTRY,
        "junk",
        {"name": "intpath", "path": 123, "enabled": True, "tools": "*"},
        {"name": "strdisabled", "path": "/mcp/off", "enabled": "false",
         "tools": "*"},
        {"name": "listtools", "path": "/mcp/list-tools", "enabled": True,
         "tools": ["text_*"]},
        {"name": "spacepath", "path": "/mcp/bad path", "enabled": True,
         "tools": "*"},
    ]
    with caplog.at_level(logging.WARNING, logger="nelson.mcp"):
        module, routes = register(entries)
    assert routes.paths() == {
        ("POST", "/mcp/all"), ("GET", "/mcp/all"), ("DELETE", "/mcp/all"),
        ("POST", "/mcp/list-tools"), ("GET", "/mcp/list-tools"),
        ("DELETE", "/mcp/list-tools")}
    assert module._custom_routes == ["/mcp/all", "/mcp/list-tools"]
    assert module._open_documents_endpoints
    assert "not an object" in caplog.text
    assert "disabled" in caplog.text


def test_malformed_json_config_is_logged_not_silent(caplog):
    routes = FakeRoutes()
    module = SimpleNamespace(name="mcp", _custom_routes=[],
                             _open_documents_endpoints=False)
    services = SimpleNamespace(
        http_routes=routes,
        config=SimpleNamespace(
            proxy_for=lambda name: SimpleNamespace(
                get=lambda key, default=None: "{oops")))
    with caplog.at_level(logging.WARNING, logger="nelson.mcp"):
        MCPModule._register_custom_endpoints(module, services)
    assert routes.added == []
    assert "malformed mcp.custom_endpoints" in caplog.text


def test_half_registered_entry_is_rolled_back():
    class FlakyRoutes(FakeRoutes):
        def __init__(self):
            super().__init__()
            self.removed = []

        def add(self, method, path, handler, raw=False):
            if path == "/mcp/boom" and method == "GET":
                raise RuntimeError("boom")
            super().add(method, path, handler, raw=raw)

        def add_many(self, route_group):
            if any(path == "/mcp/boom" and method == "GET"
                   for method, path, *_rest in route_group):
                raise RuntimeError("boom")
            super().add_many(route_group)

        def remove(self, method, path):
            self.removed.append((method, path))
            self.added = [a for a in self.added
                          if (a[0], a[1]) != (method, path)]

    routes = FlakyRoutes()
    module = SimpleNamespace(name="mcp", _custom_routes=[],
                             _open_documents_endpoints=False)
    services = FakeServices([
        {"name": "boom", "path": "/mcp/boom", "enabled": True,
         "open_documents": True, "tools": "*"},
        ALL_ENTRY,
    ], routes)
    MCPModule._register_custom_endpoints(module, services)
    assert ("POST", "/mcp/boom") not in routes.removed
    assert all(path != "/mcp/boom" for _m, path in routes.paths())
    assert module._custom_routes == ["/mcp/all"]
    # The failed entry's open_documents flag must not leak into state.
    assert module._open_documents_endpoints is True  # from ALL_ENTRY only


def test_write_reset_backup_saves_changed_values_as_json(tmp_path):
    """The reset button snapshots changed values before overwriting
    them; the file lands in the given directory with a timestamped
    nelson-config-backup name."""
    path = _write_reset_backup(
        {"mcp.port": 9000, "mcp.custom_endpoints": "[]"},
        directory=str(tmp_path))
    saved = pathlib.Path(path)
    assert saved.name.startswith("nelson-config-backup-")
    assert saved.suffix == ".json"
    assert json.loads(saved.read_text(encoding="utf-8")) == {
        "mcp.custom_endpoints": "[]", "mcp.port": 9000}


def test_write_reset_backup_never_overwrites_existing_file(tmp_path, monkeypatch):
    from datetime import datetime
    import plugin.modules.mcp as mcp_module

    class FixedDateTime:
        @classmethod
        def now(cls):
            return datetime(2026, 12, 25, 12, 0, 0)

    monkeypatch.setattr(mcp_module, "datetime", FixedDateTime)
    first = _write_reset_backup({"mcp.port": 9000}, str(tmp_path))
    second = _write_reset_backup({"mcp.port": 9001}, str(tmp_path))
    assert first != second
    assert json.loads(pathlib.Path(first).read_text()) == {"mcp.port": 9000}
    assert json.loads(pathlib.Path(second).read_text()) == {"mcp.port": 9001}
