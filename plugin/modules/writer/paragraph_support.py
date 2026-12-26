# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

import logging
import math

log = logging.getLogger("nelson.writer")

NUMBERING_PROPS = (
    "NumberingStyleName", "NumberingLevel", "NumberingIsNumber",
    "ParaIsNumberingRestart", "NumberingStartValue",
)

INDENT_FIELDS = (
    ("before_text", "ParaLeftMargin"),
    ("after_text", "ParaRightMargin"),
    ("first_line", "ParaFirstLineIndent"),
    ("automatic", "ParaIsAutoFirstLineIndent"),
)

SPACING_FIELDS = (
    ("above", "ParaTopMargin"),
    ("below", "ParaBottomMargin"),
    ("same_style_no_space", "ParaContextMargin"),
)

PRESET_HEIGHTS = {"single": 100, "1.15": 115, "1.5": 150, "double": 200}
MODE_BY_NAME = {"proportional": 0, "at_least": 1, "leading": 2, "fixed": 3}
MODE_BY_VALUE = {0: "proportional", 1: "at_least", 2: "leading", 3: "fixed"}
# UNO stores a "proportional" line height as a percentage; these are the
# bounds Writer accepts for that percentage.
MIN_PROPORTIONAL_PERCENT = 6
MAX_PROPORTIONAL_PERCENT = 1000

TARGET_PARAMETERS = {
    "locator": {
        "type": "string",
        "description": (
            "Locator: 'paragraph:N', 'bookmark:_mcp_x', "
            "'heading_text:Title', etc."),
    },
    "paragraph_index": {
        "type": "integer",
        "description": "Target paragraph index (0-based).",
    },
    "paragraph_indices": {
        "type": "array",
        "items": {"type": "integer"},
        "description": "Target several paragraphs in one call (0-based).",
    },
}

# Only tools that opt in (currently text_paragraph) advertise these. Other
# target-accepting tools still work on body paragraphs only.
CELL_TARGET_PARAMETERS = {
    "table": {
        "type": "string",
        "description": (
            "Writer table name for a cell target, e.g. 'Table2'. "
            "Alias: table_name. Cannot be combined with paragraph indices."),
    },
    "table_name": {
        "type": "string",
        "description": "Alias of 'table'.",
    },
    "cell": {
        "type": "string",
        "description": "Cell reference in the table, e.g. 'A1' or 'B2'.",
    },
    "cell_paragraph": {
        "type": "integer",
        "description": (
            "Which paragraph inside the cell to target (0-based, default 0)."),
    },
}


def mm_to_hmm(value):
    return int(round(float(value) * 100))


# NumberingStartValue storage (probed live 24 Des 2026): 0..32767 are
# stored exactly, negatives collapse to the -1 "no restart" sentinel and
# values >= 32768 come back as 1 -- so the user-facing range is 0..32767.
NUMBERING_START_MAX = 32767


def strict_int(value, label, minimum=None, maximum=None):
    """An integer argument, or ValueError naming the field.

    bool is refused even though it subclasses int, and floats/strings
    are not coerced: the MCP schema already declares these fields
    integer, so a non-int here means the caller is not following it.
    """
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be an integer." % label)
    if minimum is not None and value < minimum:
        raise ValueError("%s must be >= %d." % (label, minimum))
    if maximum is not None and value > maximum:
        raise ValueError("%s must be <= %d." % (label, maximum))
    return value


def strict_bool(value, label):
    """A boolean argument, or ValueError naming the field."""
    if not isinstance(value, bool):
        raise ValueError("%s must be a boolean." % label)
    return value


