# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from unittest.mock import patch

from plugin.modules.writer import format_support, ops
from plugin.modules.writer.tools import content


class Enum:
    def __init__(self, items):
        self.items = list(items)
        self.index = 0

    def hasMoreElements(self):
        return self.index < len(self.items)

    def nextElement(self):
        item = self.items[self.index]
        self.index += 1
        return item


class Paragraph:
    def __init__(self, text):
        self.text = text

    def getString(self):
        return self.text


class Table:
    def getName(self):
        return "Table1"


class Cell:
    def __init__(self, text, table):
        self.paragraph = Paragraph(text)
        self.table = table
        self.text = CellText(self)

    def getText(self):
        return self.text

    def getPropertyValue(self, name):
        if name == "CellName":
            return "A1"
        raise KeyError(name)


class CellText:
    def __init__(self, cell):
        self.cell = cell

    def createEnumeration(self):
        return Enum([self.cell.paragraph])

    def createTextCursorByRange(self, start):
        return CellCursor(self.cell, start)


class CellCursor:
    def __init__(self, cell, start):
        self.cell = cell
        self.start = start

    def gotoRange(self, _end, _expand):
        pass

    def getPropertyValue(self, name):
        if name == "TextTable":
            return self.cell.table
        if name == "Cell":
            return self.cell
        raise KeyError(name)


def test_replace_all_uses_the_original_matches_once_in_reverse_order():
    matches = [
        {"start": 2, "end": 3, "text": "X"},
        {"start": 8, "end": 9, "text": "X"},
    ]
    replaced = []

    with patch.object(format_support, "find_text_ranges",
                      return_value=matches), \
            patch.object(ops, "get_text_cursor_at_range",
                         side_effect=lambda _model, start, end: (start, end)), \
            patch.object(format_support, "replace_preserving_format",
                         side_effect=lambda _model, target, _new, _ctx:
                         replaced.append(target)):
        count, truncated = content._preserving_search_replace(
            object(), None, "XX", "X", all_matches=True)

    assert count == 2
    assert not truncated
    assert replaced == [(8, 9), (2, 3)]


def test_replace_all_reports_when_the_original_match_limit_is_reached():
    matches = [
        {"start": index * 2, "end": index * 2 + 1, "text": "X"}
        for index in range(format_support.MAX_SEARCH_REPLACEMENTS + 1)
    ]
    replaced = []

    with patch.object(format_support, "find_text_ranges",
                      return_value=matches) as find_ranges, \
            patch.object(ops, "get_text_cursor_at_range",
                         side_effect=lambda _model, start, end: (start, end)), \
            patch.object(format_support, "replace_preserving_format",
                         side_effect=lambda _model, target, _new, _ctx:
                         replaced.append(target)):
        count, truncated = content._preserving_search_replace(
            object(), None, "Y", "X", all_matches=True)

    assert find_ranges.call_args.kwargs["limit"] == (
        format_support.MAX_SEARCH_REPLACEMENTS + 1)
    assert count == format_support.MAX_SEARCH_REPLACEMENTS
    assert truncated
    assert len(replaced) == format_support.MAX_SEARCH_REPLACEMENTS


def test_table_only_search_builds_document_wide_and_cell_offsets():
    table = Table()
    cell = Cell("charlie", table)
    span = {
        "cell": cell,
        "table": table,
        "start": 12,
        "width": 2,
    }
    layout = [[table, True, 12, 20, [span]]]

    with patch.object(ops, "_inside", side_effect=["start", "end"]):
        found = format_support._find_table_only_ranges(
            layout, "charlie", 0, None, True, [])
        missed = format_support._find_table_only_ranges(
            layout, "charlie", 13, None, True, [])

    assert found == [{
        "start": 12,
        "end": 19,
        "text": "charlie",
        "in_table": True,
        "table": "Table1",
        "cell": "A1",
        "cell_start": 0,
        "cell_end": 7,
    }]
    assert missed == []
