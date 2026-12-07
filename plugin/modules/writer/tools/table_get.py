# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Read the shape and layout of a Writer table.

table_set writes these properties; this tool reads them back so an agent can
inspect a table without guessing from cell contents. Borders and padding stay
in table_border(action='get') — this tool does not merge the two.
"""

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.tools.tables import (
    _irregular, read_table_data, table_rows, VERTICAL_ALIGN,
    VERTICAL_FALLBACK)

_HORIZONTAL = {
    "none": "NONE", "right": "RIGHT", "center": "CENTER",
    "left": "LEFT", "full": "FULL",
}
_HORIZONTAL_FALLBACK = {
    0: "none", 1: "right", 2: "center", 3: "left", 4: "full",
}
_VERTICAL_FALLBACK = {value: name for name, value in VERTICAL_FALLBACK.items()}


def orientation_maps(factory=None):
    """Return {family: {UNO number: readable name}} for Hori/VertOrientation.

    UNO constants win over the documented numbers, which are only a fallback
    when uno is unavailable. ``factory`` is injectable for tests.
    """
    maps = {
        "HoriOrientation": dict(_HORIZONTAL_FALLBACK),
        "VertOrientation": dict(_VERTICAL_FALLBACK),
    }
    if factory is None:
        try:
            import uno
            factory = uno.getConstantByName
        except ImportError:
            factory = None
    if factory is None:
        return maps
    for family, names in (("HoriOrientation", _HORIZONTAL),
                          ("VertOrientation", VERTICAL_ALIGN)):
        for name, suffix in names.items():
            try:
                value = int(factory(
                    "com.sun.star.text.%s.%s" % (family, suffix)))
            except Exception:
                continue
            maps[family][value] = name
    return maps


def readable_orientation(value, family, maps):
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return maps.get(family, {}).get(number)


def hex_color(value):
    if value is None:
        return None
    try:
        return "#%06X" % (int(value) & 0xFFFFFF)
    except (TypeError, ValueError):
        return None


def _get(obj, prop, default=None):
    try:
        info = obj.getPropertySetInfo()
        if info is not None and hasattr(info, "hasPropertyByName") \
                and not info.hasPropertyByName(prop):
            return default
        value = obj.getPropertyValue(prop)
        return default if value is None else value
    except Exception:
        return default


class TableGet(ToolBase):
    name = "table_get"
    doc_types = ["writer"]
    is_mutation = False
    description = (
        "Read a Writer table's shape and layout: row/column counts, cell "
        "names for irregular tables, width_mm, horizontal alignment, repeat "
        "header, background colour and per-cell vertical alignment. "
        "include_content=true adds the cell strings as a 2D array (data). "
        "include_cells=true adds the vertical alignment of each cell. "
        "Borders and padding are read separately by table_border(action='get')."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {
                "type": "string",
                "description": "The table name from table_list.",
            },
            "include_content": {
                "type": "boolean",
                "description": (
                    "Include cell strings as a 2D array in 'data' "
                    "(default: false). For merged/split cells the rows are "
                    "not rectangular — see cell_names."
                ),
            },
            "include_cells": {
                "type": "boolean",
                "description": (
                    "Include a per-cell vertical alignment list "
                    "(default: false)."
                ),
            },
        },
        "required": ["table_name"],
    }

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        tables = ctx.doc.getTextTables()
        if not tables.hasByName(table_name):
            return {"status": "error", "code": "table_not_found",
                    "message": "Table '%s' not found." % table_name,
                    "available": list(tables.getElementNames()),
                    "retryable": False}
        table = tables.getByName(table_name)
        rows = table_rows(table)
        maps = orientation_maps()

        # UNO Width is in 1/100 mm (table_set writes int(width_mm * 100)).
        layout = {
            "width_mm": round(_get(table, "Width", 0) / 100.0, 2),
            "alignment": readable_orientation(
                _get(table, "HoriOrient"), "HoriOrientation", maps),
            "repeat_header": bool(_get(table, "RepeatHeadline", False)),
            "header_rows": int(_get(table, "HeaderRowCount", 0)),
            "bg_color": (None if _get(table, "BackTransparent", True)
                         else hex_color(_get(table, "BackColor"))),
        }

        cells = []
        for cell_name in table.getCellNames():
            cell = table.getCellByName(cell_name)
            cells.append({
                "cell": cell_name,
                "vertical": readable_orientation(
                    _get(cell, "VertOrient"), "VertOrientation", maps),
            })
        states = {entry["vertical"] for entry in cells if entry["vertical"]}
        if len(states) == 1:
            state = next(iter(states))
        elif states:
            state = "mixed"
        else:
            state = None

        result = {
            "status": "ok", "table_name": table_name,
            "rows": len(rows),
            "cols": max((len(row) for row in rows), default=0),
            "layout": layout,
            "vertical": state,
            "vertical_cells": len(cells),
        }
        if _irregular(rows):
            result["irregular"] = True
            result["cell_names"] = rows
            if kwargs.get("include_content"):
                result["note"] = (
                    "Rows have different numbers of cells (merged or split "
                    "cells), so data is not a rectangular grid. cell_names "
                    "gives each cell's name, for table_write_cell.")
        if kwargs.get("include_content"):
            result["data"] = read_table_data(table, rows)
        if kwargs.get("include_cells"):
            result["cells"] = cells
        return result
