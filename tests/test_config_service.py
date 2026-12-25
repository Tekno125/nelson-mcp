# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Tests for plugin.modules.core.services.config (ConfigService + ModuleConfigProxy)."""

import json
import os
import tempfile

import pytest

from plugin.modules.core.services.config import (
    ConfigService,
    ConfigAccessError,
    ModuleConfigProxy,
)
from plugin.framework.event_bus import EventBus


@pytest.fixture
def store():
    """The values a ConfigService has written.

    Config lives in the LibreOffice configuration registry, which does
    not exist outside LibreOffice. The service accepts a dict-like store
    to hold them instead, which is also what makes it testable.
    """
    return {}


@pytest.fixture
def config_svc(store):
    """ConfigService backed by an in-memory store (no UNO needed)."""
    return ConfigService(store=store)


@pytest.fixture
def manifest():
    """Sample manifest data."""
    return {
        "mcp": {
            "config": {
                "port": {
                    "type": "int",
                    "default": 8766,
                    "public": True,
                },
                "host": {
                    "type": "string",
                    "default": "localhost",
                    "public": True,
                },
                "ssl_key": {
                    "type": "string",
                    "default": "",
                    "public": False,
                },
            }
        },
        "chatbot": {
            "config": {
                "max_tool_rounds": {
                    "type": "int",
                    "default": 15,
                    "public": False,
                },
            }
        },
    }