def strict_mm(value, label):
    """A finite millimetre value as float, or ValueError naming the field."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number in mm." % label)
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("%s must be a finite number in mm." % label)
    return result


def hmm_to_mm(value):
    if value is None:
        return None
    return round(float(value) / 100.0, 2)


def target_indices(kwargs, ctx=None):
    indices = kwargs.get("paragraph_indices")
    if "paragraph_indices" in kwargs:
        if indices is None:
            raise ValueError("paragraph_indices must be a list of integers.")
        if isinstance(indices, (str, bytes)) or not isinstance(indices, (list, tuple)):
            raise ValueError("paragraph_indices must be a list of integers.")
        values = [strict_int(i, "paragraph_indices entry", 0) for i in indices]
        return values
    index = kwargs.get("paragraph_index")
    if kwargs.get("locator") is not None and ctx is not None:
        resolved = ctx.services.document.resolve_locator(
            ctx.doc, kwargs["locator"])
        index = resolved.get("para_index") if resolved else None
    if index is None:
        return None
    index = strict_int(index, "paragraph_index", 0)
    return [index]


def resolve_numbering_style(doc, style):
    families = doc.getStyleFamilies()
    if not families.hasByName("NumberingStyles"):
        return None
    styles = families.getByName("NumberingStyles")
    if styles.hasByName(style):
        return style
    lower = style.casefold()
    for name in styles.getElementNames():
        if name.casefold() == lower:
            return name
    return None


def available_numbering_styles(doc):
    families = doc.getStyleFamilies()
    if not families.hasByName("NumberingStyles"):
        return []
    return list(families.getByName("NumberingStyles").getElementNames())


def get_paragraph(ctx, index):
    target, _ = ctx.services.document.find_paragraph_element(ctx.doc, index)
    return target


def is_paragraph(element):
    """True for body paragraphs; tables and other objects have no ParaStyleName."""
    try:
        return element.getPropertySetInfo().hasPropertyByName("ParaStyleName")
    except Exception:
        return False


def parse_table_cell_locator(locator):
    """Parse 'table_cell:Table2.A2' into ('Table2', 'A2')."""
    if not isinstance(locator, str):
        raise ValueError("locator must be a string.")
    prefix, sep, value = locator.partition(":")
    if not sep or prefix.casefold() != "table_cell":
        raise ValueError("not a table_cell locator.")
    table, dot, cell = value.rpartition(".")
    if not dot or not table or not cell:
        raise ValueError(
            "table_cell locator must be 'table_cell:TABLE.CELL', e.g. "
            "'table_cell:Table2.A2'.")
    return table, cell


def resolve_cell_target(ctx, table_name, cell_name, cell_paragraph=0):
    """Resolve a table/cell/paragraph triple to a UNO paragraph.

    Returns a dict with the paragraph and the resolved names, so callers can
    report exactly what they edited (table and cell names are matched
    case-insensitively). Raises ValueError for every bad target before any
    edit.
    """
    try:
        tables = ctx.doc.getTextTables()
        table_names = list(tables.getElementNames())
    except Exception as e:
        raise ValueError("Document has no accessible tables: %s" % e)

    resolved_table = next(
        (n for n in table_names if n == table_name), None)
    if resolved_table is None:
        resolved_table = next(
            (n for n in table_names
             if n.casefold() == str(table_name).casefold()), None)
    if resolved_table is None:
        raise ValueError(
            "Table '%s' not found. Available tables: %s"
            % (table_name, ", ".join(table_names) or "(none)"))

    table = tables.getByName(resolved_table)
    try:
        cell_names = list(table.getCellNames())
    except Exception:
        cell_names = []
    resolved_cell = next((n for n in cell_names if n == cell_name), None)
    if resolved_cell is None:
        resolved_cell = next(
            (n for n in cell_names
             if n.casefold() == str(cell_name).casefold()), None)
    if resolved_cell is None:
        raise ValueError(
            "Cell '%s' not found in table '%s'. Available cells: %s"
            % (cell_name, resolved_table, ", ".join(cell_names) or "(none)"))

    cell = table.getCellByName(resolved_cell)
    if cell is None:
        raise ValueError("Cell '%s' could not be opened." % resolved_cell)
    try:
        enumeration = cell.createEnumeration()
        paragraphs = []
        while enumeration.hasMoreElements():
            element = enumeration.nextElement()
            if is_paragraph(element):
                paragraphs.append(element)
    except Exception as e:
        raise ValueError(
            "Cannot read paragraphs in cell '%s': %s" % (resolved_cell, e))

    index = strict_int(cell_paragraph, "cell_paragraph", 0)
    if index < 0 or index >= len(paragraphs):
        raise ValueError(
            "cell_paragraph %d is out of range: %d paragraph(s) in cell '%s'."
            % (index, len(paragraphs), resolved_cell))
    return {
        "paragraph": paragraphs[index],
        "table": resolved_table,
        "cell": resolved_cell,
        "cell_paragraph": index,
    }


def property_value(paragraph, name):
    try:
        return paragraph.getPropertyValue(name)
    except Exception:
        return None


def read_numbering(paragraph):
    state = {}
    for prop in NUMBERING_PROPS:
        state[prop] = property_value(paragraph, prop)
    return state


def describe_line_spacing(value):
    result = {"mode": None, "value": None}
    if value is None:
        return result
    mode = getattr(value, "Mode", None)
    height = getattr(value, "Height", None)
    if mode == 0:
        preset = next(
            (name for name, h in PRESET_HEIGHTS.items() if h == height), None)
        if preset:
            return {"mode": preset, "value": None}
        return {"mode": "proportional", "value": height}
    result["mode"] = MODE_BY_VALUE.get(mode, "unknown")
    if mode in (1, 2, 3):
        result["value"] = hmm_to_mm(height)
    return result


def _read_field(raw, name, flag_name):
    """Convert a raw UNO property to its public value.

    Flag fields become bools, missing values stay None, and the rest are
    hundredths of a millimetre from UNO and are converted to mm.
    """
    if name == flag_name:
        return bool(raw) if raw is not None else None
    return None if raw is None else hmm_to_mm(raw)


def read_paragraph(paragraph):
    state = {"indent": {}, "spacing": {}, "line_spacing": {}}
    for name, prop in INDENT_FIELDS:
        state["indent"][name] = _read_field(
            property_value(paragraph, prop), name, "automatic")
    for name, prop in SPACING_FIELDS:
        state["spacing"][name] = _read_field(
            property_value(paragraph, prop), name, "same_style_no_space")
    state["line_spacing"].update(describe_line_spacing(
        property_value(paragraph, "ParaLineSpacing")))
    state["line_spacing"]["activate_page"] = property_value(
        paragraph, "ParaRegisterModeActive")
    return state


def length_fields(group, fields):
    changes = []
    for name, prop in fields:
        if name not in group:
            continue
        value = strict_mm(group[name], name)
        if name != "first_line" and value < 0:
            raise ValueError("%s cannot be negative." % name)
        changes.append((prop, mm_to_hmm(value)))
    return changes


def flag_fields(group, fields):
    changes = []
    for name, prop in fields:
        if name in group:
            if not isinstance(group[name], bool):
                raise ValueError("%s must be a boolean." % name)
            changes.append((prop, group[name]))
    return changes


def line_spacing_change(paragraph, group, struct_factory=None):
    current = describe_line_spacing(
        property_value(paragraph, "ParaLineSpacing"))
    mode = group.get("mode", current["mode"] or "single")
    if mode not in PRESET_HEIGHTS and mode not in MODE_BY_NAME:
        raise ValueError(
            "line_spacing.mode must be one of %s."
            % ", ".join(list(PRESET_HEIGHTS) + list(MODE_BY_NAME)))
    value = group.get("value")
    if "mode" in group and mode in PRESET_HEIGHTS:
        if "value" in group:
            raise ValueError(
                "value is not used with preset line spacing mode '%s'."
                % mode)
        height = PRESET_HEIGHTS[mode]
    else:
        # Without an explicit mode, a value-only update keeps the old
        # behaviour of overriding the current height.
        if value is not None:
            value = strict_mm(value, "line spacing value")
        if mode in PRESET_HEIGHTS and "value" not in group:
            height = PRESET_HEIGHTS[mode]
        elif mode == "proportional":
            if value is None:
                raise ValueError(
                    "proportional line spacing needs value in percent.")
            height = int(round(value))
            if (height < MIN_PROPORTIONAL_PERCENT
                    or height > MAX_PROPORTIONAL_PERCENT):
                raise ValueError(
                    "proportional value must be between %d and %d."
                    % (MIN_PROPORTIONAL_PERCENT, MAX_PROPORTIONAL_PERCENT))
        else:
            if value is None:
                raise ValueError("%s line spacing needs value in mm." % mode)
            if value < 0:
                raise ValueError("line spacing value cannot be negative.")
            height = mm_to_hmm(value)
    if struct_factory is None:
        import uno
        struct_factory = lambda: uno.createUnoStruct(
            "com.sun.star.style.LineSpacing")
    struct = struct_factory()
    struct.Mode = MODE_BY_NAME.get(mode, 0)
    struct.Height = height
    return struct
