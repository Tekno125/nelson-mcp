# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Config changes from the Options dialog reach the MCP module.

The dialog saves most fields as a batch (``changes=``), while a list_detail
page writes one key (``key=``). Both must refresh custom endpoints without a
restart.
"""

from types import SimpleNamespace

from plugin.modules.mcp import MCPModule, _flag


class ConfigProxy:
    def __init__(self, enabled=True):
        self.values = {"enabled": enabled}

    def get(self, key, default=None):
        return self.values.get(key, default)


def _module(enabled=True):
    events = []
    cfg = ConfigProxy(enabled)
    module = SimpleNamespace(
        name="mcp",
        _routes_registered=True,
        _custom_routes=["/mcp/old"],
        _open_documents_endpoints=False,
        _services=SimpleNamespace(
            http_routes=SimpleNamespace(remove=lambda *_a: None),
            config=SimpleNamespace(proxy_for=lambda _name: cfg)),
        _register_routes=lambda services: events.append("register_routes"),
        _unregister_routes=lambda services: events.append("unregister_routes"),
        _register_custom_endpoints=lambda services: events.append(
            "register_custom"),
    )
    return module, events


def test_batch_from_options_refreshes_custom_endpoints():
    module, events = _module()
    MCPModule._on_config_changed(
        module,
        changes=[{"key": "mcp.custom_endpoints", "value": "[]",
                  "old_value": None}])
    assert events == ["register_custom"]


def test_single_key_still_refreshes_custom_endpoints():
    module, events = _module()
    MCPModule._on_config_changed(module, key="mcp.custom_endpoints")
    assert events == ["register_custom"]


def test_other_module_batch_is_ignored():
    module, events = _module()
    MCPModule._on_config_changed(
        module, changes=[{"key": "writer.max_content_chars", "value": 100}])
    assert events == []


def test_disabling_from_options_uses_batch_shape():
    module, events = _module(enabled=False)
    MCPModule._on_config_changed(
        module, changes=[{"key": "mcp.enabled", "value": False,
                          "old_value": True}])
    assert events == ["unregister_routes"]


def test_legacy_expose_all_is_still_read():
    endpoints = [{
        "name": "old", "path": "/mcp/old", "enabled": True,
        "expose_all": "true", "tools": "text_*",
    }]
    assert _flag(endpoints[0].get("open_documents",
                                  endpoints[0].get("expose_all", False)))
    endpoints[0]["open_documents"] = False
    assert not _flag(endpoints[0].get("open_documents",
                                      endpoints[0].get("expose_all", False)))
