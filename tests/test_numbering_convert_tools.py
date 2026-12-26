# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

import pytest

from plugin.modules.writer.tools import numbering_convert as c


class FakePropInfo:
    def hasPropertyByName(self, name):
        return name == "ParaStyleName"


class FakeRange:
    def __init__(self, paragraph, pos=0):
        self.paragraph = paragraph
        self.pos = pos


class FakeCursor:
    def __init__(self, paragraph, pos):
        self.paragraph = paragraph
        self.start = pos
        self.end = pos

    def goRight(self, count, expand):
        target = min(len(self.paragraph.text), self.start + count)
        self.end = target
        if expand:
            return self.end - self.start == count
        self.start = target
        return True

    def getString(self):
        return self.paragraph.text[self.start:self.end]

    def setString(self, value):
        self.paragraph.text = (self.paragraph.text[:self.start] + value
                               + self.paragraph.text[self.end:])
        self.end = self.start + len(value)


class FakeText:
    def __init__(self, paragraph):
        self.paragraph = paragraph

    def createTextCursorByRange(self, rng):
        return FakeCursor(rng.paragraph, rng.pos)


class FakeParagraph:
    def __init__(self, text, values=None):
        self.text = text
        self.values = values or {}

    def getString(self):
        return self.text

    def getStart(self):
        return FakeRange(self)

    def getText(self):
        return FakeText(self)

    def getPropertyValue(self, name):
        return self.values.get(name)

    def setPropertyValue(self, name, value):
        self.values[name] = value

    def getPropertySetInfo(self):
        return FakePropInfo()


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
    def __init__(self, paragraphs, names=("No List", "Numbering 123")):
        self.paragraphs = paragraphs
        self.families = FakeFamilies(names)

    def getStyleFamilies(self):
        return self.families


class FakeDocumentService:
    def resolve_locator(self, doc, locator):
        return {"para_index": 1} if locator == "bookmark:x" else None

    def find_paragraph_element(self, doc, index):
        if index < 0 or index >= len(doc.paragraphs):
            return (None, None)
        return (doc.paragraphs[index], None)


class FakeServices:
    document = FakeDocumentService()


class FakeCtx:
    services = FakeServices()

    def __init__(self, doc):
        self.doc = doc


def make_paragraphs():
    return [FakeParagraph("1. Alpha. blijft vet"),
            FakeParagraph("2. Beta. nog tekst"),
            FakeParagraph("Catatan, geen nummer")]


def call(doc, **kwargs):
    return c.TextNumberingConvert().execute(FakeCtx(doc), **kwargs)


def test_compile_pattern_requires_anchor_and_nonempty_match():
    regex = c.compile_pattern(c.DEFAULT_PATTERN)
    assert regex.match("12.  Alpha").group(0) == "12.  "
    for bad in ("[0-9]+\\. ", "^[0-9]*\\.?\\s*", "^(", "", None):
        with pytest.raises(ValueError):
            c.compile_pattern(bad)


def test_matched_prefix_and_delete_prefix_preserve_the_rest():
    paragraph = FakeParagraph("23.  Alpha")
    regex = c.compile_pattern(c.DEFAULT_PATTERN)
    assert c.matched_prefix(regex, paragraph.getString()) == "23.  "
    assert c.matched_prefix(regex, "Alpha") is None
    c.delete_prefix(paragraph, "23.  ")
    assert paragraph.text == "Alpha"


def test_delete_prefix_refuses_a_mismatch_without_editing():
    paragraph = FakeParagraph("1. Alpha")
    with pytest.raises(ValueError, match="Could not select"):
        c.delete_prefix(paragraph, "2. ")
    assert paragraph.text == "1. Alpha"


def test_convert_sets_numbering_and_keeps_text_after_the_number():
    doc = FakeDoc(make_paragraphs())
    result = call(doc, paragraph_indices=[0, 1], start=7)
    assert result["status"] == "ok"
    assert result["count"] == 2
    assert result["style"] == "Numbering 123"
    assert [item["prefix_removed"] for item in result["converted"]] == [
        "1. ", "2. "]
    assert [item["text_after"] for item in result["converted"]] == [
        "Alpha. blijft vet", "Beta. nog tekst"]
    first, second = doc.paragraphs[:2]
    assert first.values["NumberingStyleName"] == "Numbering 123"
    assert first.values["NumberingLevel"] == 0
    assert first.values["NumberingIsNumber"] is True
    assert first.values["ParaIsNumberingRestart"] is True
    assert first.values["NumberingStartValue"] == 7
    # Only the first converted paragraph restarts; later ones continue.
    assert second.values["ParaIsNumberingRestart"] is False
    assert "NumberingStartValue" not in second.values
    assert doc.paragraphs[2].text == "Catatan, geen nummer"


def test_start_applies_to_the_first_converted_paragraph_after_a_skip():
    # Regression: the restart used to key on list position 0, so a
    # skipped non-match ahead of the first conversion consumed start=.
    doc = FakeDoc(make_paragraphs())
    result = call(doc, paragraph_indices=[2, 0, 1], start=5)
    assert result["status"] == "ok"
    assert result["count"] == 2
    assert [item["paragraph_index"] for item in result["converted"]] == [0, 1]
    first, second = doc.paragraphs[:2]
    assert first.values["ParaIsNumberingRestart"] is True
    assert first.values["NumberingStartValue"] == 5
    assert second.values["ParaIsNumberingRestart"] is False
    assert "NumberingStartValue" not in second.values


def test_nonmatching_paragraph_is_skipped_and_reported():
    doc = FakeDoc(make_paragraphs())
    result = call(doc, paragraph_index=2)
    assert result["status"] == "ok"
    assert result["count"] == 0
    assert result["skipped"][0]["paragraph_index"] == 2
    assert "warning" in result
    assert doc.paragraphs[2].text == "Catatan, geen nummer"
    assert doc.paragraphs[2].values == {}


def test_locator_and_continue_previous():
    doc = FakeDoc(make_paragraphs())
    result = call(doc, locator="bookmark:x", continue_previous=True)
    assert result["status"] == "ok"
    assert result["converted"][0]["prefix_removed"] == "2. "
    assert doc.paragraphs[1].values["ParaIsNumberingRestart"] is False


def test_convert_continue_previous_requires_boolean():
    for value in ("false", 0, 1, None):
        doc = FakeDoc(make_paragraphs())
        result = call(doc, paragraph_index=0, continue_previous=value)
        assert result["status"] == "error", value
        assert result["retryable"] is False


def test_invalid_arguments_are_refused_before_any_edit():
    doc = FakeDoc(make_paragraphs())
    cases = [
        {"pattern": "[0-9]+\\. "},
        {"pattern": "^[0-9]*\\s*"},
        {},
        {"style": "Missing"},
        {"level": 10},
        {"level": "x"},
        {"start": 3, "continue_previous": True},
        {"start": -5},
        {"start": 32768},
        {"start": True},
        {"level": 1.9},
        {"paragraph_index": 9},
    ]
    for kwargs in cases:
        result = call(doc, **kwargs)
        assert result["status"] == "error", kwargs
        assert result["message"]
    assert [p.text for p in doc.paragraphs] == [
        "1. Alpha. blijft vet", "2. Beta. nog tekst", "Catatan, geen nummer"]
    assert all(p.values == {} for p in doc.paragraphs)


def test_tool_is_always_a_mutation():
    assert c.TextNumberingConvert.is_mutation is True
