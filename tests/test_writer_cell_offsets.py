# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Cell counting and span arithmetic used by document-wide text_find offsets."""

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from plugin.modules.writer import format_support, ops
from plugin.modules.writer.tools import content


class Enum:
    def __init__(self, items):
        self.items = list(items)
        self.i = 0

    def hasMoreElements(self):
        return self.i < len(self.items)

    def nextElement(self):
        item = self.items[self.i]
        self.i += 1
        return item


class Para:
    def __init__(self, text):
        self.text = text

    def getStart(self):
        return 0

    def getString(self):
        return self.text


class Cursor:
    def __init__(self, value):
        self.value = value

    def gotoStart(self, _expand):
        pass

    def gotoEnd(self, _expand):
        pass

    def gotoRange(self, _range, _expand):
        pass

    def getString(self):
        return self.value


class Cell:
    def __init__(self, name, paragraphs):
        self.name = name
        self.paragraphs = paragraphs

    def getPropertyValue(self, name):
        if name == "CellName":
            return self.name
        raise KeyError(name)

    def createEnumeration(self):
        return Enum([Para(p) for p in self.paragraphs])

    def createTextCursor(self):
        return Cursor("\r\n".join(self.paragraphs) + "\r\n"
                      if self.paragraphs else "")


class Table:
    def __init__(self, name, cells):
        self.name = name
        self.cells = cells

    def supportsService(self, name):
        return name == "com.sun.star.text.TextTable"

    def getName(self):
        return self.name

    def getCellNames(self):
        return [c.name for c in self.cells]

    def getCellByName(self, name):
        return next(c for c in self.cells if c.name == name)


def test_body_offsets_uses_the_measured_width():
    class Body:
        def createEnumeration(self):
            return Enum([Para("aa"), Para("bb")])

    with patch.object(ops, "_break_width", return_value=1):
        layout = ops.body_offsets(Body())
    assert [(entry[2], entry[3]) for entry in layout] == [(0, 2), (3, 5)]


def test_body_offsets_includes_a_trailing_table_without_a_following_paragraph():
    cell = Cell("A1", ["charlie"])
    table = Table("Table1", [cell])

    class Body:
        def createEnumeration(self):
            return Enum([table])

        def createTextCursor(self):
            return Cursor("charlie\r\n")

    layout = ops.body_offsets(Body())
    assert layout[0][2:4] == [0, 8]
    assert [(span["start"], span["end"]) for span in layout[0][4]] == [(0, 8)]
    assert all(span["mapped"] for span in layout[0][4])


def test_body_slice_translates_document_offsets_across_break_widths():
    class Body:
        def createTextCursor(self):
            return Cursor("\nlonecell\n")

    assert ops._body_slice(Body(), 2, None, 2) == "lonecell\n"
    assert ops._raw_index_at_offset("Intro\ntext", 7, 2) == 6
    assert ops._raw_index_at_offset("A\r\nB", 3, 2) == 3


def test_document_length_includes_a_table_only_body():
    cell = Cell("A1", ["charlie"])
    table = Table("Table1", [cell])

    class Body:
        def createEnumeration(self):
            return Enum([table])

        def createTextCursor(self):
            return Cursor("charlie\r\n")

    class Model:
        def getText(self):
            return Body()

    assert ops._doc_length(Model()) == len("charlie") + 2


def test_position_at_resolves_a_table_only_offset_into_its_cell():
    cell = Cell("A1", ["charlie"])
    table = Table("Table1", [cell])

    class Body:
        def createEnumeration(self):
            return Enum([table])

        def createTextCursor(self):
            return Cursor("charlie\r\n")

        def getStart(self):
            return "body-start"

    body = Body()
    layout = ops.body_offsets(body)
    with patch.object(ops, "_cell_point", return_value="cell-point") as point:
        assert ops.position_at(body, layout, 3) == "cell-point"
    point.assert_called_once_with(layout[0][4][0], 3, False)


