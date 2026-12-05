# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Regression tests for the local fork.

The test_probe_* functions were bug probes confirmed in
dev/bugs/fork-validation-gaps.md and now serve as regression tests.
"""

import plugin.modules.core.services.document as document_service
from plugin.modules.writer.paragraph_support import (
    is_paragraph, line_spacing_change, target_indices)
from plugin.modules.writer.tools import table_border as tb
from plugin.modules.writer.tools.numbering import TextNumbering
from plugin.modules.writer.tools.tables import DeleteTable


class Struct:
    pass


def factory(name):
    item = Struct()
    item.uno_type = name
    return item


# ------------------------------------------------------------------
# Regression tests for bugs already fixed
# ------------------------------------------------------------------

def test_table_delete_falls_back_to_body_text():
    class Anchor:
        def getText(self):
            return None

    class Table:
        def getAnchor(self):
            return Anchor()

    class Tables:
        def hasByName(self, name):
            return name == "Table1"

        def getByName(self, name):
            return Table()

    class Body:
        def __init__(self):
            self.removed = []

        def removeTextContent(self, table):
            self.removed.append(table)

    class Doc:
        def __init__(self):
            self.body = Body()

        def getTextTables(self):
            return Tables()

        def getText(self):
            return self.body

    class Ctx:
        def __init__(self):
            self.doc = Doc()

    ctx = Ctx()
    result = DeleteTable().execute(ctx, table_name="Table1")
    assert result == {"status": "ok", "deleted": "Table1"}
    assert len(ctx.doc.body.removed) == 1


def test_find_table_paragraph_index_uses_body_enumeration():
    class Paragraph:
        def getString(self):
            return "text"

    class Table:
        def getCellNames(self):
            return ["A1"]

        def getName(self):
            return "Table1"

    svc = object.__new__(document_service.DocumentService)
    table = Table()
    svc.get_paragraph_ranges = lambda model: model
    model = [Paragraph(), table, Paragraph()]
    assert svc.find_table_paragraph_index(model, table, "Table1") == 1
    assert svc.find_table_paragraph_index(model, table, "Other") == 1
    assert svc.find_table_paragraph_index([Paragraph()], table, "Table1") == -1


def test_table_border_get_reads_table_border2():
    class Info:
        def hasPropertyByName(self, name):
            return name == "TableBorder2"

    line = tb.build_legacy_line(0.5, 0x000000, factory)
    border = factory("com.sun.star.table.TableBorder2")
    border.IsTopLineValid = True
    border.TopLine = line

    class Table:
        def getPropertySetInfo(self):
            return Info()

        def getPropertyValue(self, name):
            return border

    result = tb._read_table_border(Table())
    assert result["top"]["width_mm"] == 0.5
    assert result["top"]["line_style"] == "solid"
    assert result["top"]["color"] == 0


# ------------------------------------------------------------------
# Bug probes — kept as regression tests (the bugs are fixed now)
# ------------------------------------------------------------------

def test_probe_negative_border_width_rejected():
    try:
        tb.build_line(-1, 0, "solid", factory)
    except ValueError:
        return
    raise AssertionError("negative width_mm was accepted")


def test_probe_negative_padding_rejected():
    try:
        tb.padding_values(-2, None)
    except ValueError:
        return
    raise AssertionError("negative padding_mm was accepted")


def test_probe_unknown_color_rejected():
    try:
        tb.border_color("rebeccapurple")
    except ValueError:
        return
    raise AssertionError("unknown colour silently became black")


def test_probe_negative_paragraph_index_rejected():
    try:
        target_indices({"paragraph_index": -1})
    except ValueError:
        return
    raise AssertionError("negative paragraph_index was accepted")


def test_probe_padding_only_does_not_apply_border(monkeypatch):
    original = tb._uno_factory
    monkeypatch.setattr(tb, "_uno_factory", lambda: factory)
    try:
        class Info:
            def hasPropertyByName(self, name):
                return name.startswith(("Top", "Bottom", "Left", "Right"))

        class Cell:
            def __init__(self):
                self.values = {}

            def getPropertySetInfo(self):
                return Info()

            def setPropertyValue(self, name, value):
                self.values[name] = value

        class Table:
            def __init__(self):
                self.cell = Cell()
                self.border_set = False

            def getCellNames(self):
                return ["A1"]

            def getCellByName(self, name):
                return self.cell

            def setPropertyValue(self, name, value):
                if name == "TableBorder2":
                    self.border_set = True

        class Tables:
            def __init__(self):
                self.table = Table()

            def hasByName(self, name):
                return name == "Table1"

            def getByName(self, name):
                return self.table

        class Doc:
            def __init__(self):
                self.tables = Tables()

            def getTextTables(self):
                return self.tables

        class Ctx:
            def __init__(self):
                self.doc = Doc()

        ctx = Ctx()
        tb.TableBorder().execute(ctx, table_name="Table1", padding_mm=2)
        assert not ctx.doc.tables.table.border_set, (
            "padding_mm alone applied a default border")
    finally:
        monkeypatch.setattr(tb, "_uno_factory", original)


def test_negative_line_spacing_rejected():
    try:
        line_spacing_change(None, {"mode": "at_least", "value": -5})
    except ValueError:
        return
    raise AssertionError("negative line spacing was accepted")


def test_is_paragraph_distinguishes_table_from_paragraph():
    class Info:
        def __init__(self, names):
            self.names = names

        def hasPropertyByName(self, name):
            return name in self.names

    class Element:
        def __init__(self, names):
            self.names = names

        def getPropertySetInfo(self):
            return Info(self.names)

    assert is_paragraph(Element({"ParaStyleName"})) is True
    assert is_paragraph(Element({"CellName"})) is False


def test_numbering_rejects_start_with_continue_previous():
    class Styles:
        def hasByName(self, name):
            return name == "NumberingStyles"

        def getByName(self, name):
            return self

        def getElementNames(self):
            return ["Numbering 123"]

    class Doc:
        def getStyleFamilies(self):
            return Styles()

    class Ctx:
        doc = Doc()

    result = TextNumbering().execute(
        Ctx(), paragraph_index=1, start=3, continue_previous=True)
    assert result["status"] == "error"
    assert "continue_previous" in result["message"]


def test_page_for_table_element_uses_first_cell():
    class Cell:
        def getStart(self):
            return "cell-start"

    class Table:
        def getCellNames(self):
            return ["A1"]

        def getCellByName(self, name):
            return Cell()

    class ViewCursor:
        def __init__(self):
            self.target = None

        def gotoRange(self, target, expand):
            self.target = target

        def getPage(self):
            return 2 if self.target == "cell-start" else 1

        def jumpToPage(self, page):
            self.target = "page-%d" % page

    class Controller:
        def __init__(self):
            self.vc = ViewCursor()

        def getViewCursor(self):
            return self.vc

    class Model:
        def __init__(self):
            self.controller = Controller()

        def getCurrentController(self):
            return self.controller

        def lockControllers(self):
            pass

        def unlockControllers(self):
            pass

    svc = object.__new__(document_service.DocumentService)
    svc.get_paragraph_ranges = lambda model: [Table()]
    assert svc.get_page_for_paragraph(Model(), 0) == 2
