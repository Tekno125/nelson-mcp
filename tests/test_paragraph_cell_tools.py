# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

import pytest

from plugin.modules.writer import paragraph_support as s
from plugin.modules.writer.tools import paragraph as p


class FakePropInfo:
    def hasPropertyByName(self, name):
        return name == "ParaStyleName"


class FakeParagraph:
    def __init__(self, values=None):
        self.values = values or {}

    def getPropertyValue(self, name):
        return self.values.get(name)

    def setPropertyValue(self, name, value):
        self.values[name] = value

    def getPropertySetInfo(self):
        return FakePropInfo()


class FakeEnum:
    def __init__(self, items):
        self.items = list(items)
        self.index = 0

    def hasMoreElements(self):
        return self.index < len(self.items)

    def nextElement(self):
        item = self.items[self.index]
        self.index += 1
        return item


class FakeCell:
    def __init__(self, paragraphs):
        self.paragraphs = paragraphs

    def createEnumeration(self):
        return FakeEnum(self.paragraphs)


class FakeTable:
    def __init__(self, name, cells):
        self.name = name
        self.cells = cells

    def getName(self):
        return self.name

    def getCellNames(self):
        return list(self.cells)

    def getCellByName(self, name):
        return self.cells.get(name)


class FakeTables:
    def __init__(self, tables):
        self.tables = tables

    def getElementNames(self):
        return list(self.tables)

    def hasByName(self, name):
        return name in self.tables

    def getByName(self, name):
        return self.tables[name]


class FakeDoc:
    def __init__(self, tables, body=None):
        self._tables = FakeTables(tables)
        self.body = body or []

    def getTextTables(self):
        return self._tables


class FakeDocumentService:
    def resolve_locator(self, doc, locator):
        return None

    def find_paragraph_element(self, doc, index):
        if 0 <= index < len(doc.body):
            return (doc.body[index], None)
        return (None, None)


class FakeServices:
    document = FakeDocumentService()


class FakeCtx:
    def __init__(self, doc):
        self.doc = doc
        self.services = FakeServices()


def make_cell():
    return FakeCell([FakeParagraph(), FakeParagraph()])


def make_doc():
    body = FakeParagraph({"ParaLeftMargin": 0})
    table = FakeTable("Table2", {"A1": FakeParagraph(), "A2": make_cell()})
    return FakeDoc({"Table2": table}, body=[body])


def test_parse_table_cell_locator():
    assert s.parse_table_cell_locator("table_cell:Table2.A2") == (
        "Table2", "A2")
    for bad in ("table_cell:Table2", "paragraph:2", "table_cell:.A2", None):
        with pytest.raises(ValueError):
            s.parse_table_cell_locator(bad)


def test_resolve_cell_target_is_case_insensitive_and_validated():
    doc = make_doc()
    info = s.resolve_cell_target(FakeCtx(doc), "table2", "a2", 1)
    assert info["table"] == "Table2"
    assert info["cell"] == "A2"
    assert info["cell_paragraph"] == 1
    assert info["paragraph"] is doc.getTextTables().getByName(
        "Table2").getCellByName("A2").paragraphs[1]
    for table, cell, index in (("Missing", "A2", 0),
                               ("Table2", "Z9", 0),
                               ("Table2", "A2", 2),
                               ("Table2", "A2", True),
                               ("Table2", "A2", "1"),
                               ("Table2", "A2", 1.9)):
        with pytest.raises(ValueError):
            s.resolve_cell_target(FakeCtx(doc), table, cell, index)


def test_execute_applies_to_the_selected_cell_paragraph_only():
    doc = make_doc()
    cell = doc.getTextTables().getByName("Table2").getCellByName("A2")
    result = p.TextParagraph().execute(
        FakeCtx(doc), table="Table2", cell="A2", cell_paragraph=1,
        indent={"before_text": 7.51, "first_line": -7.51},
        spacing={"above": 4.9})
    assert result["status"] == "ok"
    assert result["count"] == 1
    assert result["paragraphs"][0]["table"] == "Table2"
    assert result["paragraphs"][0]["cell"] == "A2"
    assert result["paragraphs"][0]["cell_paragraph"] == 1
    changed = cell.paragraphs[1].values
    assert changed["ParaLeftMargin"] == 751
    assert changed["ParaFirstLineIndent"] == -751
    assert changed["ParaTopMargin"] == 490
    assert cell.paragraphs[0].values == {}
    assert doc.body[0].values == {"ParaLeftMargin": 0}


def test_execute_accepts_locator_and_table_name_alias():
    doc = make_doc()
    result = p.TextParagraph().execute(
        FakeCtx(doc), locator="table_cell:Table2.A2", cell_paragraph=0,
        table_name="Table2", action="get")
    assert result["status"] == "ok"
    assert result["paragraphs"][0]["cell_paragraph"] == 0
    assert result["paragraphs"][0]["before"] == result["paragraphs"][0]["after"]


def test_execute_rejects_ambiguous_or_partial_cell_targets():
    doc = make_doc()
    cases = [
        {"table": "Table2", "cell": "A2", "paragraph_index": 0},
        {"table": "Table2", "cell": "A2", "paragraph_indices": [0, 1]},
        {"table": "Table2"},
        {"cell": "A2"},
        {"table": "Table2", "cell": "A2", "cell_paragraph": 9},
        {"locator": "table_cell:Table2.A2", "table": "Other", "cell": "A2"},
    ]
    for kwargs in cases:
        result = p.TextParagraph().execute(FakeCtx(make_doc()), **kwargs)
        assert result["status"] == "error", kwargs
        assert result["message"]


def test_body_targets_still_work_unchanged():
    doc = make_doc()
    result = p.TextParagraph().execute(
        FakeCtx(doc), paragraph_index=0,
        indent={"before_text": 12.5})
    assert result["status"] == "ok"
    assert result["paragraphs"][0]["paragraph_index"] == 0
    assert "table" not in result["paragraphs"][0]
    assert doc.body[0].values["ParaLeftMargin"] == 1250


def test_execute_refuses_unknown_nested_fields_without_applying():
    doc = make_doc()
    for kwargs in ({"indent": {"befor_text": 5}},
                   {"spacing": {"above": 1, "sideways": 2}},
                   {"line_spacing": {"mode": "proportional", "value": 120,
                                     "bogus": True}}):
        result = p.TextParagraph().execute(
            FakeCtx(doc), paragraph_index=0, **kwargs)
        assert result["status"] == "error", kwargs
        assert result["retryable"] is False
        assert "unknown field" in result["message"]
    assert doc.body[0].values == {"ParaLeftMargin": 0}


def test_execute_refuses_non_boolean_flags_and_non_finite_lengths():
    doc = make_doc()
    for kwargs in ({"indent": {"automatic": "false"}},
                   {"spacing": {"same_style_no_space": 1}},
                   {"line_spacing": {"activate_page": "yes", "value": 12}},
                   {"indent": {"before_text": "5"}},
                   {"indent": {"before_text": float("nan")}},
                   {"line_spacing": {"mode": "fixed", "value": float("inf")}}):
        result = p.TextParagraph().execute(
            FakeCtx(doc), paragraph_index=0, **kwargs)
        assert result["status"] == "error", kwargs
        assert result["retryable"] is False, kwargs
        assert result["message"]
    assert doc.body[0].values == {"ParaLeftMargin": 0}
