# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Cell range validation and merge/split for table_cells (§2.9)."""

import pytest

from plugin.modules.writer.tools import table_cells as tc


class Cursor:
    def __init__(self, table, start):
        self.table = table
        self.start = start
        self.end = start
        self.wrong_range = table.wrong_range
        self.merges = 0
        self.splits = []

    def gotoCellByName(self, name, expand):
        if name not in self.table.names:
            return False
        self.end = name
        return True

    def getRangeName(self):
        if self.wrong_range:
            return "Z9:Z9"
        return self.start if self.start == self.end else \
            "%s:%s" % (self.start, self.end)

    def mergeRange(self):
        self.merges += 1
        self.table.apply()
        return True

    def splitRange(self, count, horizontal):
        self.splits.append((count, horizontal))
        self.table.apply()
        return True


class Table:
    def __init__(self, names=("A1", "B1", "A2", "B2")):
        self.names = list(names)
        self.after_names = None
        self.wrong_range = False
        self.cursors = []

    def apply(self):
        if self.after_names is not None:
            self.names = list(self.after_names)

    def getCellNames(self):
        return list(self.names)

    def createCursorByCellName(self, name):
        cursor = Cursor(self, name)
        self.cursors.append(cursor)
        return cursor


class Tables:
    def __init__(self, table):
        self.table = table

    def hasByName(self, name):
        return name == "Table1"

    def getByName(self, name):
        return self.table

    def getElementNames(self):
        return ("Table1",)


class Ctx:
    def __init__(self, table):
        class Doc:
            def getTextTables(inner_self):
                return Tables(table)
        self.doc = Doc()


def run(table, **kwargs):
    return tc.TableCells().execute(Ctx(table), table_name="Table1", **kwargs)


def test_parse_cell():
    assert tc.parse_cell("A1") == (0, 0)
    assert tc.parse_cell("z9") == (25, 8)
    assert tc.parse_cell("AA2") == (26, 1)
    assert tc.format_cell(0, 0) == "A1"
    assert tc.format_cell(26, 1) == "AA2"
    for bad in ("A0", "1A", "A", "B2.1.1", "", None, 12):
        with pytest.raises(ValueError):
            tc.parse_cell(bad)


def test_parse_range():
    assert tc.parse_range("A1:B2") == ["A1", "B1", "A2", "B2"]
    for bad in ("B2:A1", "b2:a1", "A1", "A1-B2", "A1:C", "A0:B1", None):
        with pytest.raises(ValueError):
            tc.parse_range(bad)


def test_resolve_target():
    assert tc.resolve_target({"cells": ["b1", "A1", "B1"]}) == ["B1", "A1"]
    assert tc.resolve_target({"range": "A1:B1"}) == ["A1", "B1"]
    for kwargs in (
            {"cells": ["A1"], "range": "A1:B1"},
            {},
            {"cells": []},
            {"cells": ["A1", ""]},
            {"cells": [7]},
            {"cells": ["B2.1.1"]},
            {"range": "A1"},
            {"range": 5}):
        with pytest.raises(ValueError):
            tc.resolve_target(kwargs)


def test_rectangular_cells():
    full = ["A1", "B1", "A2", "B2"]
    assert tc.rectangular_cells(full, full) == (full, "A1", "B2")
    with pytest.raises(ValueError) as hole:
        tc.rectangular_cells(["A1", "B2"], ["A1", "B2"])
    assert hole.value.code == "non_rectangular"
    with pytest.raises(ValueError) as gap:
        tc.rectangular_cells(["A1", "B1", "A2"], full)
    assert gap.value.code == "non_rectangular" and "B2" in str(gap.value)
    with pytest.raises(ValueError) as absent:
        tc.rectangular_cells(["A1", "B1"], ["A1"])
    assert absent.value.code == "cell_not_found"
    with pytest.raises(ValueError):
        tc.rectangular_cells(["B2.1.1"], ["B2.1.1"])


def test_parse_range_refuses_more_cells_than_the_table_has():
    # The count is arithmetic: this must refuse without ever building
    # the ten-million-name list it used to expand on the main thread.
    assert tc.range_cell_count("B2:D5") == 12
    with pytest.raises(ValueError) as exc:
        tc.parse_range("A1:A10000000", max_cells=4)
    assert exc.value.code == "cell_not_found"
    with pytest.raises(ValueError) as exc:
        tc.resolve_target({"range": "A1:A10000000"}, max_cells=4)
    assert exc.value.code == "cell_not_found"
    assert tc.parse_range("A1:B2", max_cells=4) == ["A1", "B1", "A2", "B2"]