def test_position_at_end_in_the_break_gap_after_a_cell_stays_in_that_cell():
    # Spans cover cell text only; the break between cells is a gap no span
    # owns. An exclusive range end in that gap (the normal end of a
    # text_find hit in the cell) must resolve to the cell's end, not to
    # the paragraph after the table.
    cell_a = Cell("A2", ["charlie"])
    cell_b = Cell("B2", ["delta"])
    span_a = {"name": "A2", "cell": cell_a, "start": 21, "end": 27,
              "width": 2, "mapped": True}
    span_b = {"name": "B2", "cell": cell_b, "start": 30, "end": 34,
              "width": 2, "mapped": True}
    table = Table("Table1", [cell_a, cell_b])
    layout = [
        [Para("Intro"), False, 0, 5, 0],
        [table, True, 7, 36, [span_a, span_b]],
        [Para("Outro"), False, 37, 42, 37],
    ]

    class Body:
        def getStart(self):
            return "body-start"

        def getEnd(self):
            return "body-end"

    with patch.object(ops, "_cell_point", return_value="cell-point") as point:
        assert ops.position_at(Body(), layout, 28, at_end=True) == "cell-point"
    point.assert_called_once_with(span_a, 28, True)


def test_get_selection_range_maps_cell_points_via_body_offset():
    # A body cursor cannot gotoRange() into a cell; measuring via
    # body_offset (the text_find mapping) is what makes a cell
    # selection resolve at all instead of collapsing to (0, 0).
    offsets = {"start-point": 21, "end-point": 28}
    rng = SimpleNamespace(getStart=lambda: "start-point",
                          getEnd=lambda: "end-point")
    sel = SimpleNamespace(getCount=lambda: 1, getByIndex=lambda i: rng)
    model = SimpleNamespace(
        getCurrentController=lambda: SimpleNamespace(getSelection=lambda: sel),
        getText=lambda: "body-text")
    with patch.object(ops, "body_offsets", return_value=["layout"]) as offs, \
            patch.object(ops, "body_offset",
                         side_effect=lambda text, point, layout=None:
                         offsets[point]) as measure:
        assert ops.get_selection_range(model) == (21, 28)
    offs.assert_called_once_with("body-text")
    assert measure.call_args_list[0].args[2] == ["layout"]


def test_get_selection_range_still_falls_back_without_a_controller():
    model = SimpleNamespace(
        getCurrentController=lambda: (_ for _ in ()).throw(RuntimeError("x")))
    assert ops.get_selection_range(model) == (0, 0)


def test_find_paragraph_for_range_returns_minus_one_on_no_match():
    # The ops version returning 0 attributed unmatched anchors to the
    # first paragraph; the service version already used -1.
    class _Anchor:
        def getStart(self):
            return "anchor"

    class _Para:
        def getStart(self):
            return "para"

        def getEnd(self):
            return "para-end"

    class _TextObj:
        def compareRegionStarts(self, _a, _b):
            return 1  # anchor is after every paragraph bound

    assert ops.find_paragraph_for_range(_Anchor(), [_Para()], _TextObj()) == -1


def test_break_width_is_measured_not_hardcoded():
    class Body:
        def createEnumeration(self):
            return Enum([Para("aa"), Para("bb")])

    # Cursor reaches the second paragraph after 5 characters; the first
    # paragraph has 2, so this document counts breaks as 3 characters.
    with patch.object(ops, "_measure", side_effect=[0, 5]):
        assert ops._break_width(Body()) == 3


def test_cell_count_uses_two_characters_for_each_paragraph_break():
    cell = Cell("A1", ["aa", "bb"])
    assert ops._cell_count(cell) == (2 + 2) + (2 + 2)


def test_cell_count_honours_a_one_character_break_width():
    cell = Cell("A1", ["aa", "bb"])
    assert ops._cell_count(cell, 1) == (2 + 1) + (2 + 1)
    spans = ops._cell_spans(Table("Table1", [cell]), 0, width=1)
    assert spans[0]["end"] == 5
    assert spans[0]["width"] == 1