class TestDefaults:
    def test_get_returns_default(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        assert config_svc.get("mcp.port") == 8766
        assert config_svc.get("mcp.host") == "localhost"

    def test_get_returns_none_for_unknown(self, config_svc):
        assert config_svc.get("nonexistent.key") is None

    def test_register_default(self, config_svc):
        config_svc.register_default("custom.key", 42)
        assert config_svc.get("custom.key") == 42


class TestSetGet:
    def test_set_and_get(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        config_svc.set("mcp.port", 9000)
        assert config_svc.get("mcp.port") == 9000

    def test_set_persists_to_the_store(self, config_svc, store, manifest):
        config_svc.set_manifest(manifest)
        config_svc.set("mcp.port", 9000)
        assert store["mcp.port"] == 9000

    def test_failed_single_write_raises_without_event(self, config_svc, manifest,
                                                      monkeypatch):
        config_svc.set_manifest(manifest)
        events = EventBus()
        received = []
        events.subscribe("config:changed", lambda **kw: received.append(kw))
        config_svc.set_events(events)
        monkeypatch.setattr(config_svc, "_registry_write", lambda *_a: False)
        with pytest.raises(RuntimeError, match="Failed to write config key"):
            config_svc.set("mcp.port", 9000)
        assert received == []

    def test_reset_uses_supplied_backup_snapshot(self, config_svc, manifest,
                                                store, monkeypatch):
        config_svc.set_manifest(manifest)
        config_svc.set("mcp.port", 9000)
        saved = {"mcp.port": 9000}
        config_svc.set("mcp.host", "changed-after-backup")
        reset = config_svc.reset_defaults(snapshot=saved)
        assert reset == saved
        assert store["mcp.port"] == 8766
        assert store["mcp.host"] == "changed-after-backup"

    def test_failed_batch_write_raises_without_event(self, config_svc, manifest,
                                                     monkeypatch):
        config_svc.set_manifest(manifest)
        events = EventBus()
        received = []
        events.subscribe("config:changed", lambda **kw: received.append(kw))
        config_svc.set_events(events)
        monkeypatch.setattr(config_svc, "_registry_write_node",
                            lambda *_a: False)
        with pytest.raises(RuntimeError, match="Failed to write config node"):
            config_svc.set_batch({"mcp.port": 9000},
                                 old_values={"mcp.port": 8766})
        assert received == []

    def test_remove(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        config_svc.set("mcp.port", 9000)
        config_svc.remove("mcp.port")
        assert config_svc.get("mcp.port") == 8766  # back to default

    def test_get_dict(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        config_svc.set("mcp.port", 9000)
        d = config_svc.get_dict()
        assert d["mcp.port"] == 9000


class TestAccessControl:
    def test_read_own_key_ok(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        assert config_svc.get("mcp.port", caller_module="mcp") == 8766

    def test_read_public_key_ok(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        assert config_svc.get("mcp.port", caller_module="chatbot") == 8766

    def test_read_private_key_denied(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        with pytest.raises(ConfigAccessError, match="cannot read private"):
            config_svc.get("mcp.ssl_key", caller_module="chatbot")

    def test_write_own_key_ok(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        config_svc.set("mcp.port", 9000, caller_module="mcp")
        assert config_svc.get("mcp.port") == 9000

    def test_write_other_key_denied(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        with pytest.raises(ConfigAccessError, match="cannot write"):
            config_svc.set("mcp.port", 9000, caller_module="chatbot")

    def test_no_caller_no_restriction(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        assert config_svc.get("mcp.ssl_key") == ""  # no caller = no check


class TestEvents:
    def test_config_changed_event(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        bus = EventBus()
        config_svc.set_events(bus)

        events = []
        bus.subscribe("config:changed", lambda **kw: events.append(kw))

        config_svc.set("mcp.port", 9000)
        assert len(events) == 1
        assert events[0]["key"] == "mcp.port"
        assert events[0]["value"] == 9000
        assert events[0]["old_value"] == 8766

    def test_no_event_when_value_unchanged(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        bus = EventBus()
        config_svc.set_events(bus)

        config_svc.set("mcp.port", 8766)  # same as default

        events = []
        bus.subscribe("config:changed", lambda **kw: events.append(kw))
        config_svc.set("mcp.port", 8766)
        assert events == []


class TestModuleConfigProxy:
    def test_auto_prefix(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        proxy = config_svc.proxy_for("mcp")
        assert proxy.get("port") == 8766

    def test_set_auto_prefix(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        proxy = config_svc.proxy_for("mcp")
        proxy.set("port", 9000)
        assert proxy.get("port") == 9000

    def test_cross_module_read_public(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        proxy = config_svc.proxy_for("chatbot")
        assert proxy.get("mcp.port") == 8766

    def test_cross_module_read_private_denied(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        proxy = config_svc.proxy_for("chatbot")
        with pytest.raises(ConfigAccessError):
            proxy.get("mcp.ssl_key")

    def test_default_fallback(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        proxy = config_svc.proxy_for("mcp")
        assert proxy.get("nonexistent", default="fallback") == "fallback"

    def test_remove(self, config_svc, manifest):
        config_svc.set_manifest(manifest)
        proxy = config_svc.proxy_for("mcp")
        proxy.set("port", 9000)
        proxy.remove("port")
        assert proxy.get("port") == 8766  # back to default


class TestResetDefaults:
    MANIFEST = {
        "mcp": {"config": {
            "port": {"type": "int", "default": 8766},
            "custom_endpoints": {"type": "string", "default": "[]"},
        }},
        "core": {"config": {
            "auto": {"type": "boolean", "default": True},
            "status": {"widget": "check"},
            "wipe": {"widget": "button", "action": "x:y"},
            "nodefault": {"type": "string", "widget": "text"},
        }},
    }

    def _svc(self, config_svc):
        config_svc.set_manifest(self.MANIFEST)
        return config_svc

    def test_pending_reset_lists_only_changed_keys(self, config_svc):
        svc = self._svc(config_svc)
        svc.set("mcp.port", 9000)
        svc.set("core.auto", True)  # already the default
        assert svc.pending_reset() == {"mcp.port": 9000}

    def test_reset_restores_defaults_and_returns_snapshot(
            self, config_svc, store):
        svc = self._svc(config_svc)
        svc.set("mcp.port", 9000)
        svc.set("mcp.custom_endpoints", '[{"name": "all"}]')
        snapshot = svc.reset_defaults()
        assert snapshot == {
            "mcp.port": 9000,
            "mcp.custom_endpoints": '[{"name": "all"}]',
        }
        assert svc.get("mcp.port") == 8766
        assert svc.get("mcp.custom_endpoints") == "[]"
        assert store["mcp.port"] == 8766

    def test_reset_is_noop_when_all_default(self, config_svc, store):
        svc = self._svc(config_svc)
        assert svc.pending_reset() == {}
        assert svc.reset_defaults() == {}
        assert store == {}  # untouched keys are never written

    def test_reset_skips_status_and_button_keys(self, config_svc, store):
        svc = self._svc(config_svc)
        store["core.status"] = "ok"
        store["core.wipe"] = "clicked"
        svc.set("mcp.port", 9000)
        assert svc.pending_reset() == {"mcp.port": 9000}
        svc.reset_defaults()
        assert store["core.status"] == "ok"
        assert store["core.wipe"] == "clicked"

    def test_reset_removes_stored_value_without_default(
            self, config_svc, store):
        svc = self._svc(config_svc)
        store["core.nodefault"] = "value"
        assert svc.pending_reset() == {"core.nodefault": "value"}
        svc.reset_defaults()
        assert "core.nodefault" not in store
        assert svc.get("core.nodefault") is None

    def test_reset_emits_one_batch_event(self, config_svc):
        svc = self._svc(config_svc)
        svc.set("mcp.port", 9000)
        svc.set("core.auto", False)
        bus = EventBus()
        svc.set_events(bus)
        events = []
        bus.subscribe("config:changed", lambda **kw: events.append(kw))
        svc.reset_defaults()
        assert len(events) == 1
        changes = {c["key"]: c for c in events[0]["changes"]}
        assert set(changes) == {"mcp.port", "core.auto"}
        assert changes["mcp.port"]["value"] == 8766
        assert changes["mcp.port"]["old_value"] == 9000
        assert changes["core.auto"]["value"] is True
