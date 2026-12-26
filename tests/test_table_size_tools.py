# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Optimize Size commands for table_size (§2.7)."""

import pytest

from plugin.modules.writer.tools import table_size as ts


class Row:
    def __init__(self, height, auto=False):
        self.values = {"Height": height, "IsAutoHeight": auto}

    def getPropertyValue(self, name):
        return self.values[name]


class Rows:
    def __init__(self, heights):
        self.rows = [Row(h, i == 1) for i, h in enumerate(heights)]

    def getCount(self):
        return len(self.rows)

    def getByIndex(self, index):
        return self.rows[index]


class Cursor:
    def __init__(self, table, start):
        self.table = table
        self.start = start
        self.end = start
        self.goto_calls = []

    def gotoCellByName(self, name, expand):
        self.goto_calls.append((name, expand))
        if name not in self.table.names:
            return False
        self.end = name
        return True

    def getRangeName(self):
        return (self.start if self.start == self.end
                else "%s:%s" % (self.start, self.end))


class Table:
    def __init__(self, names=("A1", "B1", "C1", "A2", "B2", "C2"),
                 heights=(1000, 2000), separators=(3333, 6666)):
        self.names = list(names)
        self.rows = Rows(heights)
        self.separators = separators
        self.relative_sum = 10000 if separators is not None else None
        self.width = 17000
        self.cursors = []

    def getCellNames(self):
        return list(self.names)

    def getRows(self):
        return self.rows

    def getPropertyValue(self, name):
        if name == "TableColumnRelativeSum":
            if self.relative_sum is None:
                raise KeyError(name)
            return self.relative_sum
        if name == "TableColumnSeparators":
            if self.separators is None:
                raise KeyError(name)
            return ()
        if name == "Width":
            return self.width
        raise KeyError(name)

    def createCursorByCellName(self, name):
        cursor = Cursor(self, name)
        self.cursors.append(cursor)
        return cursor


class SeparatorsTable(Table):
    """Table whose separators are real struct-like objects."""

    def getPropertyValue(self, name):
        if name == "TableColumnSeparators":
            if self.separators is None:
                raise KeyError(name)
            return tuple(type("Sep", (), {"Position": p})()
                         for p in self.separators)
        return super().getPropertyValue(name)


class Tables:
    def __init__(self, table):
        self.table = table

    def hasByName(self, name):
        return name == "Table1"

    def getByName(self, name):
        return self.table

    def getElementNames(self):
        return ("Table1",)


class Dispatcher:
    def __init__(self, table=None, error=None, grow=False):
        self.table = table
        self.error = error
        self.grow = grow
        self.calls = []

    def executeDispatch(self, frame, command, target, flags, args):
        self.calls.append(command)
        if self.error is not None:
            raise self.error
        if self.grow and self.table is not None:
            self.table.rows.rows[-1].values["Height"] = 3000
            self.table.width += 100
        return type("Event", (), {"State": 1})()


class Controller:
    def __init__(self, dispatcher=None):
        self.dispatcher = dispatcher
        self.selected = []
        self.old = object()
        self.frame = object()

    def getFrame(self):
        return self.frame

    def getSelection(self):
        return self.old

    def select(self, value):
        self.selected.append(value)


class Ctx:
    def __init__(self, table, controller):
        class Doc:
            def getTextTables(inner_self):
                return Tables(table)

            def getCurrentController(inner_self):
                return controller

        class ServiceManager:
            def createInstanceWithContext(inner_self, name, context):
                assert name == "com.sun.star.frame.DispatchHelper"
                return controller.dispatcher

        self.doc = Doc()
        self.ctx = type("Context", (), {"ServiceManager": ServiceManager()})()


def run(table, controller, action="distribute_rows"):
    return ts.TableSize().execute(Ctx(table, controller),
                                  table_name="Table1", action=action)


def test_actions_match_writer_toolbar():
    assert ts.ACTIONS == {
        "minimal_row_height": ".uno:SetMinimalRowHeight",
        "minimal_column_width": ".uno:SetMinimalColumnWidth",
        "optimal_row_height": ".uno:SetOptimalRowHeight",
        "optimal_column_width": ".uno:SetOptimalColumnWidth",
        "distribute_rows": ".uno:DistributeRows",
        "distribute_columns": ".uno:DistributeColumns",
    }


def test_last_cell_name_handles_irregular_and_dotted_names():
    table = Table(names=("A1", "B1", "A2", "B2", "C2", "A3", "C3"))
    assert ts.last_cell_name(table.getCellNames()) == "C3"
    dotted = ("A1", "B1", "A2", "B2.1.1", "B2.2.1")
    assert ts.last_cell_name(dotted) == "B2.2.1"
    with pytest.raises(ValueError):
        ts.last_cell_name(["bad"])


@pytest.mark.parametrize("action", sorted(ts.ACTIONS))
def test_each_action_dispatches_its_command(action):
    table = SeparatorsTable()
    controller = Controller(Dispatcher(table=table, grow=True))
    result = run(table, controller, action)
    assert result["status"] == "ok"
    assert result["action"] == action
    assert result["command"] == ts.ACTIONS[action]
    assert controller.dispatcher.calls == [ts.ACTIONS[action]]
    assert result["selection"] == "A1:C2"
    assert result["changed"] is True
    # The table cursor is selected for the dispatch, then the old selection
    # is put back.
    assert isinstance(controller.selected[0], Cursor)
    assert controller.selected[-1] is controller.old


def test_geometry_reads_heights_and_separators():
    table = SeparatorsTable(heights=(1000, 2500), separators=(2000, 4000))
    geometry = ts.geometry(table)
    assert geometry["row_heights_mm"] == [10.0, 25.0]
    assert geometry["auto_height"] == [False, True]
    assert geometry["column_separators"] == [2000, 4000]
    assert geometry["column_relative_sum"] == 10000
    assert geometry["table_width_mm"] == 170
    irregular = Table(separators=None)
    assert ts.geometry(irregular)["column_separators"] is None


def test_geometry_change_distinguishes_no_change_from_unmeasurable():
    before = {
        "row_heights_mm": [10.0], "auto_height": [False],
        "table_width_mm": 170, "column_separators": None,
    }
    after = dict(before)
    assert ts._geometry_change(before, after, "distribute_rows") is False
    assert ts._geometry_change(before, after, "distribute_columns") is None
    after["table_width_mm"] = 171
    assert ts._geometry_change(before, after, "distribute_columns") is True


def test_invalid_action_and_missing_table():
    controller = Controller(Dispatcher())
    bad = ts.TableSize().execute(Ctx(Table(), controller),
                                 table_name="Table1", action="sideways")
    assert bad["status"] == "error" and bad["code"] == "invalid_params"
    bad = ts.TableSize().execute(Ctx(Table(), controller),
                                 table_name="Missing", action="distribute_rows")
    assert bad["status"] == "error" and bad["code"] == "table_not_found"


def test_dispatch_failure_restores_selection():
    controller = Controller(Dispatcher(error=RuntimeError("boom")))
    result = run(Table(), controller)
    assert result["status"] == "error" and result["code"] == "uno_error"
    assert "boom" in result["message"]
    assert controller.selected[-1] is controller.old


def test_selection_failure_is_reported():
    table = Table()
    controller = Controller(Dispatcher(table=table))
    table.names = []
    result = run(table, controller)
    assert result["status"] == "error" and result["code"] == "uno_failed"
    assert controller.selected[-1] is controller.old