def test_merged_cell_empty_paragraph_is_counted_from_the_body_text():
    # A merged cell keeps only its own name, but the body cursor still reads
    # an empty paragraph for the place it covers. Mapping against that text
    # must not shift the cells that follow it.
    merged = Cell("A1", ["alpha", ""])
    table = Table("Table1", [merged, Cell("A2", ["charlie"])])
    run_text = "alpha\r\n\r\ncharlie\r\n"
    spans = ops._cell_spans(table, 10, width=2, run_text=run_text)
    own = len(_measure_all(merged))
    assert [(s["start"], s["end"]) for s in spans] == [
        (10, 10 + own - 1), (10 + own, 10 + own + len("charlie\r\n") - 1)]


def test_cell_spans_keep_skipped_line_ends_in_document_offsets():
    # A merged cell's cursor string has no trailing break, but the body
    # cursor does. Skipping that break must advance the document offset too.
    table = Table("Table1", [Cell("A1", ["alpha", "before"]),
                             Cell("A2", ["charlie"])])
    run_text = "alpha\r\nbefore\r\ncharlie\r\n"
    spans = ops._cell_spans(table, 6, width=2, run_text=run_text)
    assert spans[0]["start"] == 6
    assert spans[1]["start"] == 6 + run_text.index("charlie")


def test_unmappable_cells_fall_back_and_are_marked():
    table = Table("Table1", [Cell("A1", ["charlie"])])
    with pytest.raises(ValueError):
        ops._cell_spans(table, 0, width=2, run_text="something else")
    spans = ops._mapped_spans(table, 0, 8, 2, "something else")
    assert all(span["mapped"] is False for span in spans)


def test_missing_or_unmapped_table_spans_raise_instead_of_guessing():
    table = Table("Table1", [Cell("A1", ["needle"])])
    for spans in (
            None,
            [{"name": "A1", "cell": table.getCellByName("A1"),
              "table": table, "start": 0, "end": 6, "mapped": False}]):
        with pytest.raises(ops.InvalidRangeError) as error:
            ops.require_mapped_table_spans(table, spans)
        assert error.value.code == "offset_mapping_failed"


def test_parent_table_refuses_unmapped_nested_spans():
    table = Table("Table1", [Cell("A1", ["outer"])])
    spans = [{
        "name": "A1", "cell": table.getCellByName("A1"),
        "table": table, "start": 0, "end": 5, "mapped": True,
        "nested": [{
            "name": "A1", "cell": Cell("A1", ["inner"]),
            "table": Table("Table2", []), "start": 2, "end": 5,
            "mapped": None,
        }],
    }]

    with pytest.raises(ops.InvalidRangeError) as error:
        ops.require_mapped_table_spans(table, spans)
    assert error.value.code == "offset_mapping_failed"


def test_body_offset_does_not_report_table_start_for_unmapped_cell():
    table = Table("Table1", [Cell("A1", ["needle"])])
    cell = table.getCellByName("A1")
    owner = object()

    class Point:
        def getText(self):
            return owner

        def getStart(self):
            return "point"

        def getPropertyValue(self, name):
            return {"TextTable": table, "Cell": cell}[name]

    layout = [[table, True, 10, 20, [{
        "name": "A1", "cell": cell, "table": table,
        "start": 10, "end": 15, "mapped": False,
    }]]]
    with pytest.raises(ops.InvalidRangeError) as error:
        ops.body_offset(object(), Point(), layout)
    assert error.value.code == "offset_mapping_failed"


def test_position_at_rejects_an_unmapped_table_span():
    table = Table("Table1", [Cell("A1", ["needle"])])
    layout = [[table, True, 10, 20, [{
        "name": "A1", "cell": table.getCellByName("A1"),
        "table": table, "start": 10, "end": 15, "mapped": False,
    }]]]
    with pytest.raises(ops.InvalidRangeError) as error:
        ops.position_at(object(), layout, 12)
    assert error.value.code == "offset_mapping_failed"


