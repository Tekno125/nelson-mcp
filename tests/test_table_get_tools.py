# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Vertical cell alignment (table_set) and its reader (table_get)."""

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
