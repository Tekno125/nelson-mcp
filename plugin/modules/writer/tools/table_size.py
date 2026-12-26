# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Run Writer's Optimize Size commands on a table.

The Writer Table toolbar has six commands (``optimizetablebar.xml``). None of
them is a property of a Writer text table: a row object exposes only ``Height``
and ``IsAutoHeight``, a column object is not exposed at all, and
``OptimalHeight``/``OptimalWidth`` belong to the *Calc* services
``com.sun.star.table.TableRow``/``TableColumn``. They therefore have to be
dispatched as ``.uno:`` commands, exactly as the toolbar does.

Writer applies the commands to the selected cells. ``controller.select(table)``
is not enough — Writer reports a generic ``SwXTextRanges`` selection and the
dispatch changes nothing. Selecting an ``XTextTableCursor`` that covers the
whole table yields ``SwXTextTableCursor``, which works on regular and
irregular tables alike.
"""

import re

from plugin.framework.tool_base import ToolBase

# The six buttons in Writer's "Optimize Size" toolbar, in menu order.
ACTIONS = {
    "minimal_row_height": ".uno:SetMinimalRowHeight",
    "minimal_column_width": ".uno:SetMinimalColumnWidth",
    "optimal_row_height": ".uno:SetOptimalRowHeight",
    "optimal_column_width": ".uno:SetOptimalColumnWidth",
    "distribute_rows": ".uno:DistributeRows",
    "distribute_columns": ".uno:DistributeColumns",
}

# Plain names are A1, B2, ...; cells created by split/merge may be B2.1.1.
_CELL = re.compile(r"^([A-Za-z]+)([1-9]\d*)(?:\.\d+)*$")


class SizeError(ValueError):
    """A validation failure with a stable error code for the tool response."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def _parse(name):
    """Return (column, row) as 0-based integers for a cell name."""
    match = _CELL.match(str(name).strip().upper())
    if not match:
        raise SizeError("invalid_params", "Invalid cell name '%s'." % name)
    letters, digits = match.groups()
    column = 0
    for char in letters:
        column = column * 26 + (ord(char) - ord("A") + 1)
    return column - 1, int(digits) - 1


def last_cell_name(names):
    """Pick the bottom-right existing cell of a (possibly irregular) table."""
    parsed = []
    for name in names:
        try:
            col, row = _parse(name)
        except SizeError:
            continue
        parsed.append((col, row, str(name).strip().upper()))
    if not parsed:
        raise SizeError("uno_failed", "The table has no selectable cells.")
    last_row = max(row for _, row, _ in parsed)
    # The name breaks ties between cells of the same column (dotted names from
    # a split sort left-to-right: B2.1.1 before B2.2.1).
    return max((entry for entry in parsed if entry[1] == last_row),
               key=lambda entry: (entry[0], entry[2]))[2]


def geometry(table):
    """Read row heights and column separators straight from the live table."""
    rows = table.getRows()
    heights = []
    auto = []
    for index in range(rows.getCount()):
        row = rows.getByIndex(index)
        heights.append(round(int(row.getPropertyValue("Height")) / 100.0, 2))
        auto.append(bool(row.getPropertyValue("IsAutoHeight")))
    separators = None
    relative_sum = None
    try:
        relative_sum = int(table.getPropertyValue("TableColumnRelativeSum"))
        separators = [int(sep.Position)
                      for sep in table.getPropertyValue("TableColumnSeparators")]
    except Exception:
        # Irregular tables do not expose table-level separators; the row-level
        # ones are not comparable across rows, so mark them unavailable.
        separators = None
    try:
        table_width = int(table.getPropertyValue("Width"))
    except Exception:
        table_width = None
    return {
        "row_heights_mm": heights,
        "auto_height": auto,
        "table_width_mm": (
            round(table_width / 100.0, 2) if table_width is not None else None),
        "column_relative_sum": relative_sum,
        "column_separators": separators,
    }


