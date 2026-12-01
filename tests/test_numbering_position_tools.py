# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.modules.writer.tools import numbering_position as n


class Prop:
    def __init__(self, name=None, value=None):
        self.Name = name
        self.Value = value


class AnyValue:
    def __init__(self, type_name, value):
        self.typeName = type_name
        self.value = value


CONSTANTS = {
    "mode": 1,
    "alignment": {"start": 3, "center": 2, "end": 1},
    "followed_by": {"tab": 0, "space": 1, "nothing": 2, "newline": 3},
}


def factory(name):
    prop = Prop()
    prop.uno_type = name
    return prop


def any_factory(type_name, value):
    return AnyValue(type_name, value)


def props():
    values = [
        ("Adjust", 3), ("ParentNumbering", 1), ("Prefix", ""),
        ("Suffix", "."), ("ListFormat", "%1%."),
        ("CharStyleName", "Numbering Symbols"), ("StartWith", 1),
        ("PositionAndSpaceMode", 1), ("LabelFollowedBy", 0),
        ("ListtabStopPosition", 700), ("FirstLineIndent", -700),
        ("IndentAt", 1330), ("NumberingType", 4),
    ]
    return [Prop(name, value) for name, value in values]


def test_read_position_maps_dialog_fields():
    assert n.read_position(props(), CONSTANTS) == {
        "aligned_at_mm": 6.3, "alignment": "start", "followed_by": "tab",
        "tab_stop_at_mm": 7.0, "indent_at_mm": 13.3,
    }


def test_position_changes_keep_label_when_indent_moves():
    changes = n.position_changes(
        props(), {"indent_at_mm": 15.0}, CONSTANTS)
    assert changes["IndentAt"] == 1500
    assert changes["FirstLineIndent"] == -870  # label stays at 6.3 mm
    assert changes["PositionAndSpaceMode"] == 1
    assert "Adjust" not in changes and "LabelFollowedBy" not in changes


def test_position_changes_full_group():
    changes = n.position_changes(props(), {
        "aligned_at_mm": 6.4, "alignment": "end", "followed_by": "space",
        "tab_stop_at_mm": 25.4, "indent_at_mm": 12.7,
    }, CONSTANTS)
    assert changes == {
        "PositionAndSpaceMode": 1, "IndentAt": 1270,
        "FirstLineIndent": -630, "ListtabStopPosition": 2540,
        "Adjust": 1, "LabelFollowedBy": 1,
    }


def test_position_changes_validation():
    for bad in (
            None, [], {}, {"width_mm": 1}, {"indent_at_mm": -1},
            {"alignment": "middle"}, {"followed_by": "comma"},
            {"tab_stop_at_mm": "25"}):
        try:
            n.position_changes(props(), bad, CONSTANTS)
            assert False, "accepted %r" % (bad,)
        except ValueError:
            pass


def test_patch_rules_preserves_and_appends():
    changes = {"Adjust": 1, "LabelFollowedBy": 1, "NewProperty": 9}
    patched = n.patch_rules(props(), changes, factory)
    values = {p.Name: p.Value for p in patched}
    assert len(patched) == 14
    assert values["Adjust"] == 1 and values["LabelFollowedBy"] == 1
    assert values["FirstLineIndent"] == -700
    assert values["NewProperty"] == 9
    assert all(p.uno_type == "com.sun.star.beans.PropertyValue"
               for p in patched if p.Name in changes)


def test_wrap_rules_uses_explicit_any_type():
    wrapped = n.wrap_rules(props(), any_factory)
    assert wrapped.typeName == "[]com.sun.star.beans.PropertyValue"
    assert isinstance(wrapped.value, tuple) and len(wrapped.value) == 13


class FakeStyles:
    def __init__(self, style):
        self.style = style

    def hasByName(self, name):
        return name in ("No List", "Numbering 123")

    def getElementNames(self):
        return ["No List", "Numbering 123"]

    def getByName(self, name):
        return self.style


class FakeFamilies:
    def __init__(self, style):
        self.styles = FakeStyles(style)

    def hasByName(self, name):
        return name == "NumberingStyles"

    def getByName(self, name):
        return self.styles


class FakeRules:
    def __init__(self, initial):
        self.props = tuple(initial)
        self.calls = []

    def getByIndex(self, level):
        return self.props

    def replaceByIndex(self, level, value):
        self.calls.append((level, value))
        self.props = value.value


class FakeStyle:
    def __init__(self, rules):
        self.rules = rules
        self.writes = 0

    def getPropertyValue(self, name):
        return self.rules

    def setPropertyValue(self, name, value):
        self.writes += 1
        self.rules = value


class FakeDoc:
    def __init__(self, style):
        self.families = FakeFamilies(style)

    def getStyleFamilies(self):
        return self.families


class FakeCtx:
    def __init__(self, style):
        self.doc = FakeDoc(style)


def tool_and_ctx():
    rules = FakeRules(props())
    style = FakeStyle(rules)
    tool = n.TextNumberingPosition()
    tool.constants = CONSTANTS
    tool.factory = factory
    tool.any_factory = any_factory
    return tool, FakeCtx(style), rules, style


def test_tool_metadata_and_mutation():
    tool = n.TextNumberingPosition()
    assert tool.name == "text_numbering_position"
    assert tool.doc_types == ["writer"]
    assert tool.detects_mutation(action="apply") is True
    assert tool.detects_mutation(action="get") is False
    ok, error = tool.validate(action="apply", level=2)
    assert ok is True and error is None
    ok, error = tool.validate(action="browse")
    assert ok is False and "Allowed" in error


def test_execute_get_does_not_write():
    tool, ctx, rules, style = tool_and_ctx()
    got = tool.execute(ctx, action="get", level=0)
    assert got["status"] == "ok" and got["style"] == "Numbering 123"
    assert got["position"] == n.read_position(props(), CONSTANTS)
    assert rules.calls == [] and style.writes == 0


def test_execute_apply_writes_rules_through_any():
    tool, ctx, rules, style = tool_and_ctx()
    applied = tool.execute(ctx, action="apply", level=0, position={
        "alignment": "end", "followed_by": "space", "tab_stop_at_mm": 25.4})
    assert applied["status"] == "ok"
    assert applied["after"]["alignment"] == "end"
    assert applied["after"]["followed_by"] == "space"
    assert applied["after"]["tab_stop_at_mm"] == 25.4
    assert len(rules.calls) == 1 and rules.calls[0][0] == 0
    assert rules.calls[0][1].typeName == n.RULES_TYPE
    assert style.writes == 1


def test_execute_errors():
    tool, ctx, rules, style = tool_and_ctx()
    missing = tool.execute(ctx, style="No Such Style")
    assert missing["code"] == "numbering_style_not_found"
    assert "Numbering 123" in missing["available"]
    bad_level = tool.execute(ctx, level=10)
    assert bad_level["status"] == "error" and "0 and 9" in \
        bad_level["message"]
    bad_position = tool.execute(ctx, position={"alignment": "middle"})
    assert bad_position["status"] == "error" and "alignment" in \
        bad_position["message"]
    bad_action = tool.execute(ctx, action="restart")
    assert bad_action["status"] == "error"
    assert rules.calls == [] and style.writes == 0
