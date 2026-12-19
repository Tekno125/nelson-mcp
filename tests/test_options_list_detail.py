# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Dialog-local list_detail appends and preset creation (Options UI).

Creating an endpoint from a preset must append to the dialog's pending
list and refresh it immediately — without writing the registry — so
the entry is visible at once, is saved only by OK/Apply, and is
discarded by Cancel, exactly like the list's own Add button.
"""

import json
import logging
import sys
import types


def _dummy(name):
    return type(name, (object,), {})


def _ensure_uno_stubs():
    """Stub UNO modules when unavailable; return names created.

    The stubs exist only so options_handler can be imported at all.
    They are removed from sys.modules right after that import (see
    below): leaving a hollow ``uno`` module behind would make other
    code's ``import uno`` succeed and then fail on missing attributes
    instead of taking its no-UNO fallback path.
    """
    try:
        import uno  # noqa: F401
        from com.sun.star.awt import XActionListener  # noqa: F401
        return []
    except Exception:
        pass

    created = []

    def make(name, **attrs):
        module = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(module, key, value)
        sys.modules[name] = module
        created.append(name)
        return module

    class _Helper:
        def __getattr__(self, name):
            return lambda *args, **kwargs: None

    make("uno")
    make("unohelper", Base=_dummy("Base"), ImplementationHelper=_Helper)
    com = make("com")
    sun = make("com.sun")
    star = make("com.sun.star")
    awt = make("com.sun.star.awt",
               XContainerWindowEventHandler=_dummy(
                   "XContainerWindowEventHandler"),
               XActionListener=_dummy("XActionListener"),
               XItemListener=_dummy("XItemListener"),
               XAdjustmentListener=_dummy("XAdjustmentListener"))
    lang = make("com.sun.star.lang", XServiceInfo=_dummy("XServiceInfo"))
    com.sun = sun
    sun.star = star
    star.awt = awt
    star.lang = lang
    return created


_STUBBED_MODULES = _ensure_uno_stubs()

# options_handler attaches a FileHandler to the "nelson" logger at
# import time and sets propagate=False (its production log routing).
# Undo both after the import: otherwise every later caplog capture of
# nelson.* records in this process sees nothing.
_nelson_logger = logging.getLogger("nelson")
_handlers_before = list(_nelson_logger.handlers)
_propagate_before = _nelson_logger.propagate

import plugin.options_handler as options_handler  # noqa: E402

for _handler in list(_nelson_logger.handlers):
    if _handler not in _handlers_before:
        _nelson_logger.removeHandler(_handler)
        _handler.close()
_nelson_logger.propagate = _propagate_before

for _stub_name in _STUBBED_MODULES:
    sys.modules.pop(_stub_name, None)

import plugin.framework.dialogs as dialogs_mod  # noqa: E402
import plugin.modules.mcp as mcp_mod  # noqa: E402

EXISTING = {"name": "all", "path": "/mcp/all", "tools": "*"}
NEW_ITEM = {"name": "writer-compact", "path": "/mcp/writer/compact",
            "tools": "text_*", "compact": True}


class FakeListbox:
    def __init__(self):
        self.added = []
        self.selected = []

    def addItem(self, label, pos):
        self.added.append((label, pos))

    def selectItemPos(self, pos, state):
        self.selected.append((pos, state))


def make_handler(items):
    handler = object.__new__(options_handler.OptionsHandler)
    listbox = FakeListbox()
    calls = []
    state = options_handler._ListDetailState(
        items=list(items),
        item_fields={"name": {"widget": "text"},
                     "path": {"widget": "text"},
                     "tools": {"widget": "textarea"}},
        field_name="custom_endpoints",
        full_key="mcp.custom_endpoints",
        xWindow=object(),
    )
    state.selected_idx = 0 if state.items else -1
    handler._ld_states = {"mcp.custom_endpoints": state}
    handler._get_control = lambda window, ctrl_id: listbox
    handler._ld_save_current_detail = lambda state_, update_label=True: \
        calls.append(("save", state_.selected_idx))
    handler._ld_show_detail = lambda state_, idx: calls.append(("show", idx))
    handler._ld_get_item_label = lambda state_, item: item.get("name", "?")
    return handler, state, listbox, calls


# ── _ld_append_item ───────────────────────────────────────────────────

def test_append_item_refreshes_listbox_and_selects_new_entry():
    handler, state, listbox, calls = make_handler([EXISTING])
    result = handler._ld_append_item("mcp.custom_endpoints", NEW_ITEM)
    assert result == (1, True)
    assert state.items[-1] == NEW_ITEM
    assert listbox.added == [("writer-compact", 1)]
    assert listbox.selected == [(1, True)]
    assert state.selected_idx == 1
    # Current editor contents are saved before switching away.
    assert calls[0] == ("save", 0)
    assert ("show", 1) in calls


def test_append_duplicate_selects_existing_without_adding():
    handler, state, listbox, calls = make_handler([EXISTING])
    duplicate = {"name": "all", "path": "/mcp/all", "tools": "text_*"}
    result = handler._ld_append_item("mcp.custom_endpoints", duplicate)
    assert result == (0, False)
    assert len(state.items) == 1
    assert listbox.added == []
    assert listbox.selected == [(0, True)]
    assert state.selected_idx == 0


def test_append_same_path_different_name_is_still_duplicate():
    """Path is the endpoint's identity (its route): a second entry
    with the same path under another name must not be added."""
    handler, state, listbox, calls = make_handler([EXISTING])
    result = handler._ld_append_item(
        "mcp.custom_endpoints",
        {"name": "renamed", "path": "/mcp/all", "tools": "text_*"})
    assert result == (0, False)
    assert len(state.items) == 1
    assert listbox.added == []


def test_append_without_state_returns_none():
    handler = object.__new__(options_handler.OptionsHandler)
    handler._ld_states = {}
    assert handler._ld_append_item("mcp.custom_endpoints", NEW_ITEM) is None


# ── button dispatch context ───────────────────────────────────────────

def test_button_action_publishes_dialog_context(monkeypatch):
    seen = {}
    fake_mod = types.ModuleType("fake_actions_for_test")

    def act():
        seen["during"] = dialogs_mod.current_dialog()
        seen["during_via_options_handler"] = \
            options_handler.current_dialog()

    fake_mod.act = act
    monkeypatch.setitem(sys.modules, "fake_actions_for_test", fake_mod)

    handler_obj, window_obj = object(), object()
    listener = options_handler._ButtonActionListener(
        "fake_actions_for_test:act", handler=handler_obj, window=window_obj)
    listener.actionPerformed(None)

    assert seen["during"] == (handler_obj, window_obj)
    # The options_handler re-export delegates to the same shared
    # storage — this is what makes the context visible across the
    # two module instances LO creates for options_handler.py.
    assert seen["during_via_options_handler"] == (handler_obj, window_obj)
    assert dialogs_mod.current_dialog() == (None, None)
    assert options_handler.current_dialog() == (None, None)


# ── on_create_preset ──────────────────────────────────────────────────

class FakeCfg:
    def __init__(self, order, initial_endpoints="[]"):
        self._order = order
        self._initial = initial_endpoints
        self.sets = []

    def get(self, key, default=None):
        return {"preset": "all",
                "custom_endpoints": self._initial}.get(key, default)

    def set(self, key, value):
        self.sets.append((key, value))
        self._order.append("set")


class FakeDialogHandler:
    def __init__(self, order, result):
        self._order = order
        self._result = result
        self.appended = []

    def _ld_append_item(self, full_key, item):
        self.appended.append((full_key, item))
        self._order.append("append")
        return self._result


def run_create_preset(monkeypatch, dialog_handler, order=None,
                      initial_endpoints="[]"):
    order = [] if order is None else order
    cfg = FakeCfg(order, initial_endpoints)
    services = types.SimpleNamespace(
        config=types.SimpleNamespace(proxy_for=lambda name: cfg))

    fake_main = types.ModuleType("plugin.main")
    fake_main.get_services = lambda: services
    monkeypatch.setitem(sys.modules, "plugin.main", fake_main)

    fake_ctx_mod = types.ModuleType("plugin.framework.uno_context")
    fake_ctx_mod.get_ctx = lambda: None
    monkeypatch.setitem(
        sys.modules, "plugin.framework.uno_context", fake_ctx_mod)

    fake_dialogs = types.ModuleType("plugin.framework.dialogs")

    def fake_msgbox(ctx, title, message):
        order.append(("msgbox", message))

    fake_dialogs.msgbox = fake_msgbox
    fake_dialogs.current_dialog = (
        (lambda: (dialog_handler, object())) if dialog_handler
        else (lambda: (None, None)))
    monkeypatch.setitem(sys.modules, "plugin.framework.dialogs", fake_dialogs)

    mcp_mod.on_create_preset()
    return order, cfg


def test_create_preset_dialog_local_appends_without_saving(monkeypatch):
    order = []
    handler = FakeDialogHandler(order, (0, True))
    order, cfg = run_create_preset(monkeypatch, handler, order)

    assert cfg.sets == []  # nothing written to the registry
    assert handler.appended[0][0] == "mcp.custom_endpoints"
    item = handler.appended[0][1]
    assert item["tools"] == "*" and item["open_documents"] is True
    # Explicit from creation: the list label shows "True" right away
    # instead of waiting for a later save to materialize the key.
    assert item["enabled"] is True
    # Refresh (append) happens before the popup.
    assert [entry if isinstance(entry, str) else entry[0]
            for entry in order] == ["append", "msgbox"]
    assert "Click OK or Apply" in order[1][1]


def test_create_preset_dialog_duplicate_reports_existing(monkeypatch):
    handler = FakeDialogHandler([], (0, False))
    order, cfg = run_create_preset(monkeypatch, handler)
    assert cfg.sets == []
    assert "already in the Custom MCP Endpoints list" in order[-1][1]


def test_create_preset_fallback_writes_registry(monkeypatch):
    order, cfg = run_create_preset(monkeypatch, None)
    assert len(cfg.sets) == 1
    key, value = cfg.sets[0]
    assert key == "custom_endpoints"
    entries = json.loads(value)
    assert entries[-1]["name"] == "all"
    assert entries[-1]["open_documents"] is True
    assert entries[-1]["enabled"] is True
    assert "Reopen Options" in order[-1][1]


def test_create_preset_fallback_duplicate_path_writes_nothing(monkeypatch):
    existing = json.dumps(
        [{"name": "all", "path": "/mcp/all", "tools": "*",
          "enabled": True}])
    order, cfg = run_create_preset(
        monkeypatch, None, initial_endpoints=existing)
    assert cfg.sets == []
    assert "already registered" in order[-1][1]
