# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Pure-Python checks for the direct character-formatting tools.

UNO behaviour is verified by the smoke script against a live document;
these tests only cover the readable-name mapping, validation and the
direct-vs-style split used by Clone Formatting.
"""

import pytest

from plugin.modules.writer import char_format_support as s
from plugin.modules.writer.tools import char_format as t


class FakeState:
    def __init__(self, value):
        self.value = value


class FakeRange:
    def __init__(self, values, states=None):
        self.values = dict(values)
        self.states = states or {}

    def getPropertyValue(self, name):
        return self.values[name]

    def setPropertyValue(self, name, value):
        self.values[name] = value

    def getPropertyState(self, name):
        if name in self.states:
            return FakeState(self.states[name])
        return FakeState("DEFAULT_VALUE")

    def setPropertyToDefault(self, name):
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


def test_execute_reports_bad_properties_before_touching_document():
    result = t.TextCharFormat().execute(None, properties={"bold": True})
    assert result["status"] == "error"
    assert "unknown character property" in result["message"]
    assert result["retryable"] is False