def test_table_only_search_does_not_hide_mapping_errors():
    table = Table("Table1", [Cell("A1", ["needle"])])
    layout = [[table, True, 0, 6, [{
        "name": "A1", "cell": table.getCellByName("A1"),
        "table": table, "start": 0, "end": 6, "mapped": False,
    }]]]
    model = SimpleNamespace(
        createSearchDescriptor=SimpleNamespace,
        getText=lambda: object())
    with patch.object(ops, "body_offsets", return_value=layout), \
            patch("plugin.modules.writer.tracked_text.deletions",
                  return_value=[]), \
            pytest.raises(ops.InvalidRangeError) as error:
        format_support.find_text_ranges(model, None, "needle")
    assert error.value.code == "offset_mapping_failed"


def test_text_find_returns_a_structured_mapping_error(monkeypatch):
    error = ops.InvalidRangeError("offset_mapping_failed", "mapping failed")
    monkeypatch.setattr(format_support, "find_text_ranges",
                        lambda *args, **kwargs: (_ for _ in ()).throw(error))
    result = content.FindText().execute(
        SimpleNamespace(doc=object(), ctx=object()), search="needle")
    assert result["status"] == "error"
    assert result["code"] == "offset_mapping_failed"


def test_search_replace_returns_mapping_error_without_editing(monkeypatch):
    error = ops.InvalidRangeError("offset_mapping_failed", "mapping failed")
    monkeypatch.setattr(
        content, "_preserving_search_replace",
        lambda *args, **kwargs: (_ for _ in ()).throw(error))
    context = SimpleNamespace(
        doc=object(), ctx=object(), services=SimpleNamespace(get=lambda _: None))
    result = content.ApplyDocumentContent().execute(
        context, target="search", search="needle", content="replacement")
    assert result["status"] == "error"
    assert result["code"] == "offset_mapping_failed"


def _measure_all(cell):
    return cell.createTextCursor().getString()


def test_cell_spans_are_contiguous_in_writer_cell_order():
    table = Table("Table1", [
        Cell("A1", ["aa"]), Cell("B1", ["bb"]),
        Cell("A2", ["cc", "dd"]), Cell("B2", []),
    ])
    spans = ops._cell_spans(table, 10, 10 + 4 + 4 + 8 + 2 - 1)
    assert [(s["name"], s["start"], s["end"]) for s in spans] == [
        ("A1", 10, 13), ("B1", 14, 17),
        ("A2", 18, 25), ("B2", 26, 27),
    ]


def test_cell_index_matches_by_name_when_proxies_differ():
    first = Cell("A1", ["aa"])
    other = Cell("B1", ["bb"])
    spans = ops._cell_spans(Table("Table1", [first, other]), 0, 7)
    assert ops._cell_index(spans, other) == 1
    assert ops._cell_index(spans, Cell("B1", [])) == 1
    assert ops._cell_index(spans, Cell("C1", [])) is None


def test_same_table_compares_names():
    left = Table("Table1", [])
    right = Table("Table1", [])
    assert ops._same_table(left, right)
    assert not ops._same_table(left, Table("Table2", []))


def test_nested_table_cell_without_body_mapping_is_not_actionable():
    inner = Table("Inner", [Cell("A1", ["nestedword"])])

    class CellWithTable(Cell):
        def createEnumeration(self):
            return Enum([Para("x"), inner])

    spans = ops._cell_spans(Table("Outer", [Cell("A1", ["outer"]),
                                            CellWithTable("B1", [])]), 10)
    nested = [group for group in spans[1]["nested"]]
    assert nested[0][0]["name"] == "A1"
    assert ops._cell_base(spans, inner, inner.getCellByName("A1")) is None
    with pytest.raises(ops.InvalidRangeError) as error:
        ops.require_mapped_table_spans(inner, nested[0])
    assert error.value.code == "offset_mapping_failed"
