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

_SIDES = {
    "top": ("TopLine", "IsTopLineValid", "TopBorder2"),
    "bottom": ("BottomLine", "IsBottomLineValid", "BottomBorder2"),
    "left": ("LeftLine", "IsLeftLineValid", "LeftBorder2"),
    "right": ("RightLine", "IsRightLineValid", "RightBorder2"),
    "horizontal": ("HorizontalLine", "IsHorizontalLineValid",
                   "HorizontalBorder2"),
    "vertical": ("VerticalLine", "IsVerticalLineValid", "VerticalBorder2"),
}

_PADDING = {
    "top": "TopBorderDistance",
    "bottom": "BottomBorderDistance",
    "left": "LeftBorderDistance",
    "right": "RightBorderDistance",
}


def mm_to_hmm(value):
    return int(round(float(value) * 100))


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
    for side, (_, _, prop) in _SIDES.items():
        if side not in ("top", "bottom", "left", "right"):
            continue
        try:
            line = cell.getPropertyValue(prop)
            state["border"][side] = {
                "color": getattr(line, "Color", None),
                "width_mm": getattr(line, "LineWidth", 0) / 100.0,
                "line_style": getattr(line, "LineStyle", None),
            }
        except Exception:
            state["border"][side] = None
    for side, prop in _PADDING.items():
        try:
            state["padding"][side] = cell.getPropertyValue(prop) / 100.0
        except Exception:
            state["padding"][side] = None
    return state


class TableBorder(ToolBase):
    name = "table_border"
    aliases = ["table_borders"]
    description = (
        "Set borders and cell padding on a Writer table. action 'apply' sets "
        "the selected sides (top, bottom, left, right, horizontal, vertical) "
        "with width_mm, color and line_style; padding_mm sets all four cell "
        "sides, or use the padding object for per-side values. action 'get' "
        "reads the first cell's current border and padding."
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
                    "first_cell": _read_cell(cell)}

        sides = kwargs.get("sides") or list(_SIDES)
        try:
            line = build_line(kwargs.get("width_mm", 0.5),
                              _parse_color(kwargs.get("color", "#000000")),
                              kwargs.get("line_style", "solid"),
                              _uno_factory())
            border = build_border(sides, line, _uno_factory())
            paddings = padding_values(kwargs.get("padding_mm"),
                                      kwargs.get("padding"))
        except ValueError as e:
            return {"status": "error", "message": str(e), "retryable": False}

        applied_table = False
        try:
            table.setPropertyValue("TableBorder2", border)
            applied_table = True
        except Exception:
            for cell in _cells(table):
                info = cell.getPropertySetInfo()
                for side in sides:
                    prop = _SIDES[side][2]
                    if info.hasPropertyByName(prop):
                        cell.setPropertyValue(prop, line)

        count = 0
        for cell in _cells(table):
            for prop, value in paddings.items():
                cell.setPropertyValue(prop, value)
            count += 1

        return {"status": "ok", "table_name": table_name,
                "action": "apply", "sides": sides,
                "applied_table_border": applied_table, "cells": count,
                "padding_mm": {prop: value / 100.0
                               for prop, value in paddings.items()}}
