# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import (
    TARGET_PARAMETERS as _TARGET_PARAMETERS,
    get_paragraph, hmm_to_mm, is_paragraph, mm_to_hmm, target_indices)


ALIGNMENTS = {
    "left": "LEFT", "center": "CENTER", "right": "RIGHT",
    "decimal": "DECIMAL",
}
ALIGNMENT_BY_ORDINAL = {0: "left", 1: "center", 2: "right", 3: "decimal"}
DEFAULT_FILL_CHAR = " "
DEFAULT_DECIMAL_CHAR = "."

# One paragraph per call: paragraph_indices is deliberately not advertised.
TARGET_PARAMETERS = {
    name: _TARGET_PARAMETERS[name] for name in ("locator", "paragraph_index")
}


TAB_STOPS_TYPE = "[]com.sun.star.style.TabStop"


def _uno_factory():
    import uno
    return uno.createUnoStruct


def _uno_any():
    import uno
    return uno.Any


def wrap_tab_stops(stops, any_factory=None):
    """ParaTabStops needs an explicit Any: a plain tuple is rejected by UNO."""
    if any_factory is None:
        any_factory = _uno_any()
    return any_factory(TAB_STOPS_TYPE, tuple(stops))


def char_value(value):
    """UNO char properties read back as Char structs, not Python strings."""
    return getattr(value, "value", value)


def _tab_align(name, enum_factory=None):
    if enum_factory is None:
        import uno
        enum_factory = uno.Enum
    return enum_factory("com.sun.star.style.TabAlign", ALIGNMENTS[name])


def build_tab_stop(tab, factory=None, enum_factory=None):
    if not isinstance(tab, dict):
        raise ValueError("each tab must be an object.")
    position = tab.get("position_mm")
    if position is None or isinstance(position, bool):
        raise ValueError("position_mm is required and must be a number.")
    position = float(position)
    if position < 0:
        raise ValueError("position_mm cannot be negative.")
    align = tab.get("align", "left")
    if align not in ALIGNMENTS:
        raise ValueError("align must be one of %s." % ", ".join(ALIGNMENTS))
    for field, default in (("fill_char", DEFAULT_FILL_CHAR),
                           ("decimal_char", DEFAULT_DECIMAL_CHAR)):
        value = tab.get(field, default)
        if not isinstance(value, str) or len(value) != 1:
            raise ValueError("%s must be exactly one character." % field)
    struct = (factory or _uno_factory())("com.sun.star.style.TabStop")
    struct.Position = mm_to_hmm(position)
    struct.Alignment = _tab_align(align, enum_factory)
    struct.FillChar = tab.get("fill_char", DEFAULT_FILL_CHAR)
    struct.DecimalChar = tab.get("decimal_char", DEFAULT_DECIMAL_CHAR)
    return struct


def sorted_stops(stops):
    return sorted(stops, key=lambda stop: stop.Position)


def build_tab_stops(tabs, factory=None, enum_factory=None, allow_empty=False):
    if not isinstance(tabs, (list, tuple)):
        raise ValueError("tabs must be an array.")
    if not tabs:
        if allow_empty:
            return []
        raise ValueError("tabs must not be empty for add.")
    return sorted_stops([
        build_tab_stop(tab, factory, enum_factory) for tab in tabs])


def alignment_name(value):
    name = getattr(value, "value", value)
    if isinstance(name, int):
        return ALIGNMENT_BY_ORDINAL.get(name, str(name))
    if isinstance(name, str):
        return name.lower()
    return str(name)


def read_tab_stops(paragraph):
    stops = paragraph.getPropertyValue("ParaTabStops") or ()
    return [{
        "position_mm": hmm_to_mm(getattr(stop, "Position", 0)),
        "align": alignment_name(getattr(stop, "Alignment", "LEFT")),
        "fill_char": char_value(getattr(stop, "FillChar", DEFAULT_FILL_CHAR)),
        "decimal_char": char_value(
            getattr(stop, "DecimalChar", DEFAULT_DECIMAL_CHAR)),
    } for stop in sorted_stops(stops)]


