# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Pure-Python checks for the direct character-formatting tools.

UNO behaviour is verified by the smoke script against a live document;
these tests only cover the readable-name mapping, validation and the
direct-vs-style split used by Clone Formatting.
"""

import pytest

from plugin.modules.writer import ops
from plugin.modules.writer import char_format_support as s
from plugin.modules.writer.tools import char_format as t


class FakeState:
    def __init__(self, value):
        self.value = value


class FakeRange:
    def __init__(self, values, states=None, supported=None, fail_on=None):
        self.values = dict(values)
        self.states = states or {}
        self.supported = supported
        self.fail_on = set(fail_on or ())

    def getPropertySetInfo(self):
        supported = self.supported

        class Info:
            def hasPropertyByName(self, name):
                return supported is None or name in supported

        return Info()

    def getPropertyValue(self, name):
        return self.values[name]

    def setPropertyValue(self, name, value):
        if name in self.fail_on:
            raise RuntimeError("cannot set %s" % name)
        self.values[name] = value

    def getPropertyState(self, name):
        if self.supported is not None and name not in self.supported:
            raise KeyError(name)
        if name in self.states:
            return FakeState(self.states[name])
        return FakeState("DEFAULT_VALUE")

    def setPropertyToDefault(self, name):
        if name in self.fail_on:
            raise RuntimeError("cannot reset %s" % name)
        self.values.pop(name, None)


def test_uno_constant_maps():
    assert s.UNDERLINE["none"] == 0
    assert s.UNDERLINE["single"] == 1
    assert s.UNDERLINE["double_wave"] == 11
    assert s.STRIKE["none"] == 0
    assert s.STRIKE["single"] == 1
    assert s.STRIKE["x"] == 6
    # Writer's own superscript/subscript defaults.
    assert s.SCRIPT["super"] == (33, 58)
    assert s.SCRIPT["sub"] == (-8, 58)


def test_parse_color():
    assert s.parse_color("#1A2B3C") == 0x1A2B3C
    assert s.parse_color("ffffff") == 0xFFFFFF
    with pytest.raises(s.CharFormatError):
        s.parse_color("red")
    with pytest.raises(s.CharFormatError):
        s.parse_color("#12345")


def test_build_changes_apply():
    changes = s.build_changes({
        "underline": {"style": "double", "color": "#FF0000"},
        "strike": "single",
        "script": "super",
        "highlight": "#FFFF00",
    }, "apply")
    assert changes == (
        ("CharUnderline", 2),
        ("CharUnderlineHasColor", True),
        ("CharUnderlineColor", 0xFF0000),
        ("CharStrikeout", 1),
        ("CharEscapement", 33),
        ("CharEscapementHeight", 58),
        ("CharHighlight", 0xFFFF00),
    )


def test_build_changes_remove_and_get():
    reset = s.build_changes({"underline": None, "script": None,
                             "highlight": None}, "remove")
    assert reset == (
        ("CharUnderline", s.RESET),
        ("CharUnderlineHasColor", s.RESET),
        ("CharUnderlineColor", s.RESET),
        ("CharEscapement", s.RESET),
        ("CharEscapementHeight", s.RESET),
        ("CharHighlight", s.RESET),
    )
    assert s.build_changes({}, "get") == ()
    assert s.build_changes(None, "get") == ()


def test_build_changes_validation():
    with pytest.raises(s.CharFormatError, match="unknown character property"):
        s.build_changes({"bold": True}, "apply")
    with pytest.raises(s.CharFormatError, match="underline must be"):
        s.build_changes({"underline": "squiggle"}, "apply")
    with pytest.raises(s.CharFormatError, match="script must be"):
        s.build_changes({"script": "upper"}, "apply")
    with pytest.raises(s.CharFormatError, match="highlight must be"):
        s.build_changes({"highlight": "yellow"}, "apply")
    with pytest.raises(s.CharFormatError, match="action must be"):
        s.build_changes({"strike": "single"}, "toggle")


def test_read_state():
    rng = FakeRange({
        "CharUnderline": 1,
        "CharUnderlineHasColor": False,
        "CharUnderlineColor": -1,
        "CharStrikeout": 0,
        "CharEscapement": -8,
        "CharEscapementHeight": 58,
        "CharHighlight": 0xFFFF00,
    })
    state = s.read_state(rng)
    assert state["underline"] == "single"
    assert state["strike"] == "none"
    assert state["script"] == "sub"
    assert state["highlight"] == "#FFFF00"
    assert "underline_color" not in state


def test_properties_to_copy_skips_style_defaults():
    rng = FakeRange(
        {"CharWeight": 150.0, "CharColor": 0x112233, "CharHeight": 12.0},
        {"CharWeight": "DIRECT_VALUE", "CharColor": "DEFAULT_VALUE",
         "CharHeight": "AMBIGUOUS_VALUE"},
    )
    pairs = dict(s.properties_to_copy(rng))
    assert pairs.get("CharWeight") == 150.0
    assert "CharColor" not in pairs          # inherited from style
    assert pairs.get("CharHeight") == 12.0   # mixed -> copy current value


def test_tool_names_and_mutation_classification():
    assert t.TextCharFormat().name == "text_char_format"
    assert t.TextCloneFormat().name == "text_clone_format"
    assert t.TextClearFormat().name == "text_clear_format"
    fmt = t.TextCharFormat()
    assert fmt.detects_mutation(action="apply") is True
    assert fmt.detects_mutation(action="get") is False
    assert t.TextCloneFormat().detects_mutation() is True
    assert t.TextClearFormat().detects_mutation() is True


def test_resolve_ranges_refuses_mixing_offsets_with_paragraph_targets():
    # The schema/docstring always promised this refusal; the code used
    # to silently ignore the paragraph target instead.
    for spec in ({"start": 0, "end": 1, "paragraph_index": 0},
                 {"start": 0, "end": 1, "paragraph_indices": [1]},
                 {"start": 0, "end": 1, "locator": "paragraph:0"}):
        with pytest.raises(s.CharFormatError, match="cannot be combined"):
            s.resolve_ranges(None, spec)


def test_clone_resolves_all_targets_before_applying_any(monkeypatch):
    applied = []

    def fake_resolve(_ctx, _spec):
        return fake_resolve.results.pop(0)

    fake_resolve.results = [
        ([FakeRange({})], None),                                    # source
        ([FakeRange({})], None),                                    # target 1
        (None, {"status": "error", "message": "Paragraph 9999 not found.",
                "retryable": False}),                               # target 2
    ]
    monkeypatch.setattr(t, "_resolve", fake_resolve)
    monkeypatch.setattr(t, "_apply_changes",
                        lambda rng, pairs: applied.append(rng) or [])
    monkeypatch.setattr(s, "properties_to_copy",
                        lambda _rng: (("CharUnderline", 1),))

    result = t.TextCloneFormat().execute(
        None, source={}, targets=[{}, {}])
    assert result["status"] == "error"
    assert applied == []      # nothing applied before the failure


def test_char_format_preflights_all_ranges_before_applying(monkeypatch):
    target = FakeRange({}, supported={"CharUnderline"})
    monkeypatch.setattr(t, "_resolve", lambda _ctx, _spec: ([target], None))

    result = t.TextCharFormat().execute(
        None, action="apply", properties={"underline": "single"})

    assert result["status"] == "error"
    assert "nothing was changed" in result["message"]
    assert result["failed_properties"] == [{
        "target_index": 0,
        "property": "CharUnderlineHasColor",
        "message": "property is not supported by this range",
    }]
    assert target.values == {}


def test_char_format_reports_partial_setter_failure(monkeypatch):
    target = FakeRange({}, fail_on={"CharStrikeout"})
    monkeypatch.setattr(t, "_resolve", lambda _ctx, _spec: ([target], None))

    result = t.TextCharFormat().execute(
        None, action="apply",
        properties={"underline": "single", "strike": "single"})

    assert result["status"] == "partial"
    assert target.values["CharUnderline"] == s.UNDERLINE["single"]
    assert result["failed_properties"] == [{
        "property": "CharStrikeout",
        "message": "cannot set CharStrikeout",
        "target_index": 0,
    }]


def test_clone_reports_partial_setter_failure(monkeypatch):
    target = FakeRange({}, fail_on={"CharStrikeout"})
    monkeypatch.setattr(
        t, "_resolve", lambda _ctx, _spec: ([target], None))
    monkeypatch.setattr(s, "properties_to_copy", lambda _src: (
        ("CharUnderline", 1), ("CharStrikeout", 1)))

    result = t.TextCloneFormat().execute(
        None, source={}, targets=[{}])

    assert result["status"] == "partial"
    assert result["count"] == 1
    assert result["applied_targets"] == 0
    assert result["failed_properties"][0]["property"] == "CharStrikeout"


def test_clear_format_reports_reset_failure(monkeypatch):
    target = FakeRange(
        {"CharUnderline": 1},
        states={"CharUnderline": "DIRECT_VALUE"},
        fail_on={"CharUnderline"})
    monkeypatch.setattr(t, "_resolve", lambda _ctx, _spec: ([target], None))

    result = t.TextClearFormat().execute(None)

    assert result["status"] == "error"
    assert result["reset"] == 0
    assert result["failed_properties"] == [{
        "property": "CharUnderline",
        "message": "cannot reset CharUnderline",
        "target_index": 0,
    }]


def test_execute_reports_bad_properties_before_touching_document():
    result = t.TextCharFormat().execute(None, properties={"bold": True})
    assert result["status"] == "error"
    assert "unknown character property" in result["message"]
    assert result["retryable"] is False


def test_range_mapping_error_keeps_its_structured_code(monkeypatch):
    error = ops.InvalidRangeError("offset_mapping_failed", "mapping failed")
    monkeypatch.setattr(ops, "get_text_cursor_at_range",
                        lambda *args: (_ for _ in ()).throw(error))
    _, response = t._resolve(
        type("Context", (), {"doc": object()})(),
        {"start": 0, "end": 1},
    )
    assert response["status"] == "error"
    assert response["code"] == "offset_mapping_failed"