def test_missing_and_holes_messages_stay_bounded():
    names = ["A%d" % i for i in range(1, 21)]
    with pytest.raises(ValueError) as exc:
        tc.rectangular_cells(names, ["A1"])
    assert exc.value.code == "cell_not_found"
    assert "and 9 more" in str(exc.value)

    with pytest.raises(ValueError) as exc:
        tc.rectangular_cells(["A1", "A100000"], ["A1", "A100000"])
    assert exc.value.code == "non_rectangular"
    assert "cells missing" in str(exc.value)


def test_split_direction_to_uno():
    # Writer dialog: horizontal -> rows -> bHorizontal=True; vertical -> columns.
    assert tc.split_direction_to_uno("horizontal") is True
    assert tc.split_direction_to_uno("vertical") is False
    with pytest.raises(ValueError):
        tc.split_direction_to_uno("sideways")


def test_merge_execute():
    table = Table()
    table.after_names = ["A1", "A2", "B2"]
    result = run(table, action="merge", cells=["A1", "B1"])
    assert result["status"] == "ok"
    assert result["selected"] == ["A1", "B1"]
    assert result["range_name"] == "A1:B1"
    assert result["removed"] == ["B1"] and result["added"] == []
    assert result["cells_after"] == ["A1", "A2", "B2"]
    assert table.cursors[0].merges == 1


def test_split_execute_directions():
    table = Table()
    # count=3 -> three total pieces: the original plus B2.1.1 and B2.2.1.
    dotted = ["A1", "B1", "A2", "B2.1.1", "B2.2.1"]
    table.after_names = dotted
    result = run(table, action="split", cells=["B2"], count=3,
                 direction="vertical")
    assert result["status"] == "ok"
    assert result["direction"] == "vertical" and result["count"] == 3
    assert result["added"] == dotted[3:]
    assert result["removed"] == ["B2"]
    # count is total pieces; splitRange receives the number of added cells.
    assert table.cursors[0].splits == [(2, False)]
    assert "equal proportions" in result["note"]

    table = Table()
    table.after_names = ["A1", "B1", "A2", "B2", "A1.1.1"]
    result = run(table, action="split", range="A1:A1", direction="horizontal")
    assert result["status"] == "ok"
    assert result["count"] == 2 and result["direction"] == "horizontal"
    assert table.cursors[0].splits == [(1, True)]


def test_selection_gate_blocks_mutation():
    table = Table()
    table.wrong_range = True
    result = run(table, action="split", cells=["A1"], direction="horizontal")
    assert result["status"] == "error" and result["code"] == "uno_failed"
    assert table.cursors[0].splits == []


def test_execute_rejections():
    cases = (
        ({"action": "merge", "cells": ["A1", "B2"]}, "non_rectangular"),
        ({"action": "merge", "cells": ["A1", "B1"], "range": "A1:B1"},
         "invalid_params"),
        ({"action": "merge", "cells": ["B2.1.1"]}, "invalid_params"),
        ({"action": "merge", "cells": ["A1"]}, "invalid_params"),
        ({"action": "merge", "range": "A1:B1", "direction": "horizontal"},
         "invalid_params"),
        ({"action": "split", "cells": ["A1"], "count": 1,
          "direction": "horizontal"}, "invalid_params"),
        ({"action": "split", "cells": ["A1"]}, "invalid_params"),
        ({"action": "split", "cells": ["A1"], "count": 3,
          "direction": "sideways"}, "invalid_params"),
    )
    for kwargs, code in cases:
        result = run(Table(), **kwargs)
        assert result["status"] == "error" and result["code"] == code, \
            "%s gave %s" % (kwargs, result)
        assert result["retryable"] is False

    tool = tc.TableCells()
    result = tool.execute(
        Ctx(Table()), table_name="Missing", action="merge", cells=["A1", "B1"])
    assert result["code"] == "table_not_found"


def test_validate_schema():
    tool = tc.TableCells()
    ok, error = tool.validate(table_name="Table1", action="split",
                              direction="horizontal", range="A1")
    assert ok is True and error is None
    ok, error = tool.validate(table_name="Table1", action="sideways")
    assert ok is False and "Allowed" in error
    ok, error = tool.validate(table_name="Table1", action="merge", unknown=1)
    assert ok is False and "Unknown" in error