def tab_index(value, count):
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("index must be an integer (0-based tab stop index).")
    if value < 0 or value >= count:
        raise ValueError("index %d is out of range: %d tab stop(s)."
                         % (value, count))
    return value


class TextTabStops(ToolBase):
    name = "text_tab_stops"
    description = (
        "Set, add, remove or inspect Writer tab stops on one paragraph. "
        "Tab stops are the ruler positions where a Tab character stops; "
        "inserting the Tab character itself is done with the text tools. "
        "action 'set' replaces all stops (an empty tabs array clears them), "
        "'add' appends, 'remove' deletes the stop at 0-based index in the "
        "position-sorted list, 'get' only reads. Use paragraph_index or "
        "locator; one paragraph per call. Tabs are {position_mm, align "
        "(left|center|right|decimal), fill_char, decimal_char}."
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_PARAMETERS,
            "action": {
                "type": "string",
                "enum": ["set", "add", "remove", "get"],
                "description": "Operation (default: set).",
            },
            "tabs": {
                "type": "array",
                "description": "Tab stops in mm (set / add).",
                "items": {
                    "type": "object",
                    "properties": {
                        "position_mm": {"type": "number"},
                        "align": {
                            "type": "string",
                            "enum": list(ALIGNMENTS),
                        },
                        "fill_char": {"type": "string"},
                        "decimal_char": {"type": "string"},
                    },
                },
            },
            "index": {
                "type": "integer",
                "description": "0-based tab stop index for remove.",
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    is_mutation = None
    # Injectable for pure-Python tests; production uses the real UNO structs.
    factory = None
    enum_factory = None
    any_factory = None

    def detects_mutation(self, **kwargs):
        return kwargs.get("action", "set") != "get"

    def execute(self, ctx, **kwargs):
        action = kwargs.get("action", "set")
        if action not in ("set", "add", "remove", "get"):
            return {"status": "error", "retryable": False,
                    "message": "action must be set, add, remove or get."}
        if "paragraph_indices" in kwargs:
            return {"status": "error", "retryable": False,
                    "message": "text_tab_stops edits one paragraph per call; "
                               "use paragraph_index or locator."}
        try:
            indices = target_indices(kwargs, ctx)
        except (ValueError, TypeError) as e:
            return {"status": "error", "message": str(e), "retryable": False}
        if not indices:
            return {"status": "error",
                    "message": "Provide locator or paragraph_index."}
        index = indices[0]
        paragraph = get_paragraph(ctx, index)
        if paragraph is None:
            return {"status": "error",
                    "message": "Paragraph %d not found." % index}
        if not is_paragraph(paragraph):
            return {"status": "error", "retryable": False,
                    "message": "Locator points to a non-paragraph object at "
                               "index %d." % index}

        before = read_tab_stops(paragraph)
        current = paragraph.getPropertyValue("ParaTabStops") or ()
        try:
            if action == "set":
                stops = build_tab_stops(
                    kwargs.get("tabs"), factory=self.factory,
                    enum_factory=self.enum_factory, allow_empty=True)
            elif action == "add":
                stops = sorted_stops(list(current) + build_tab_stops(
                    kwargs.get("tabs"), factory=self.factory,
                    enum_factory=self.enum_factory))
            elif action == "remove":
                position = tab_index(kwargs.get("index"), len(current))
                stops = [stop for i, stop in enumerate(sorted_stops(current))
                         if i != position]
            else:
                stops = None
        except (ValueError, TypeError) as e:
            return {"status": "error", "message": str(e), "retryable": False}

        if action != "get":
            paragraph.setPropertyValue(
                "ParaTabStops",
                wrap_tab_stops(stops, any_factory=self.any_factory))
        return {"status": "ok", "action": action, "paragraph_index": index,
                "before": before,
                "after": read_tab_stops(paragraph) if action != "get"
                         else before,
                "count": len(before) if action == "get" else len(stops)}