def _geometry_change(before, after, action):
    """Return a measured change, or None when relevant geometry is unavailable."""
    if action in ("minimal_row_height", "optimal_row_height",
                  "distribute_rows"):
        fields = ("row_heights_mm", "auto_height")
        if any(before.get(field) is None or after.get(field) is None
               for field in fields):
            return None
        return any(before[field] != after[field] for field in fields)

    # A width change proves a change, but unchanged table width alone cannot
    # prove that individual columns stayed the same. Separators are required
    # to report an unchanged column layout.
    if (before.get("table_width_mm") is not None
            and after.get("table_width_mm") is not None
            and before["table_width_mm"] != after["table_width_mm"]):
        return True
    old_separators = before.get("column_separators")
    new_separators = after.get("column_separators")
    if old_separators is None or new_separators is None:
        return None
    return old_separators != new_separators


def select_all_cells(table, controller):
    """Select every cell with a table cursor so Writer's dispatch applies."""
    names = list(table.getCellNames())
    if not names:
        raise SizeError("uno_failed", "The table has no cells.")
    first = "A1" if "A1" in names else names[0]
    last = last_cell_name(names)
    cursor = table.createCursorByCellName(first)
    if last != first and cursor.gotoCellByName(last, True) is False:
        raise SizeError("uno_failed", "Cannot select up to '%s'." % last)
    controller.select(cursor)
    return cursor


class TableSize(ToolBase):
    """Apply one of Writer's six Optimize Size commands to a table."""

    name = "table_size"
    intent = "edit"
    description = (
        "Resize a Writer table the same way as the Optimize Size toolbar: "
        "minimal_row_height, minimal_column_width, optimal_row_height, "
        "optimal_column_width, distribute_rows or distribute_columns. "
        "The whole table is selected internally; the previous selection is "
        "restored afterwards. changed is null when UNO does not expose enough "
        "geometry to verify whether the layout changed."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name from table_list.",
            },
            "action": {
                "type": "string",
                "enum": sorted(ACTIONS),
                "description": "Which Optimize Size command to run.",
            },
        },
        "required": ["table_name", "action"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        action = kwargs.get("action")
        command = ACTIONS.get(action)
        if command is None:
            return {"status": "error", "code": "invalid_params",
                    "message": "action must be one of %s." % ", ".join(sorted(ACTIONS)),
                    "retryable": False}

        tables = ctx.doc.getTextTables()
        table_name = kwargs.get("table_name", "")
        if not tables.hasByName(table_name):
            return {"status": "error", "code": "table_not_found",
                    "message": "Table '%s' not found." % table_name,
                    "available": list(tables.getElementNames()),
                    "retryable": False}

        table = tables.getByName(table_name)
        controller = ctx.doc.getCurrentController()
        if controller is None:
            return {"status": "error", "code": "uno_failed",
                    "message": "The document has no controller for dispatching.",
                    "retryable": False}
        frame = controller.getFrame()
        if frame is None:
            return {"status": "error", "code": "uno_failed",
                    "message": "The document has no frame for dispatching.",
                    "retryable": False}

        before = geometry(table)
        try:
            old_selection = controller.getSelection()
        except Exception:
            old_selection = None
        dispatch_state = None
        try:
            cursor = select_all_cells(table, controller)
            selected = cursor.getRangeName()
            dispatcher = ctx.ctx.ServiceManager.createInstanceWithContext(
                "com.sun.star.frame.DispatchHelper", ctx.ctx)
            event = dispatcher.executeDispatch(frame, command, "", 0, ())
            if event is not None:
                dispatch_state = int(getattr(event, "State", 0))
        except SizeError as exc:
            _restore(controller, old_selection)
            return {"status": "error", "code": exc.code,
                    "message": str(exc), "retryable": False}
        except Exception as exc:
            _restore(controller, old_selection)
            return {"status": "error", "code": "uno_error",
                    "message": str(exc), "retryable": False}
        _restore(controller, old_selection)

        after = geometry(table)
        return {
            "status": "ok",
            "table_name": table_name,
            "action": action,
            "command": command,
            "selection": selected,
            "dispatch_state": dispatch_state,
            "geometry_before": before,
            "geometry_after": after,
            "changed": _geometry_change(before, after, action),
        }


def _restore(controller, selection):
    """Put the user's previous selection back, best effort."""
    if selection is None:
        return
    try:
        controller.select(selection)
    except Exception:
        pass
