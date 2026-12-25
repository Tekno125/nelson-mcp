# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Merge and split cells of a Writer table.

Writer/UNO owns the structural change: ``XTextTableCursor.mergeRange()`` and
``splitRange(nCount, bHorizontal)``. This tool only selects and validates the
target range and reports the resulting cell names.

``splitRange(nCount, ...)`` takes the number of *new* cells to add, while the
Writer dialog (and this tool's ``count``) means the total number of pieces.
Therefore UNO receives ``count - 1``: asking for 2 pieces adds 1 cell.
"""

import re

from plugin.framework.tool_base import ToolBase

_CELL = re.compile(r"^([A-Za-z]+)([1-9]\d*)$")
_RANGE = re.compile(r"^([A-Za-z]+[1-9]\d*):([A-Za-z]+[1-9]\d*)$")

MIN_COUNT = 2
MAX_COUNT = 20


class TargetError(ValueError):
    """A validation failure with a stable error code for the tool response."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def parse_cell(name):
    """Return (column, row) as 0-based integers for a plain cell name."""
    if not isinstance(name, str):
        raise TargetError("invalid_params", "Cell names must be strings.")
    match = _CELL.match(name.strip().upper())
    if not match:
        raise TargetError(
            "invalid_params",
            "Invalid cell name '%s'. Use e.g. 'A1'; cells created by a split "
            "(e.g. 'B2.1.1') are not supported by this tool." % name)
    letters, digits = match.groups()
    column = 0
    for char in letters:
        column = column * 26 + (ord(char) - ord("A") + 1)
    return column - 1, int(digits) - 1


def format_cell(column, row):
    """Inverse of parse_cell()."""
    letters = ""
    number = column + 1
    while number:
        number, rest = divmod(number - 1, 26)
        letters = chr(ord("A") + rest) + letters
    return "%s%d" % (letters, row + 1)


def _range_corners(spec):
    """((first_col, first_row), (last_col, last_row)) for 'A1:B2'."""
    if not isinstance(spec, str):
        raise TargetError("invalid_params", "range must be a string like 'A1:B2'.")
    match = _RANGE.match(spec.strip().upper())
    if not match:
        raise TargetError(
            "invalid_params",
            "Invalid range '%s'. Use '<cell>:<cell>', e.g. 'A1:B2'." % spec)
    (first_col, first_row), (last_col, last_row) = [
        parse_cell(name) for name in match.groups()]
    if last_col < first_col or last_row < first_row:
        raise TargetError(
            "invalid_params",
            "Range corners are reversed: '%s'." % spec)
    return (first_col, first_row), (last_col, last_row)


def range_cell_count(spec):
    """Cell count of 'A1:B2' computed arithmetically, without expanding."""
    (first_col, first_row), (last_col, last_row) = _range_corners(spec)
    return (last_col - first_col + 1) * (last_row - first_row + 1)


def parse_range(spec, max_cells=None):
    """Expand 'A1:B2' into an inclusive, row-major list of cell names.

    With max_cells given (the target table's actual cell count), a
    range covering more cells than the table has is refused before
    the expansion: 'A1:A10000000' used to build a ten-million list on
    the main thread before validation ever looked at the table.
    """
    (first_col, first_row), (last_col, last_row) = _range_corners(spec)
    count = (last_col - first_col + 1) * (last_row - first_row + 1)
    if max_cells is not None and count > max_cells:
        raise TargetError(
            "cell_not_found",
            "Range '%s' covers %d cells but the table has only %d."
            % (spec, count, max_cells))
    return [format_cell(col, row)
            for row in range(first_row, last_row + 1)
            for col in range(first_col, last_col + 1)]


def resolve_target(kwargs, max_cells=None):
    """Return unique, validated cell names from `cells` or `range`."""
    cells = kwargs.get("cells")
    spec = kwargs.get("range")
    if cells is not None and spec is not None:
        raise TargetError("invalid_params", "cells and range cannot be combined.")
    if cells is None and spec is None:
        raise TargetError("invalid_params", "cells or range is required.")
    if cells is not None:
        if not isinstance(cells, (list, tuple)) or not cells:
            raise TargetError(
                "invalid_params", "cells must be a non-empty array of cell names.")
        names = []
        for item in cells:
            if not isinstance(item, str) or not item.strip():
                raise TargetError(
                    "invalid_params", "cells must contain non-empty cell names.")
            name = item.strip().upper()
            parse_cell(name)
            if name not in names:
                names.append(name)
        return names
    return parse_range(spec, max_cells=max_cells)


def rectangular_cells(names, available):
    """Check that all names exist and exactly fill a rectangle.

    Returns (ordered names, top-left, bottom-right). A missing grid slot means
    a merged cell lives inside the range; extra names outside the bounding box
    mean an L-shaped selection. Both are refused rather than passed to UNO.
    """
    coords = [parse_cell(name) for name in names]
    present = {str(name).upper() for name in available}
    missing = [name for name in names if name not in present]
    if missing:
        shown = ", ".join(missing[:10])
        if len(missing) > 10:
            shown += " and %d more" % (len(missing) - 10)
        raise TargetError(
            "cell_not_found",
            "Cell(s) not found in the table: %s." % shown)
    first_col = min(col for col, _ in coords)
    last_col = max(col for col, _ in coords)
    first_row = min(row for _, row in coords)
    last_row = max(row for _, row in coords)
    given = set(names)
    box_count = (last_col - first_col + 1) * (last_row - first_row + 1)
    if box_count != len(given):
        # Non-rectangular: name the holes only when the box is small
        # enough to list them; a sparse pair of far-apart cells must
        # not expand their whole bounding box just to report it.
        if box_count > 10000:
            raise TargetError(
                "non_rectangular",
                "Cells must form a rectangular range; %d cells missing "
                "from the bounding box." % (box_count - len(given)))
        ordered = [format_cell(col, row)
                   for row in range(first_row, last_row + 1)
                   for col in range(first_col, last_col + 1)]
        holes = sorted(set(ordered) - given)
        raise TargetError(
            "non_rectangular",
            "Cells must form a rectangular range; missing %s."
            % (", ".join(holes) or "part of the bounding box"))
    # Row-major order matches the cursor's selection order.
    ordered = [format_cell(col, row)
               for row in range(first_row, last_row + 1)
               for col in range(first_col, last_col + 1)]
    return ordered, ordered[0], ordered[-1]


def split_direction_to_uno(direction):
    """Map the Writer dialog's direction to XTextTableCursor.splitRange().

    In the Writer dialog, "Horizontally" cuts across the table and therefore
    adds rows, while "Vertically" adds columns. LibreOffice's implementation
    agrees: SwXTextTableCursor::splitRange() passes !Horizontal as bVert to
    SwDoc::SplitTable(); bVert=true calls SplitCol, bVert=false calls SplitRow.
    (The prose in XTextTableCursor.idl says the opposite — the source and the
    help page are authoritative; the smoke check verifies it live.)
    """
    mapping = {"horizontal": True, "vertical": False}
    if direction not in mapping:
        raise TargetError(
            "invalid_params",
            "direction must be one of %s." % ", ".join(mapping))
    return mapping[direction]


def select_range(table, top_left, bottom_right):
    """Select the range with a table cursor and verify what it selected."""
    try:
        cursor = table.createCursorByCellName(top_left)
        if (bottom_right != top_left
                and not cursor.gotoCellByName(bottom_right, True)):
            raise TargetError(
                "uno_failed", "Cannot extend the selection to '%s'." % bottom_right)
        selected = cursor.getRangeName()
    except TargetError:
        raise
    except Exception as exc:
        raise TargetError("uno_error", "Could not select cells: %s" % exc)
    expected = (top_left if top_left == bottom_right
                else "%s:%s" % (top_left, bottom_right))
    if selected != expected:
        raise TargetError(
            "uno_failed",
            "Cursor selected '%s', expected '%s'." % (selected, expected))
    return cursor, selected


class TableCells(ToolBase):
    """Merge or split cells of a Writer table."""

    name = "table_cells"
    intent = "edit"
    description = (
        "Merge a rectangular range of Writer table cells into one, or split "
        "cells into rows (direction=horizontal) or columns (direction=vertical). "
        "Select with cells=['A1','B1'] or range='A1:B2' (not both). "
        "Already merged or split cells with dotted names are not supported."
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
                "enum": ["merge", "split"],
                "description": "Merge or split the selected cells.",
            },
            "cells": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Exact cell names, e.g. ['A1', 'B1'].",
            },
            "range": {
                "type": "string",
                "description": "A rectangular range, e.g. 'A1:B2'.",
            },
            "count": {
                "type": "integer",
                "description": (
                    "Total pieces per cell when splitting (default: 2, 2-20). "
                    "The Writer dialog uses the same meaning; UNO receives "
                    "count-1 because splitRange counts only the added cells."
                ),
            },
            "direction": {
                "type": "string",
                "enum": ["horizontal", "vertical"],
                "description": (
                    "Split direction: horizontal adds rows, vertical adds "
                    "columns (as in the Writer Split Cells dialog)."
                ),
            },
        },
        "required": ["table_name", "action"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        action = kwargs.get("action")
        tables = ctx.doc.getTextTables()
        if not tables.hasByName(table_name):
            return {"status": "error", "code": "table_not_found",
                    "message": "Table '%s' not found." % table_name,
                    "available": list(tables.getElementNames()),
                    "retryable": False}

        table = tables.getByName(table_name)
        direction = None
        count = None
        horizontal = None
        try:
            names = resolve_target(
                kwargs, max_cells=len(table.getCellNames()))
            if action == "merge":
                if len(names) < 2:
                    raise TargetError(
                        "invalid_params", "merge needs at least two cells.")
                if (kwargs.get("count") is not None
                        or kwargs.get("direction") is not None):
                    raise TargetError(
                        "invalid_params", "count and direction are only for split.")
            else:
                direction = kwargs.get("direction")
                if direction is None:
                    raise TargetError(
                        "invalid_params", "direction is required for split.")
                count = kwargs.get("count", 2)
                if isinstance(count, bool) or not isinstance(count, int) \
                        or not MIN_COUNT <= count <= MAX_COUNT:
                    raise TargetError(
                        "invalid_params",
                        "count must be an integer between %d and %d."
                        % (MIN_COUNT, MAX_COUNT))
            ordered, top_left, bottom_right = rectangular_cells(
                names, table.getCellNames())
            if action != "merge":
                # Validate the direction once and reuse the mapped value below.
                horizontal = split_direction_to_uno(direction)
            before = list(table.getCellNames())
            cursor, selected = select_range(table, top_left, bottom_right)
            if action == "merge":
                done = cursor.mergeRange()
            else:
                # count is the total number of pieces (dialog semantics);
                # splitRange() takes the number of cells to add on top of the
                # original, so it gets count-1.
                done = cursor.splitRange(count - 1, horizontal)
        except TargetError as exc:
            return {"status": "error", "code": exc.code,
                    "message": str(exc), "retryable": False}
        except Exception as exc:
            return {"status": "error", "code": "uno_error",
                    "message": str(exc), "retryable": False}

        if not done:
            return {"status": "error", "code": "uno_failed",
                    "message": "Writer did not apply the %s." % action,
                    "retryable": False}

        after = list(table.getCellNames())
        result = {
            "status": "ok",
            "table_name": table_name,
            "action": action,
            "selected": ordered,
            "range_name": selected,
            "cells_before": before,
            "cells_after": after,
            "added": [name for name in after if name not in before],
            "removed": [name for name in before if name not in after],
        }
        if action == "split":
            result["direction"] = direction
            result["count"] = count
            result["note"] = (
                "Into equal proportions is not available through splitRange(); "
                "cell sizes follow LibreOffice defaults.")
        return result
