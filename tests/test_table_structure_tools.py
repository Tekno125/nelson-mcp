# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Position words and cell targets for table_structure (§2.10)."""

import pytest

from plugin.modules.writer.tools import tables as t


class Target:
    def __init__(self, count):
        self.count = count
        self.calls = []

    def getCount(self):
        return self.count

    def insertByIndex(self, index, count):
        self.calls.append(("insert", index, count))
        self.count += count

    def removeByIndex(self, index, count):
        self.calls.append(("remove", index, count))
        self.count -= count


class Table:
    def __init__(self, names=("A1", "B1", "A2", "B2"), rows=2, cols=2):
        self.names = list(names)
        self.rows = Target(rows)
        self.columns = Target(cols)

    def getCellNames(self):
        return list(self.names)

    def getRows(self):
        return self.rows

    def getColumns(self):
        return self.columns


class Tables:
    def __init__(self, table):
        self.table = table

    def hasByName(self, name):
        return name == "Table1"

    def getByName(self, name):
        return self.table


class Ctx:
    def __init__(self, table):
        class Doc:
            def getTextTables(inner_self):
                return Tables(table)
        self.doc = Doc()


def run(table, **kwargs):
    return t.TableStructure().execute(Ctx(table), table_name="Table1", **kwargs)


def test_position_translation():
    table = Table()
    assert t.structure_index(table, "rows", at_index=1,
                             position="above") == 1
    assert t.structure_index(table, "rows", at_index=1,
                             position="below") == 2
    assert t.structure_index(table, "columns", at_index=0,
                             position="before") == 0
    assert t.structure_index(table, "columns", at_index=0,
                             position="after") == 1
    # No position keeps the original meaning of at_index.
    assert t.structure_index(table, "rows", at_index=1) == 1
    assert t.structure_index(table, "rows") is None


def test_position_validation():
    table = Table()
    for kwargs in (
            {"at_index": 0, "cell": "A1", "position": "above"},
            {"position": "above"},
            {"at_index": 0, "position": "before"},       # rows: above/below
            {"at_index": 0, "position": "after"},        # rows: above/below
            {"cell": "Z9", "position": "below"}):
        with pytest.raises(ValueError):
            t.structure_index(table, "rows", **kwargs)
    with pytest.raises(ValueError):
        t.structure_index(table, "columns", at_index=0, position="above")


def test_cell_target_uses_real_cell_names():
    table = Table()
    assert t.structure_index(table, "rows", cell="A2") == 1
    assert t.structure_index(table, "columns", cell="B1") == 1
    assert t.structure_index(table, "columns", cell="B1",
                             position="after") == 2
    # Merged cells keep their row (#45).
    irregular = Table(names=("A1", "A2", "B2", "A3"))
    assert t.structure_index(irregular, "rows", cell="B2") == 1


def test_insert_below_a_row_and_after_a_column():
    table = Table()
    result = run(table, action="add", axis="rows", at_index=0,
                 position="below", count=2)
    assert result["status"] == "ok"
    assert result["effective_index"] == 1
    assert table.rows.calls == [("insert", 1, 2)]
    assert result["total"] == 4

    table = Table()
    result = run(table, action="add", axis="columns", cell="A1",
                 position="after")
    assert result["status"] == "ok"
    assert result["effective_index"] == 1
    assert table.columns.calls == [("insert", 1, 1)]


def test_delete_can_use_a_cell_and_position_is_refused():
    table = Table()
    result = run(table, action="delete", axis="rows", cell="B2")
    assert result["status"] == "ok"
    assert table.rows.calls == [("remove", 1, 1)]

    result = run(table, action="delete", axis="rows", at_index=0,
                 position="above")
    assert result["status"] == "error" and result["retryable"] is False
    assert "only for adding" in result["message"]


def test_count_and_at_index_are_strict_integers():
    for kwargs in ({"count": 0}, {"count": -1}, {"count": True},
                   {"count": 1.5}, {"count": "2"},
                   {"count": t.MAX_TABLE_STRUCTURE_COUNT + 1},
                   {"at_index": -1, "position": "below"},
                   {"at_index": True}):
        table = Table()
        result = run(table, action="add", axis="rows", **kwargs)
        assert result["status"] == "error", kwargs
        assert result["code"] == "invalid_params", kwargs
        assert result["retryable"] is False
        assert table.rows.calls == [] and table.columns.calls == []


def test_add_cannot_exceed_total_table_cell_limit():
    table = Table(rows=1, cols=t.MAX_TABLE_CELLS)
    result = run(table, action="add", axis="rows")
    assert result["status"] == "error"
    assert result["code"] == "invalid_params"
    assert table.rows.calls == []


def test_delete_count_cannot_extend_past_table_end():
    table = Table()
    result = run(table, action="delete", axis="rows", at_index=1, count=2)
    assert result["status"] == "error"
    assert result["code"] == "invalid_params"
    assert table.rows.calls == []


def test_cell_names_are_case_insensitive():
    table = Table()
    assert t.structure_index(table, "rows", cell="b2") == 1
    assert t.structure_index(table, "columns", cell="b1") == 1
    result = run(table, action="delete", axis="rows", cell="b2")
    assert result["status"] == "ok"
    assert table.rows.calls == [("remove", 1, 1)]


def test_uno_failure_uses_the_structured_error_shape():
    table = Table()

    def boom(_index, _count):
        raise RuntimeError("nope")

    table.rows.insertByIndex = boom
    result = run(table, action="add", axis="rows")
    assert result["status"] == "error"
    assert result["code"] == "execution_error"
    assert result["retryable"] is False
    assert "error" not in result


def test_legacy_append_and_schema():
    table = Table()
    result = run(table, action="add", axis="rows")
    assert result["status"] == "ok"
    assert table.rows.calls == [("insert", 2, 1)]

    tool = t.TableStructure()
    ok, error = tool.validate(table_name="Table1", action="add",
                              axis="rows", position="below", cell="A1")
    assert ok is True and error is None
    ok, error = tool.validate(table_name="Table1", action="add",
                              axis="rows", position="sideways")
    assert ok is False and "Allowed" in error
