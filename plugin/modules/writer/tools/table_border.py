# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

import math

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.tools.tables import _parse_color

_LINE_STYLES = {
    "none": 0x7FFF,
    "solid": 0,
    "dotted": 1,
    "dashed": 2,
    "double": 3,
    "fine_dashed": 14,
    "dash_dot": 16,
    "dash_dot_dot": 17,
}

# (TableBorder2 line field, validity flag, cell property candidates).
# Writer cells expose BorderLine properties (TopBorder, ...), not
# TableBorder2's BorderLine2 properties; keep both for reading.
_SIDES = {
    "top": ("TopLine", "IsTopLineValid", ("TopBorder2", "TopBorder")),
    "bottom": ("BottomLine", "IsBottomLineValid",
               ("BottomBorder2", "BottomBorder")),
    "left": ("LeftLine", "IsLeftLineValid", ("LeftBorder2", "LeftBorder")),
    "right": ("RightLine", "IsRightLineValid",
              ("RightBorder2", "RightBorder")),
    "horizontal": ("HorizontalLine", "IsHorizontalLineValid",
                   ("HorizontalBorder2", "HorizontalBorder")),
    "vertical": ("VerticalLine", "IsVerticalLineValid",
                 ("VerticalBorder2", "VerticalBorder")),
}
_REVERSE_LINE_STYLES = {value: key for key, value in _LINE_STYLES.items()}

_PADDING = {
    "top": "TopBorderDistance",
    "bottom": "BottomBorderDistance",
    "left": "LeftBorderDistance",
    "right": "RightBorderDistance",
}

# Only the four outer sides have per-cell BorderLine properties; inner lines
# live on the table-level TableBorder2 and cannot be read from a cell.
_CELL_SIDES = ("top", "bottom", "left", "right")


