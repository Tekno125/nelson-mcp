# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from types import SimpleNamespace

from plugin.modules.writer import paragraph_support as s
from plugin.modules.writer.tools import numbering as n
from plugin.modules.writer.tools import paragraph as p


class FakeStyles:
    def __init__(self, names):
        self.names = names

    def hasByName(self, name):
        return name in self.names

    def getElementNames(self):
        return self.names


class FakeFamilies:
    def __init__(self, names):
        self.styles = FakeStyles(names)

    def hasByName(self, name):
        return name == "NumberingStyles"

    def getByName(self, name):
        return self.styles


class FakeDoc:
    def __init__(self, names):
        self.families = FakeFamilies(names)

    def getStyleFamilies(self):
        return self.families


class FakeDocumentService:
    def resolve_locator(self, doc, locator):
        return {"para_index": 7} if locator == "bookmark:x" else None


class FakeServices:
    document = FakeDocumentService()


class FakeCtx:
    doc = None
    services = FakeServices()


class FakeParagraph:
    def __init__(self, values):
        self.values = values

    def getPropertyValue(self, name):
        return self.values[name]

    def setPropertyValue(self, name, value):
        self.values[name] = value


class LineSpacing:
    def __init__(self, mode, height):
        self.Mode = mode
        self.Height = height


def test_target_indices():
    ctx = FakeCtx()
    assert s.target_indices({"paragraph_index": 3}) == [3]
    assert s.target_indices({"paragraph_indices": [1, 2]}) == [1, 2]
    assert s.target_indices({"locator": "bookmark:x"}, ctx) == [7]
    assert s.target_indices({}, ctx) is None


def test_target_indices_refuse_coercions():
    ctx = FakeCtx()
    for kwargs in (
            {"paragraph_index": True},
            {"paragraph_index": 1.9},
            {"paragraph_index": "1"},
            {"paragraph_index": -1},
            {"paragraph_indices": [1, "2"]},
            {"paragraph_indices": "1"},
            {"paragraph_indices": None}):
        try:
            s.target_indices(kwargs, ctx)
            assert False
        except ValueError:
            pass


def test_strict_int_and_mm_refuse_coercions():
    import math as _math

    import pytest
    assert s.strict_int(3, "count", 0, 9) == 3
    for bad in (True, 1.9, 3.0, "3", None):
        with pytest.raises(ValueError):
            s.strict_int(bad, "count")
    with pytest.raises(ValueError):
        s.strict_int(-1, "count", 0)
    with pytest.raises(ValueError):
        s.strict_int(10, "count", None, 9)
    assert s.strict_mm(2, "indent") == 2.0
    assert s.strict_mm(2.5, "indent") == 2.5
    for bad in (True, "2.5", _math.nan, _math.inf, None):
        with pytest.raises(ValueError):
            s.strict_mm(bad, "indent")


def test_numbering_start_bounds_are_the_probed_uno_range():
    # Probed live: 0 and 32767 store exactly, >= 32768 comes back as 1
    # and negatives collapse to the -1 sentinel, so both ends refuse.
    ctx = SimpleNamespace(doc=FakeDoc(["Numbering 123"]), services=FakeServices())
    for kwargs in ({"start": -5}, {"start": 32768}, {"start": True},
                   {"start": 1.9}, {"level": True}, {"level": 10}):
        result = n.TextNumbering().execute(
            ctx, action="apply", paragraph_index=0, **kwargs)
        assert result["status"] == "error", kwargs
        assert result["retryable"] is False


def test_numbering_continue_previous_requires_boolean():
    ctx = SimpleNamespace(doc=FakeDoc(["Numbering 123"]), services=FakeServices())
    for value in ("false", 0, 1, None):
        result = n.TextNumbering().execute(
            ctx, action="apply", paragraph_index=0,
            continue_previous=value)
        assert result["status"] == "error", value
        assert result["retryable"] is False


def test_millimetre_conversion():
    assert s.mm_to_hmm(4.25) == 425
    assert s.mm_to_hmm(-1.5) == -150
    assert s.hmm_to_mm(425) == 4.25
    assert s.hmm_to_mm(None) is None


