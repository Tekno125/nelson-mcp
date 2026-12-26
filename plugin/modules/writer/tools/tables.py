# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Writer table tools."""

import logging
import math
import re

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import strict_int, strict_mm

log = logging.getLogger("nelson.writer")

MAX_TABLE_CELLS = 100_000
MAX_TABLE_STRUCTURE_COUNT = 1_000


class ListTables(ToolBase):
    """List all text tables in the document."""

    name = "table_list"
    aliases = ["list_tables", "table_read", "read_table"]
    intent = "edit"
    description = (
        "List the text tables in the document with their names and "
        "dimensions (rows x cols). Give table_name to read that table's "
        "cell contents instead, as a 2D array. For contents together with "
        "layout in one call, use table_get(include_content=true)."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": (
                    "Read this table's contents instead of listing."
                ),
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    is_mutation = False

    def execute(self, ctx, **kwargs):
        if kwargs.get("table_name"):
            return ReadTable().execute(ctx, **kwargs)
        doc = ctx.doc
        if not hasattr(doc, "getTextTables"):
            return {"status": "error", "message": "Document does not support text tables."}

        tables_sup = doc.getTextTables()
        tables = []
        for name in tables_sup.getElementNames():
            table = tables_sup.getByName(name)
            rows = table_rows(table)
            entry = {"name": name, "rows": len(rows),
                     "cols": max((len(r) for r in rows), default=0)}
            if _irregular(rows):
                entry["irregular"] = True
            tables.append(entry)
        return {"status": "ok", "tables": tables, "count": len(tables)}


def read_table_data(table, rows=None):
    """Return a Writer table's cell strings as a list of rows.

    ``rows`` is the grouped cell-name list from ``table_rows()``; pass it when
    the caller already computed it (table_get needs the same rows for shape).
    """
    if rows is None:
        rows = table_rows(table)
    return [[table.getCellByName(name).getString() for name in row]
            for row in rows]


class ReadTable(ToolBase):
    """Read all cell contents from a named Writer table."""

    name = None  # merged
    intent = "edit"
    description = "Read all cell contents from a named Writer table as a 2D array."
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name from table_list.",
            },
        },
        "required": ["table_name"],
    }
    doc_types = ["writer"]
    is_mutation = False

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        if not table_name:
            return {"status": "error", "message": "table_name is required."}

        doc = ctx.doc
        tables_sup = doc.getTextTables()
        if not tables_sup.hasByName(table_name):
            available = list(tables_sup.getElementNames())
            return {
                "status": "error",
                "message": "Table '%s' not found." % table_name,
                "available": available,
            }

        table = tables_sup.getByName(table_name)
        rows = table_rows(table)
        data = read_table_data(table, rows)
        result = {
            "status": "ok",
            "table_name": table_name,
            "rows": len(rows),
            "cols": max((len(r) for r in rows), default=0),
            "data": data,
        }
        if _irregular(rows):
            # Merged or split cells: rows differ in length, and padding
            # them would put text under the wrong column (GitHub #45).
            result["irregular"] = True
            result["cell_names"] = rows
            result["note"] = (
                "Rows have different numbers of cells (merged or split "
                "cells), so data is not a rectangular grid. cell_names "
                "gives each cell's name, for table_write_cell.")
        return result