def mm_to_hmm(value):
    """Convert millimetres to UNO's 1/100 mm unit for widths and padding."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("lengths in mm must be numbers.")
    value = float(value)
    if not math.isfinite(value):
        raise ValueError("lengths in mm must be finite.")
    if value < 0:
        raise ValueError("lengths in mm cannot be negative.")
    return int(round(value * 100))


def border_color(value):
    color = _parse_color(value)
    if color is None:
        raise ValueError(
            "color must be '#RRGGBB' or a known colour name.")
    return color


def parse_line_style(name):
    if name not in _LINE_STYLES:
        raise ValueError("line_style must be one of %s."
                         % ", ".join(_LINE_STYLES))
    return _LINE_STYLES[name]


def build_line(width_mm, color, line_style, factory):
    line = factory("com.sun.star.table.BorderLine2")
    line.LineStyle = parse_line_style(line_style)
    if line.LineStyle == _LINE_STYLES["none"]:
        line.Color = 0
        line.InnerLineWidth = 0
        line.OuterLineWidth = 0
        line.LineDistance = 0
        line.LineWidth = 0
        return line
    width = mm_to_hmm(width_mm)
    line.Color = color if color is not None else 0
    line.InnerLineWidth = 0
    line.OuterLineWidth = width
    line.LineDistance = 0
    line.LineWidth = width
    return line


def build_legacy_line(width_mm, color, factory):
    """Cell-level BorderLine (no LineStyle/LineWidth fields)."""
    line = factory("com.sun.star.table.BorderLine")
    line.Color = color or 0
    width = mm_to_hmm(width_mm)
    line.InnerLineWidth = 0
    line.OuterLineWidth = width
    line.LineDistance = 0
    return line


def _line_info(line):
    if line is None:
        return None
    width = getattr(line, "LineWidth", 0) or 0
    if not width:
        width = (getattr(line, "OuterLineWidth", 0) or 0) + (
            getattr(line, "InnerLineWidth", 0) or 0)
    style = getattr(line, "LineStyle", None)
    if style is None:
        style = "none" if width <= 0 else "solid"
    else:
        try:
            style = _REVERSE_LINE_STYLES.get(int(style), str(style))
        except (TypeError, ValueError):
            pass
    return {
        "color": getattr(line, "Color", None),
        "width_mm": round(width / 100.0, 1),
        "line_style": style,
    }


def build_border(sides, line, factory):
    struct = factory("com.sun.star.table.TableBorder2")
    for side in sides:
        if side not in _SIDES:
            raise ValueError("side must be one of %s." % ", ".join(_SIDES))
        name, flag, _ = _SIDES[side]
        setattr(struct, name, line)
        setattr(struct, flag, True)
    return struct


def padding_values(padding_mm, padding):
    if padding is not None and not isinstance(padding, dict):
        raise ValueError("padding must be an object.")
    if padding is not None:
        unknown = sorted(set(padding) - set(_PADDING))
        if unknown:
            raise ValueError("padding has unknown field(s): %s. Allowed: %s."
                             % (", ".join(unknown),
                                ", ".join(_PADDING)))
    values = {}
    for side, prop in _PADDING.items():
        value = None
        if padding and side in padding:
            value = padding[side]
        elif padding_mm is not None:
            value = padding_mm
        if value is not None:
            if isinstance(value, bool):
                raise ValueError("%s padding must be a number." % side)
            values[prop] = mm_to_hmm(value)
    return values


def _uno_factory():
    import uno
    return uno.createUnoStruct


def _cells(table):
    for name in table.getCellNames():
        yield table.getCellByName(name)


def _read_cell(cell):
    state = {"border": {}, "padding": {}}
    info = cell.getPropertySetInfo()
    for side in _CELL_SIDES:
        props = _SIDES[side][2]
        state["border"][side] = None
        for prop in props:
            if not info.hasPropertyByName(prop):
                continue
            try:
                state["border"][side] = _line_info(
                    cell.getPropertyValue(prop))
                break
            except Exception:
                continue
    for side, prop in _PADDING.items():
        try:
            state["padding"][side] = round(
                cell.getPropertyValue(prop) / 100.0, 1)
        except Exception:
            state["padding"][side] = None
    return state


def _read_table_border(table):
    """Read the table-level TableBorder2 (the source of truth for apply)."""
    result = {}
    try:
        info = table.getPropertySetInfo()
        if not info.hasPropertyByName("TableBorder2"):
            return result
        border = table.getPropertyValue("TableBorder2")
        for side, (name, flag, _) in _SIDES.items():
            if getattr(border, flag, False):
                result[side] = _line_info(getattr(border, name, None))
    except Exception:
        pass
    return result


class TableBorder(ToolBase):
    name = "table_border"
    aliases = ["table_borders"]
    description = (
        "Set borders and cell padding on a Writer table. action 'apply' sets "
        "the selected sides (top, bottom, left, right, horizontal, vertical) "
        "with width_mm, color and line_style; padding_mm sets all four cell "
        "sides, or use the padding object for per-side values. Border arguments "
        "(sides, width_mm, color, line_style) are optional: padding alone "
        "leaves the border untouched. action 'get' reads the first cell's "
        "current border and padding."
    )
    parameters = {
        "type": "object",
        "properties": {
            "table_name": {"type": "string",
                           "description": "The table name from table_list."},
            "action": {"type": "string", "enum": ["apply", "get"],
                       "description": "Operation (default: apply)."},
            "sides": {
                "type": "array",
                "items": {"type": "string", "enum": list(_SIDES)},
                "description": "Border sides to set (default: all six).",
            },
            "width_mm": {"type": "number",
                         "description": "Border line width in mm."},
            "color": {"type": "string",
                      "description": "Border colour, e.g. '#000000'."},
            "line_style": {
                "type": "string",
                "enum": list(_LINE_STYLES),
                "description": "Border line style (default: solid).",
            },
            "padding_mm": {"type": "number",
                           "description": "Cell padding on all sides, in mm."},
            "padding": {
                "type": "object",
                "description": "Per-side cell padding in mm.",
                "properties": {
                    "top": {"type": "number"},
                    "bottom": {"type": "number"},
                    "left": {"type": "number"},
                    "right": {"type": "number"},
                },
            },
        },
        "required": ["table_name"],
    }
    doc_types = ["writer"]
    is_mutation = None

    def detects_mutation(self, **kwargs):
        return kwargs.get("action", "apply") != "get"

    def execute(self, ctx, **kwargs):
        table_name = kwargs.get("table_name", "")
        tables = ctx.doc.getTextTables()
        if not tables.hasByName(table_name):
            return {"status": "error", "code": "table_not_found",
                    "message": "Table '%s' not found." % table_name,
                    "available": list(tables.getElementNames()),
                    "retryable": False}
        table = tables.getByName(table_name)
        action = kwargs.get("action", "apply")

        if action == "get":
            cell = next(_cells(table), None)
            if cell is None:
                return {"status": "error",
                        "message": "Table '%s' has no cells." % table_name}
            return {"status": "ok", "table_name": table_name,
                    "first_cell": _read_cell(cell),
                    "table_border": _read_table_border(table)}

        apply_border = any(key in kwargs for key in
                           ("sides", "width_mm", "color", "line_style"))
        raw_sides = kwargs.get("sides", [])
        if "sides" in kwargs:
            if isinstance(raw_sides, (str, bytes)) or not isinstance(
                    raw_sides, (list, tuple)):
                return {"status": "error",
                        "message": "sides must be a list of side names.",
                        "retryable": False}
            sides = list(raw_sides)
        else:
            sides = list(_SIDES)
        line = border = None
        try:
            paddings = padding_values(kwargs.get("padding_mm"),
                                      kwargs.get("padding"))
            if apply_border:
                # Resolve the defaults once: the legacy fallback below needs
                # the same width and colour for a different UNO struct.
                width_mm = kwargs.get("width_mm", 0.5)
                color = border_color(kwargs.get("color", "#000000"))
                line = build_line(width_mm, color,
                                  kwargs.get("line_style", "solid"),
                                  _uno_factory())
                border = build_border(sides, line, _uno_factory())
        except ValueError as e:
            return {"status": "error", "message": str(e), "retryable": False}

        applied_table = False
        if apply_border:
            try:
                table.setPropertyValue("TableBorder2", border)
                applied_table = True
            except Exception:
                # Cell properties take BorderLine (no LineStyle/LineWidth),
                # not the BorderLine2 used for the table-level border.
                legacy = build_legacy_line(width_mm, color, _uno_factory())
                for cell in _cells(table):
                    info = cell.getPropertySetInfo()
                    for side in sides:
                        for prop in _SIDES[side][2]:
                            if not info.hasPropertyByName(prop):
                                continue
                            value = line if prop.endswith("2") else legacy
                            cell.setPropertyValue(prop, value)
                            break

        count = 0
        for cell in _cells(table):
            for prop, value in paddings.items():
                cell.setPropertyValue(prop, value)
            count += 1

        return {"status": "ok", "table_name": table_name,
                "action": "apply",
                "sides": sides if apply_border else [],
                "applied_table_border": applied_table, "cells": count,
                "padding_mm": {prop: round(value / 100.0, 1)
                               for prop, value in paddings.items()}}
