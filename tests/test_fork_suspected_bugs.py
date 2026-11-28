"""Tests for suspected bugs found in the post-fix review.

Passing tests document current/limited behaviour. Failing tests confirm a real
bug and should be moved into dev/bugs/ once verified.
"""

import pytest

import plugin.modules.core.services.document as document_service
from plugin.modules.writer.paragraph_support import (
    describe_line_spacing, line_spacing_change)
from plugin.modules.writer.tools import table_border as tb
from plugin.modules.writer.tools.numbering import TextNumbering


class Struct:
    pass


def factory(name):
    item = Struct()
    item.uno_type = name
    return item


def line_struct():
    return factory("com.sun.star.style.LineSpacing")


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


@pytest.mark.xfail(strict=True, reason="dev/bugs/fork-validation-gaps.md #6")
def test_preset_line_spacing_with_value_should_keep_preset():
    struct = line_spacing_change(
        None, {"mode": "double", "value": 5}, line_struct)
    # A preset mode must not be reinterpreted as proportional millimetres.
    assert struct.Height == 200


def test_proportional_100_and_single_share_the_same_uno_representation():
    struct = line_spacing_change(
        None, {"mode": "proportional", "value": 100}, line_struct)
    assert struct.Mode == 0
    assert struct.Height == 100
    # LibreOffice stores "single" as proportional 100%, so this is the same
    # setting, not a lossy round trip.
    assert describe_line_spacing(struct) == {"mode": "single", "value": None}


@pytest.mark.xfail(strict=True, reason="dev/bugs/fork-validation-gaps.md #7")
def test_numbering_rejects_non_numeric_level_cleanly():
    result = TextNumbering().execute(
        Ctx(), paragraph_index=1, level="abc")
    assert result["status"] == "error"
    assert result.get("retryable") is False


@pytest.mark.xfail(strict=True, reason="dev/bugs/fork-validation-gaps.md #7")
def test_numbering_rejects_non_numeric_start_cleanly():
    result = TextNumbering().execute(
        Ctx(), paragraph_index=1, start="abc")
    assert result["status"] == "error"
    assert result.get("retryable") is False


def test_invalid_page_index_is_indistinguishable_from_page_one():
    class Paragraph:
        def getStart(self):
            return "start"

    class Controller:
        def getViewCursor(self):
            return None

    class Model:
        def getCurrentController(self):
            return Controller()

        def lockControllers(self):
            pass

        def unlockControllers(self):
            pass

    svc = object.__new__(document_service.DocumentService)
    svc.get_paragraph_ranges = lambda model: [Paragraph()]
    assert svc.get_page_for_paragraph(Model(), -1) == 1


def test_table_border_get_reads_only_first_cell():
    class Info:
        def hasPropertyByName(self, name):
            return name in ("TopBorderDistance",)

    class Cell:
        def __init__(self, distance):
            self.distance = distance

        def getPropertySetInfo(self):
            return Info()

        def getPropertyValue(self, name):
            return self.distance

    class Table:
        def getCellNames(self):
            return ["A1", "B1"]

        def getCellByName(self, name):
            return Cell(200 if name == "A1" else 400)

        def getPropertySetInfo(self):
            class TInfo:
                def hasPropertyByName(self, name):
                    return False
            return TInfo()

        def getPropertyValue(self, name):
            return None

    class Tables:
        def hasByName(self, name):
            return name == "Table1"

        def getByName(self, name):
            return Table()

    class Doc:
        def getTextTables(self):
            return Tables()

    class Ctx:
        def __init__(self):
            self.doc = Doc()

    result = tb.TableBorder().execute(Ctx(), table_name="Table1",
                                      action="get")
    assert result["status"] == "ok"
    assert result["first_cell"]["padding"]["top"] == 2.0
    assert "second_cell" not in result


def test_table_outside_body_is_not_found_by_nav_helper():
    class Paragraph:
        pass

    class Table:
        def getCellNames(self):
            return ["A1"]

        def getName(self):
            return "Table1"

    svc = object.__new__(document_service.DocumentService)
    svc.get_paragraph_ranges = lambda model: [Paragraph(), Paragraph()]
    assert svc.find_table_paragraph_index(None, Table(), "Table1") == -1
