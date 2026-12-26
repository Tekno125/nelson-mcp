# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Vertical cell alignment (table_set) and its reader (table_get)."""

from types import SimpleNamespace

import pytest

from plugin.modules.writer.tools import table_get as g
from plugin.modules.writer.tools import tables as t


class Info:
    def __init__(self, names):
        self.names = set(names)

    def hasPropertyByName(self, name):
        return name in self.names


class Cell:
    def __init__(self, **props):
        self.props = props

    def getString(self):
        return self.props.get("text", "")

    def setValue(self, value):
        self.props["value"] = value

    def setString(self, value):
        self.props["text"] = value

    def getPropertySetInfo(self):
        return Info(self.props)

    def getPropertyValue(self, name):
        return self.props[name]

    def setPropertyValue(self, name, value):
        self.props[name] = value


class Table:
    def __init__(self, names, cells, **props):
        self.names = list(names)
        self.cells = cells
        self.props = props

    def getCellNames(self):
        return list(self.names)

    def getCellByName(self, name):
        return self.cells[name]

    def getColumns(self):
        return SimpleNamespace(getCount=lambda: 2)

    def getRows(self):
        row_count = max((int(name[1:]) for name in self.names), default=0)
        return SimpleNamespace(getCount=lambda: row_count)

    def getPropertySetInfo(self):
        return Info(self.props)

    def getPropertyValue(self, name):
        return self.props[name]

    def setPropertyValue(self, name, value):
        self.props[name] = value


class Tables:
    def __init__(self, table):
        self.table = table

    def hasByName(self, name):
        return name == "Table1"

    def getByName(self, name):
        return self.table

    def getElementNames(self):
        return ["Table1"] if self.table else []


class Doc:
    def __init__(self, table):
        self.tables = Tables(table)

    def getTextTables(self):
        return self.tables


class Ctx:
    def __init__(self, table):
        self.doc = Doc(table)


def constants(name):
    """Fake uno.getConstantByName using the documented numbers."""
    prefix = "com.sun.star.text.VertOrientation."
    values = {"TOP": 1, "CENTER": 2, "BOTTOM": 3}
    return values[name[len(prefix):]]


def test_vertical_orient_uses_uno_constants_and_refuses_unknown():
    assert t.vertical_orient("top", constants) == 1
    assert t.vertical_orient("center", constants) == 2
    assert t.vertical_orient("bottom", constants) == 3
    with pytest.raises(ValueError) as exc:
        t.vertical_orient("middle", constants)
    assert "top" in str(exc.value)


def test_vertical_orient_falls_back_when_uno_constant_missing():
    def broken(name):
        raise RuntimeError("no UNO here")

    assert t.vertical_orient("bottom", broken) == 3


def test_table_set_writes_vertical_to_every_cell():
    cells = {n: Cell(VertOrient=0) for n in ("A1", "B1", "A2", "B2")}
    table = Table(cells, cells)
    result = t.SetTableProperties().execute(Ctx(table), table_name="Table1",
                                            vertical="center")
    assert result["status"] == "ok"
    assert "vertical" in result["updated"]
    assert result["vertical_cells"] == 4
    assert all(cell.props["VertOrient"] == 2 for cell in cells.values())


def test_table_set_schema_rejects_unknown_vertical():
    tool = t.SetTableProperties()
    assert tool.is_mutation is True
    ok, error = tool.validate(table_name="Table1", vertical="center")
    assert ok is True and error is None
    ok, error = tool.validate(table_name="Table1", vertical="middle")
    assert ok is False and "Allowed" in error


def test_orientation_maps_and_readable_orientation():
    maps = g.orientation_maps(constants)
    assert g.readable_orientation(2, "VertOrientation", maps) == "center"
    assert g.readable_orientation(3, "HoriOrientation", maps) == "left"
    assert g.readable_orientation(None, "VertOrientation", maps) is None
    assert g.readable_orientation(99, "VertOrientation", maps) is None
    assert g.hex_color(0xFF0000) == "#FF0000"
    assert g.hex_color(None) is None