def test_resolves_numbering_style_case_insensitively():
    doc = FakeDoc(["No List", "Numbering 123", "List 1"])
    assert s.resolve_numbering_style(doc, "numbering 123") == "Numbering 123"
    assert s.resolve_numbering_style(doc, "Missing") is None
    assert s.available_numbering_styles(doc) == [
        "No List", "Numbering 123", "List 1"]


def paragraph():
    return FakeParagraph({
        "NumberingStyleName": "Numbering 123",
        "NumberingLevel": 0,
        "NumberingIsNumber": True,
        "ParaIsNumberingRestart": True,
        "NumberingStartValue": 6,
        "ParaLeftMargin": 1300,
        "ParaRightMargin": 0,
        "ParaFirstLineIndent": -1100,
        "ParaIsAutoFirstLineIndent": False,
        "ParaTopMargin": 0,
        "ParaBottomMargin": 350,
        "ParaContextMargin": True,
        "ParaLineSpacing": LineSpacing(0, 115),
        "ParaRegisterModeActive": False,
    })


def test_read_numbering_and_full_paragraph_state():
    item = paragraph()
    state = s.read_numbering(item)
    assert state["NumberingStyleName"] == "Numbering 123"
    assert state["NumberingStartValue"] == 6
    assert s.read_paragraph(item) == {
        "indent": {
            "before_text": 13.0, "after_text": 0.0,
            "first_line": -11.0, "automatic": False,
        },
        "spacing": {
            "above": 0.0, "below": 3.5, "same_style_no_space": True,
        },
        "line_spacing": {
            "mode": "1.15", "value": None, "activate_page": False,
        },
    }


def test_describe_line_spacing_modes():
    assert s.describe_line_spacing(LineSpacing(0, 150))["mode"] == "1.5"
    assert s.describe_line_spacing(LineSpacing(0, 130)) == {
        "mode": "proportional", "value": 130}
    assert s.describe_line_spacing(LineSpacing(1, 400)) == {
        "mode": "at_least", "value": 4.0}
    assert s.describe_line_spacing(None) == {"mode": None, "value": None}


def test_partial_fields_keep_zero_and_false():
    assert s.length_fields(
        {"before_text": 0, "first_line": -1.1}, s.INDENT_FIELDS[:-1]) == [
        ("ParaLeftMargin", 0), ("ParaFirstLineIndent", -110)]
    assert s.flag_fields(
        {"automatic": False}, s.INDENT_FIELDS[-1:]) == [
        ("ParaIsAutoFirstLineIndent", False)]
    assert s.length_fields({}, s.SPACING_FIELDS[:-1]) == []


def test_line_spacing_preset_and_value_only():
    def factory():
        return LineSpacing(0, 0)

    preset = s.line_spacing_change(paragraph(), {"mode": "1.5"}, factory)
    assert (preset.Mode, preset.Height) == (0, 150)
    fixed = s.line_spacing_change(paragraph(), {"value": 0.45}, factory)
    assert (fixed.Mode, fixed.Height) == (0, 45)
    proportional = s.line_spacing_change(
        paragraph(), {"mode": "proportional", "value": 130}, factory)
    assert (proportional.Mode, proportional.Height) == (0, 130)


def test_tool_metadata_and_mutation():
    numbering = n.TextNumbering()
    assert numbering.name == "text_numbering"
    assert numbering.doc_types == ["writer"]
    assert numbering.detects_mutation(action="apply") is True
    assert numbering.detects_mutation(action="get") is False
    paragraph_tool = p.TextParagraph()
    assert paragraph_tool.name == "text_paragraph"
    assert paragraph_tool.aliases == ["text_indent"]
    assert paragraph_tool.detects_mutation(action="apply") is True
    assert paragraph_tool.detects_mutation(action="get") is False
    ok, error = paragraph_tool.validate(
        indent={"before_text": 13.0}, spacing={"below": 3.5})
    assert ok is True and error is None
    ok, error = numbering.validate(action="restart")
    assert ok is False and "Allowed" in error