class WriteTableCell(ToolBase):
    """Write a value to a specific cell in a Writer table."""

    name = "table_write_cell"
    aliases = ["write_table_cell"]
    intent = "edit"
    description = (
        "Write a value to a specific cell in a named Writer table. "
        "Use Excel-style cell references (e.g. 'A1', 'B2'). "
        "Numeric strings are stored as numbers automatically."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name from table_list.",
            },
            "cell": {
                "type": "string",
                "description": "Cell reference, e.g. 'A1', 'B3'.",
            },
            "value": {
                "type": "string",
                "description": "The value to write.",
            },
        },
        "required": ["table_name", "cell", "value"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        cell_ref = kwargs.get("cell", "")
        value = kwargs.get("value")

        if not table_name or not cell_ref:
            return {"status": "error", "message": "table_name and cell are required."}
        try:
            value_kind, parsed_value = _parse_cell_value(value, "value")
        except ValueError as e:
            return _invalid(str(e))

        doc = ctx.doc
        tables_sup = doc.getTextTables()
        if not tables_sup.hasByName(table_name):
            return {"status": "error", "message": "Table '%s' not found." % table_name}

        table = tables_sup.getByName(table_name)
        cell_obj = table.getCellByName(cell_ref)
        if cell_obj is None:
            return {
                "status": "error",
                "message": "Cell '%s' not found in table '%s'." % (cell_ref, table_name),
            }

        if value_kind == "text":
            cell_obj.setString(parsed_value)
        else:
            cell_obj.setValue(parsed_value)

        return {
            "status": "ok",
            "table": table_name,
            "cell": cell_ref,
            "value": value,
        }


class CreateTable(ToolBase):
    """Create a new table at a paragraph position."""

    name = "table_create"
    aliases = ["create_table"]
    intent = "edit"
    description = (
        "Create a new table at a paragraph position. "
        "The table is inserted relative to the target paragraph. "
        "Provide either a locator string or a paragraph_index. "
        "The table may contain at most 100,000 cells."
    )
    parameters = {
        "type": "object",
        "properties": {
            "rows": {
                "type": "integer",
                "description": "Number of rows (combined table limit: 100,000 cells).",
            },
            "cols": {
                "type": "integer",
                "description": "Number of columns (combined table limit: 100,000 cells).",
            },
            "paragraph_index": {
                "type": "integer",
                "description": "Paragraph index for insertion point.",
            },
            "locator": {
                "type": "string",
                "description": (
                    "Unified locator for insertion point "
                    "(e.g. 'bookmark:NAME', 'heading_text:Title')."
                ),
            },
            "position": {
                "type": "string",
                "enum": ["before", "after"],
                "description": (
                    "Insert before or after the target paragraph "
                    "(default: after)."
                ),
            },
        },
        "required": ["rows", "cols"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        rows = kwargs.get("rows")
        cols = kwargs.get("cols")
        if rows is None or cols is None:
            return {"status": "error", "message": "rows and cols are required."}
        try:
            rows = strict_int(rows, "rows", 1)
            cols = strict_int(cols, "cols", 1)
        except ValueError as e:
            return _invalid(str(e))
        if rows * cols > MAX_TABLE_CELLS:
            return _invalid(
                "rows * cols cannot exceed %d cells." % MAX_TABLE_CELLS)

        paragraph_index = kwargs.get("paragraph_index")
        locator = kwargs.get("locator")
        position = kwargs.get("position", "after")

        doc = ctx.doc
        doc_svc = ctx.services.document

        try:
            # Resolve locator to paragraph index
            if locator is not None and paragraph_index is None:
                resolved = doc_svc.resolve_locator(doc, locator)
                paragraph_index = resolved.get("para_index")

            if paragraph_index is None:
                return {
                    "status": "error",
                    "message": "Provide locator or paragraph_index.",
                }

            # Find the target paragraph element
            target, _ = doc_svc.find_paragraph_element(doc, paragraph_index)
            if target is None:
                return {
                    "status": "error",
                    "message": "Paragraph %d not found." % paragraph_index,
                }
            refused = doc_svc.not_a_paragraph(target, paragraph_index)
            if refused:
                return refused

            # Create and insert the table
            table = doc.createInstance("com.sun.star.text.TextTable")
            table.initialize(rows, cols)

            doc_text = doc.getText()
            if position == "before":
                cursor = doc_text.createTextCursorByRange(target.getStart())
            else:
                cursor = doc_text.createTextCursorByRange(target.getEnd())

            doc_text.insertTextContent(cursor, table, False)

            table_name = table.getName()

            return {
                "status": "ok",
                "table_name": table_name,
                "rows": rows,
                "cols": cols,
            }
        except Exception as e:
            return {"status": "error", "error": str(e)}


# ------------------------------------------------------------------
# DeleteTable
# ------------------------------------------------------------------

class DeleteTable(ToolBase):
    """Delete a table from the document."""

    name = "table_delete"
    aliases = ["delete_table"]
    intent = "edit"
    description = "Delete a named table from the Writer document."
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name from table_list.",
            },
        },
        "required": ["table_name"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        doc = ctx.doc
        tables_sup = doc.getTextTables()
        if not tables_sup.hasByName(table_name):
            return {"status": "error", "message": "Table '%s' not found." % table_name}

        table = tables_sup.getByName(table_name)
        texts = []
        try:
            anchor_text = table.getAnchor().getText()
            if anchor_text is not None:
                texts.append(anchor_text)
        except Exception:
            pass
        # A Writer table anchor often has no XText (getText() returns None).
        # The body text is always a valid owner for a text table.
        texts.append(doc.getText())
        errors = []
        for text in texts:
            try:
                text.removeTextContent(table)
                return {"status": "ok", "deleted": table_name}
            except Exception as e:
                errors.append(str(e))
        return {"status": "error", "error": "; ".join(errors) or
                "Could not remove table '%s'." % table_name}


# ------------------------------------------------------------------
# SetTableProperties
# ------------------------------------------------------------------

class SetTableProperties(ToolBase):
    """Set table layout properties: width, alignment, equal columns."""

    name = "table_set"
    aliases = ["set_table_properties"]
    intent = "edit"
    description = (
        "Set layout properties on a Writer table: width, alignment, "
        "equal-width columns, repeat header row, background color, and "
        "vertical alignment of every cell. Use equal_columns=true to make "
        "all columns the same width."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name from table_list.",
            },
            "width_mm": {
                "type": "number",
                "description": "Table width in millimetres.",
            },
            "equal_columns": {
                "type": "boolean",
                "description": "Set all columns to equal width (default: false).",
            },
            "column_widths": {
                "type": "array",
                "items": {"type": "number"},
                "description": (
                    "Relative column widths (e.g. [1, 2, 1] = 25%/50%/25%). "
                    "Number of values must match number of columns."
                ),
            },
            "alignment": {
                "type": "string",
                "enum": ["left", "center", "right", "full"],
                "description": "Horizontal alignment (default: full = stretch to margins).",
            },
            "repeat_header": {
                "type": "boolean",
                "description": "Repeat first row as header on each page.",
            },
            "header_rows": {
                "type": "integer",
                "description": "Number of header rows to repeat (default: 1).",
            },
            "bg_color": {
                "type": "string",
                "description": "Background color as hex (#RRGGBB) or name.",
            },
            "vertical": {
                "type": "string",
                "enum": ["top", "center", "bottom"],
                "description": (
                    "Vertical alignment applied to every cell "
                    "(com.sun.star.text.VertOrientation)."
                ),
            },
        },
        "required": ["table_name"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        doc = ctx.doc
        tables_sup = doc.getTextTables()
        if not tables_sup.hasByName(table_name):
            return {"status": "error", "message": "Table '%s' not found." % table_name}

        table = tables_sup.getByName(table_name)
        updated = []

        # Validate every field before applying any of them: applying
        # width first and only then discovering a bad colour/widths
        # left the table half-edited behind an error (or, worse, an ok
        # that silently skipped the bad field).
        align_map = {"left": 3, "center": 2, "right": 1, "full": 4, "none": 0}
        width_mm = kwargs.get("width_mm")
        alignment = kwargs.get("alignment")
        equal = kwargs.get("equal_columns", False)
        custom_widths = kwargs.get("column_widths")
        repeat = kwargs.get("repeat_header")
        header_rows = kwargs.get("header_rows")
        bg_color = kwargs.get("bg_color")
        vertical = kwargs.get("vertical")
        try:
            width_hmm = None
            if width_mm is not None:
                width_hmm = int(round(strict_mm(width_mm, "width_mm") * 100))
                if width_hmm <= 0:
                    raise ValueError("width_mm must be > 0.")
            if alignment is not None and alignment not in align_map:
                raise ValueError(
                    "alignment must be one of %s." % ", ".join(align_map))
            if not isinstance(equal, bool):
                raise ValueError("equal_columns must be a boolean.")
            if repeat is not None and not isinstance(repeat, bool):
                raise ValueError("repeat_header must be a boolean.")
            widths = None
            if custom_widths is not None:
                if isinstance(custom_widths, (str, bytes)) or not isinstance(
                        custom_widths, (list, tuple)):
                    raise ValueError("column_widths must be a list of numbers.")
                widths = [strict_mm(w, "column_widths entry")
                          for w in custom_widths]
                if any(w <= 0 for w in widths):
                    raise ValueError("column_widths entries must be > 0.")
                if equal:
                    raise ValueError(
                        "equal_columns and column_widths cannot be combined.")
                try:
                    column_count = table.getColumns().getCount()
                except Exception as e:
                    return _uno_failed("reading table column count", e)
                if len(widths) != column_count:
                    raise ValueError(
                        "column_widths length (%d) != column count (%d)"
                        % (len(widths), column_count))
                try:
                    total_width = math.fsum(widths)
                except OverflowError:
                    raise ValueError("column_widths total must be finite.")
                if not math.isfinite(total_width):
                    raise ValueError("column_widths total must be finite.")
            if header_rows is not None:
                header_rows = strict_int(header_rows, "header_rows", 0)
                try:
                    row_count = table.getRows().getCount()
                except Exception as e:
                    return _uno_failed("reading table row count", e)
                if header_rows > row_count:
                    raise ValueError(
                        "header_rows cannot exceed the table row count (%d)."
                        % row_count)
            color_val = _parse_color(bg_color) if bg_color is not None else None
            vertical_value = (
                vertical_orient(vertical) if vertical is not None else None)
        except ValueError as e:
            return _invalid(str(e))

        # Width
        if width_hmm is not None:
            try:
                table.setPropertyValue("Width", width_hmm)
            except Exception as e:
                return _uno_failed("setting table width", e)
            updated.append("width")

        # Alignment
        if alignment is not None:
            try:
                table.setPropertyValue("HoriOrient", align_map[alignment])
            except Exception as e:
                return _uno_failed("setting table alignment", e)
            updated.append("alignment")

        # Column widths (equal or custom ratios)
        if equal or widths is not None:
            try:
                cols = table.getColumns().getCount()
                rel_sum = table.getPropertyValue("TableColumnRelativeSum")
                seps = list(table.getPropertyValue("TableColumnSeparators"))

                if cols < 2:
                    pass  # single column, nothing to adjust
                elif equal:
                    # Equal-width: place separators at even intervals
                    for i in range(len(seps)):
                        seps[i].Position = int(rel_sum * (i + 1) / cols)
                    table.setPropertyValue("TableColumnSeparators", tuple(seps))
                    updated.append("equal_columns")
                else:
                    # Custom ratios (entries validated > 0 above)
                    total = sum(widths)
                    cumulative = 0
                    for i in range(len(seps)):
                        cumulative += widths[i]
                        seps[i].Position = int(rel_sum * cumulative / total)
                    table.setPropertyValue("TableColumnSeparators", tuple(seps))
                    updated.append("column_widths")
            except Exception as e:
                return _uno_failed("adjusting column widths", e)

        # Repeat header
        if repeat is not None:
            try:
                table.setPropertyValue("RepeatHeadline", repeat)
            except Exception as e:
                return _uno_failed("setting repeat_header", e)
            updated.append("repeat_header")

        if header_rows is not None:
            try:
                table.setPropertyValue("HeaderRowCount", header_rows)
            except Exception as e:
                return _uno_failed("setting header_rows", e)
            updated.append("header_rows")

        # Background color
        if color_val is not None:
            try:
                table.setPropertyValue("BackTransparent", False)
                table.setPropertyValue("BackColor", color_val)
            except Exception as e:
                return _uno_failed("setting bg_color", e)
            updated.append("bg_color")

        # Vertical cell alignment
        vertical_cells = 0
        if vertical is not None:
            try:
                for cell_name in table.getCellNames():
                    table.getCellByName(cell_name).setPropertyValue(
                        "VertOrient", vertical_value)
                    vertical_cells += 1
            except Exception as e:
                return _uno_failed("setting vertical alignment", e)
            updated.append("vertical")

        result = {"status": "ok", "table_name": table_name, "updated": updated}
        if vertical is not None:
            result["vertical_cells"] = vertical_cells
        return result


# ------------------------------------------------------------------
# AddTableRows / AddTableColumns
# ------------------------------------------------------------------

class TableStructure(ToolBase):
    """Add or delete rows/columns of a Writer table."""

    name = "table_structure"
    aliases = {
        "table_add_rows": {"action": "add", "axis": "rows"},
        "table_add_columns": {"action": "add", "axis": "columns"},
        "table_delete_rows": {"action": "delete", "axis": "rows"},
        "table_delete_columns": {"action": "delete", "axis": "columns"},
        "add_table_rows": {"action": "add", "axis": "rows"},
        "add_table_columns": {"action": "add", "axis": "columns"},
        "delete_table_rows": {"action": "delete", "axis": "rows"},
        "delete_table_columns": {"action": "delete", "axis": "columns"},
    }
    intent = "edit"
    description = (
        "Add or delete rows or columns of a Writer table. "
        "Adding without at_index appends at the end; deleting requires "
        "at_index (or cell). For adding, position=above/below (rows) or "
        "before/after (columns) inserts relative to at_index or a cell name "
        "instead of always before it."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name.",
            },
            "action": {
                "type": "string",
                "enum": ["add", "delete"],
                "description": "Whether to add or delete.",
            },
            "axis": {
                "type": "string",
                "enum": ["rows", "columns"],
                "description": "What to add or delete.",
            },
            "count": {
                "type": "integer",
                "description": (
                    "How many (default: 1; add is limited to 1000 per call "
                    "and 100,000 cells total)."
                ),
            },
            "at_index": {
                "type": "integer",
                "description": (
                    "0-based index: insert before it, or first one to "
                    "delete. Required when deleting (unless cell is given); "
                    "appends at the end when adding without it."
                ),
            },
            "position": {
                "type": "string",
                "enum": ["above", "below", "before", "after"],
                "description": (
                    "Insert above/below a row or before/after a column. "
                    "Only for adding, and needs at_index or cell."
                ),
            },
            "cell": {
                "type": "string",
                "description": (
                    "Cell name (e.g. 'B1') used instead of at_index as the "
                    "target row or column."
                ),
            },
        },
        "required": ["table_name", "action", "axis"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        action = kwargs.get("action")
        axis = kwargs.get("axis")
        count = kwargs.get("count", 1)
        at_index = kwargs.get("at_index")
        position = kwargs.get("position")
        cell = kwargs.get("cell")

        if action not in ("add", "delete"):
            return _invalid("action must be 'add' or 'delete'.")
        if axis not in ("rows", "columns"):
            return _invalid("axis must be 'rows' or 'columns'.")
        try:
            count = strict_int(count, "count", 1)
            if at_index is not None:
                at_index = strict_int(at_index, "at_index", 0)
        except ValueError as e:
            return _invalid(str(e))
        if action == "add" and count > MAX_TABLE_STRUCTURE_COUNT:
            return _invalid(
                "count cannot exceed %d per call."
                % MAX_TABLE_STRUCTURE_COUNT)

        tables_sup = ctx.doc.getTextTables()
        if not tables_sup.hasByName(table_name):
            return {"status": "error",
                    "message": "Table '%s' not found." % table_name}
        table = tables_sup.getByName(table_name)
        target = table.getRows() if axis == "rows" else table.getColumns()

        if action == "delete" and position is not None:
            return {"status": "error", "code": "invalid_params",
                    "message": "position is only for adding rows or columns.",
                    "retryable": False}
        if action == "delete" and at_index is None and cell is None:
            return {"status": "error", "code": "invalid_params",
                    "message": "at_index or cell is required when deleting.",
                    "retryable": False}
        try:
            effective_index = structure_index(
                table, axis, at_index, cell, position)
        except ValueError as e:
            return {"status": "error", "code": "invalid_params",
                    "message": str(e), "retryable": False}

        if action == "add" and effective_index is None:
            effective_index = target.getCount()

        try:
            target_count = target.getCount()
            if action == "add":
                other_count = (table.getColumns().getCount()
                               if axis == "rows"
                               else table.getRows().getCount())
                new_target_count = target_count + count
                cells_after = (new_target_count * other_count)
                if cells_after > MAX_TABLE_CELLS:
                    return _invalid(
                        "adding this structure would exceed %d table cells."
                        % MAX_TABLE_CELLS)
        except Exception as e:
            return _uno_failed("reading table dimensions", e)
        if action == "delete" and count > target_count - effective_index:
            return _invalid(
                "count exceeds the remaining %s at_index."
                % ("rows" if axis == "rows" else "columns"))

        try:
            if action == "add":
                target.insertByIndex(effective_index, count)
            else:
                target.removeByIndex(effective_index, count)
        except Exception as e:
            return _uno_failed("changing table %s" % axis, e)

        return {
            "status": "ok",
            "table_name": table_name,
            "action": action,
            "axis": axis,
            "count": count,
            "at_index": effective_index,
            "effective_index": effective_index,
            "total": target.getCount(),
        }


# ------------------------------------------------------------------
# WriteTableRow (batch write)
# ------------------------------------------------------------------

class WriteTableRow(ToolBase):
    """Write a full row of values to a Writer table."""

    name = "table_write_row"
    aliases = ["write_table_row"]
    intent = "edit"
    description = (
        "Write a full row of values to a Writer table in one call. "
        "More efficient than calling table_write_cell for each cell."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name.",
            },
            "row": {
                "type": "integer",
                "description": "0-based row index.",
            },
            "values": {
                "type": "array",
                "items": {"type": "string"},
                "description": "Values for each column (left to right).",
            },
        },
        "required": ["table_name", "row", "values"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        row_idx = kwargs.get("row", 0)
        values = kwargs.get("values", [])

        try:
            row_idx = strict_int(row_idx, "row", 0)
        except ValueError as e:
            return _invalid(str(e))
        if isinstance(values, (str, bytes)) or not isinstance(values, (list, tuple)):
            return _invalid("values must be a list of cell values.")
        try:
            parsed_values = [
                _parse_cell_value(value, "values entry") for value in values
            ]
        except ValueError as e:
            return _invalid(str(e))

        doc = ctx.doc
        tables_sup = doc.getTextTables()
        if not tables_sup.hasByName(table_name):
            return {"status": "error", "message": "Table '%s' not found." % table_name}

        table = tables_sup.getByName(table_name)
        rows = table_rows(table)
        if not 0 <= row_idx < len(rows):
            return {"status": "error", "code": "invalid_params",
                    "message": "Row %d out of range (0..%d)."
                    % (row_idx, len(rows) - 1), "retryable": False}
        cells = rows[row_idx]

        written = 0
        for name, (value_kind, parsed_value) in zip(cells, parsed_values):
            cell_obj = table.getCellByName(name)
            if value_kind == "text":
                cell_obj.setString(parsed_value)
            else:
                cell_obj.setValue(parsed_value)
            written += 1

        result = {
            "status": "ok",
            "table_name": table_name,
            "row": row_idx,
            "cells_written": written,
        }
        if len(values) > len(cells):
            result["warning"] = (
                "Row %d has %d cell(s); %d value(s) were not written."
                % (row_idx, len(cells), len(values) - len(cells)))
        return result


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

_CELL_ROW = re.compile(r"^[A-Za-z]+(\d+)")

# Vertical alignment of table cells: readable name -> VertOrientation suffix
# and the numeric fallback used when UNO constants are unavailable.
VERTICAL_ALIGN = {"top": "TOP", "center": "CENTER", "bottom": "BOTTOM"}
VERTICAL_FALLBACK = {"top": 1, "center": 2, "bottom": 3}


def vertical_orient(name, factory=None):
    """Return the UNO VertOrientation for a readable alignment name.

    ``factory`` is injectable so this can be tested without a running
    LibreOffice. Constants come from UNO (as in numbering_position.py); the
    documented numbers are only a fallback.
    """
    suffix = VERTICAL_ALIGN.get(name)
    if suffix is None:
        raise ValueError("vertical must be one of %s."
                         % ", ".join(VERTICAL_ALIGN))
    if factory is None:
        try:
            import uno
            factory = uno.getConstantByName
        except ImportError:
            return VERTICAL_FALLBACK[name]
    try:
        return factory("com.sun.star.text.VertOrientation." + suffix)
    except Exception:
        return VERTICAL_FALLBACK[name]


POSITION_FOR_AXIS = {
    "rows": ("above", "below"),
    "columns": ("before", "after"),
}


def structure_index(table, axis, at_index=None, cell=None, position=None):
    """Resolve the index targeted by at_index/cell and position.

    Without position this keeps the old meaning of at_index. Cell names are
    resolved from the real cell enumeration (group_cell_names), so merged
    and split cells do not shift the target (GitHub #45).
    """
    if at_index is not None and cell is not None:
        raise ValueError("at_index and cell cannot be combined.")
    if position is not None:
        allowed = POSITION_FOR_AXIS.get(axis, ())
        if position not in allowed:
            raise ValueError(
                "position '%s' is not valid for %s; use %s."
                % (position, axis, " or ".join(allowed)))
        if at_index is None and cell is None:
            raise ValueError("position requires at_index or cell.")

    index = at_index
    if cell is not None:
        if not isinstance(cell, str) or not cell.strip():
            raise ValueError("cell must be a cell name like 'B2'.")
        wanted = cell.strip().casefold()
        found = None
        for row_index, row in enumerate(group_cell_names(table.getCellNames())):
            actual = next((n for n in row if n.casefold() == wanted), None)
            if actual is None:
                continue
            found = row_index if axis == "rows" else row.index(actual)
            break
        if found is None:
            raise ValueError("Cell '%s' not found in the table." % cell)
        index = found

    if position in ("below", "after"):
        index += 1
    return index


def group_cell_names(names):
    """Cell names grouped by row, in table order.

    A Writer table is not always a grid: a merged cell leaves its row with
    fewer cells, and getColumns() then counts too few columns for the rest
    of the table (GitHub #45). The cell names are the truth. A cell that
    was split carries a dotted name ("B2.1.1"); it stays in the row of the
    cell it was split from.
    """
    rows = {}
    for name in names:
        m = _CELL_ROW.match(name)
        if m:
            rows.setdefault(int(m.group(1)), []).append(name)
    return [rows[r] for r in sorted(rows)]


def table_rows(table):
    return group_cell_names(table.getCellNames())


def _irregular(rows):
    return len({len(r) for r in rows}) > 1


def _parse_color(color_str):
    """Parse a colour name or #RRGGBB to an integer, or raise ValueError.

    An unknown colour used to return None and table_set silently
    skipped it while reporting ok; a mistyped colour must be an error.
    """
    if not isinstance(color_str, str) or not color_str.strip():
        raise ValueError("bg_color must be a colour name or #RRGGBB.")
    text = color_str.strip().lower()
    names = {
        "red": 0xFF0000, "green": 0x00FF00, "blue": 0x0000FF,
        "yellow": 0xFFFF00, "white": 0xFFFFFF, "black": 0x000000,
        "orange": 0xFF8C00, "gray": 0x808080,
    }
    if text in names:
        return names[text]
    if re.fullmatch(r"#[0-9a-f]{6}", text):
        return int(text[1:], 16)
    raise ValueError(
        "bg_color %r is not a known colour name or #RRGGBB." % color_str)


def _parse_cell_value(value, label):
    """Preserve numeric-string cells while rejecting coercions and bad values."""
    if value is None or isinstance(value, bool):
        raise ValueError("%s must be a string or finite number." % label)
    if not isinstance(value, (str, int, float)):
        raise ValueError("%s must be a string or finite number." % label)
    try:
        numeric = float(value)
    except (ValueError, TypeError, OverflowError):
        if isinstance(value, str):
            return "text", value
        raise ValueError("%s must be a finite number." % label)
    if not math.isfinite(numeric):
        raise ValueError("%s must be a finite number." % label)
    return "number", numeric


def _invalid(message):
    return {"status": "error", "code": "invalid_params",
            "message": message, "retryable": False}


def _uno_failed(message, exc):
    return {"status": "error", "code": "execution_error",
            "message": "%s: %s" % (message, exc), "retryable": False}