def test_table_get_reads_layout_and_vertical_back():
    cells = {n: Cell(VertOrient=2) for n in ("A1", "B1", "A2", "B2")}
    table = Table(cells, cells, Width=12000, HoriOrient=2,
                  RepeatHeadline=True, HeaderRowCount=1,
                  BackTransparent=False, BackColor=0xFFFF00)
    tool = g.TableGet()
    assert tool.is_mutation is False
    assert tool.doc_types == ["writer"]
    ok, error = tool.validate(table_name="Table1", include_cells=True)
    assert ok is True and error is None

    got = tool.execute(Ctx(table), table_name="Table1", include_cells=True)
    assert got["status"] == "ok"
    assert (got["rows"], got["cols"]) == (2, 2)
    assert got["layout"] == {
        "width_mm": 120.0, "alignment": "center", "repeat_header": True,
        "header_rows": 1, "bg_color": "#FFFF00",
    }
    assert got["vertical"] == "center" and got["vertical_cells"] == 4
    assert [entry["cell"] for entry in got["cells"]] == [
        "A1", "B1", "A2", "B2"]
    assert all(entry["vertical"] == "center" for entry in got["cells"])


def test_table_get_include_content_adds_cell_strings():
    cells = {
        "A1": Cell(VertOrient=2, text="Soal 1"),
        "B1": Cell(VertOrient=2, text="A. satu"),
        "A2": Cell(VertOrient=2, text="Soal 2"),
        "B2": Cell(VertOrient=2, text="A. dua"),
    }
    table = Table(cells, cells, Width=12000)
    tool = g.TableGet()
    ok, error = tool.validate(table_name="Table1", include_content=True)
    assert ok is True and error is None

    plain = tool.execute(Ctx(table), table_name="Table1")
    assert "data" not in plain

    got = tool.execute(Ctx(table), table_name="Table1",
                       include_content=True)
    assert got["data"] == [
        ["Soal 1", "A. satu"], ["Soal 2", "A. dua"]]
    assert got["layout"]["width_mm"] == 120.0
    assert got["vertical"] == "center"
    assert "cells" not in got


def test_table_get_content_of_irregular_table_keeps_cell_names():
    cells = {
        "A1": Cell(text="x"), "A2": Cell(text="y"), "B2": Cell(text="z"),
    }
    table = Table(cells, cells)
    got = g.TableGet().execute(Ctx(table), table_name="Table1",
                               include_content=True)
    assert got["data"] == [["x"], ["y", "z"]]
    assert got["irregular"] is True
    assert got["cell_names"] == [["A1"], ["A2", "B2"]]
    assert "not a rectangular grid" in got["note"]


def test_table_get_reports_mixed_and_irregular_tables():
    cells = {n: Cell(VertOrient=value)
             for n, value in (("A1", 1), ("A2", 2), ("B2", 2))}
    table = Table(cells, cells)
    got = g.TableGet().execute(Ctx(table), table_name="Table1")
    assert got["vertical"] == "mixed"
    assert got["irregular"] is True
    assert got["cell_names"] == [["A1"], ["A2", "B2"]]
    assert "cells" not in got


def test_table_get_unknown_table():
    got = g.TableGet().execute(Ctx(None), table_name="Missing")
    assert got["status"] == "error" and got["code"] == "table_not_found"
    assert got["retryable"] is False


def _set_table(**kwargs):
    cells = {n: Cell(VertOrient=0) for n in ("A1", "B1", "A2", "B2")}
    table = Table(cells, cells, Width=10000)
    result = t.SetTableProperties().execute(
        Ctx(table), table_name="Table1", **kwargs)
    return result, table


def test_table_set_invalid_values_refused_without_applying():
    # Width is valid in the first case: pre-validation must keep even
    # that from being applied when a later field is invalid.
    for kwargs in ({"width_mm": 120, "bg_color": "rebeccapurple"},
                   {"bg_color": "#123"},
                   {"bg_color": 123},
                   {"width_mm": -5},
                   {"width_mm": "120"},
                   {"column_widths": [0, 0]},
                   {"column_widths": [-1, 2]},
                   {"column_widths": [1]},
                   {"width_mm": 120, "column_widths": [1]},
                   {"column_widths": [1e308, 1e308]},
                   {"column_widths": "12"},
                   {"equal_columns": True, "column_widths": [1, 1]},
                   {"header_rows": -1},
                   {"header_rows": True},
                   {"header_rows": 3},
                   {"alignment": "middle"},
                   {"vertical": "middle"}):
        result, table = _set_table(**kwargs)
        assert result["status"] == "error", kwargs
        assert result["code"] == "invalid_params", kwargs
        assert result["retryable"] is False
        assert table.props == {"Width": 10000}, kwargs


def test_table_set_valid_bg_and_width_apply():
    result, table = _set_table(bg_color="#00FF00", width_mm=150)
    assert result["status"] == "ok"
    assert table.props["BackColor"] == 0x00FF00
    assert table.props["Width"] == 15000


def test_table_create_refuses_non_integer_dimensions():
    ctx = SimpleNamespace(doc=object())
    for kwargs in ({"rows": "3", "cols": 2}, {"rows": True, "cols": 2},
                   {"rows": 1.9, "cols": 2}, {"rows": 0, "cols": 2},
                   {"rows": 2, "cols": -1}, {"rows": 1001, "cols": 100}):
        result = t.CreateTable().execute(ctx, **kwargs)
        assert result["status"] == "error", kwargs
        assert result["code"] == "invalid_params", kwargs


def test_table_write_cell_refuses_null_and_non_finite():
    cells = {"A1": Cell(text="old")}
    table = Table(cells, cells)
    for value in (None, True, "nan", "inf"):
        result = t.WriteTableCell().execute(
            Ctx(table), table_name="Table1", cell="A1", value=value)
        assert result["status"] == "error", value
        assert cells["A1"].props.get("text") == "old"
        assert "value" not in cells["A1"].props
    result = t.WriteTableCell().execute(
        Ctx(table), table_name="Table1", cell="A1", value="42")
    assert result["status"] == "ok"
    assert cells["A1"].props["value"] == 42.0


def test_table_write_row_refuses_bad_types_without_writing():
    cells = {n: Cell(text="old") for n in ("A1", "B1", "A2", "B2")}
    table = Table(cells, cells)
    for kwargs in ({"row": 1.5, "values": ["x"]},
                   {"row": 0, "values": "abc"},
                   {"row": 0, "values": ["x", float("nan")]}):
        result = t.WriteTableRow().execute(
            Ctx(table), table_name="Table1", **kwargs)
        assert result["status"] == "error", kwargs
        assert result["code"] == "invalid_params", kwargs
        assert all(c.props.get("text") == "old" for c in cells.values())
    result = t.WriteTableRow().execute(
        Ctx(table), table_name="Table1", row=0, values=["x", "2"])
    assert result["status"] == "ok"
    assert result["cells_written"] == 2


def test_table_write_row_prevalidates_every_value_before_mutating():
    cells = {n: Cell(text="old") for n in ("A1", "B1", "A2", "B2")}
    table = Table(cells, cells)
    for values in (["new", "nan"], ["new", None], ["new", True],
                   ["new", {"value": "bad"}], ["new", 10 ** 400]):
        result = t.WriteTableRow().execute(
            Ctx(table), table_name="Table1", row=0, values=values)
        assert result["status"] == "error", values
        assert result["code"] == "invalid_params", values
        assert cells["A1"].props.get("text") == "old"
        assert cells["B1"].props.get("text") == "old"


def test_table_write_row_preserves_text_and_numeric_string_behavior():
    cells = {n: Cell(text="old") for n in ("A1", "B1", "A2", "B2")}
    result = t.WriteTableRow().execute(
        Ctx(Table(cells, cells)), table_name="Table1", row=0,
        values=["memo", "2.5"])
    assert result["status"] == "ok"
    assert cells["A1"].props["text"] == "memo"
    assert cells["B1"].props["value"] == 2.5
