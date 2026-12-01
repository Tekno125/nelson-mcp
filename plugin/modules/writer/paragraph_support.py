# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

import logging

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


def mm_to_hmm(value):
    return int(round(float(value) * 100))


def hmm_to_mm(value):
    if value is None:
        return None
    return round(float(value) / 100.0, 2)


def target_indices(kwargs, ctx=None):
    indices = kwargs.get("paragraph_indices")
    if indices:
        values = [int(i) for i in indices]
        if any(i < 0 for i in values):
            raise ValueError("paragraph indices cannot be negative.")
        return values
    index = kwargs.get("paragraph_index")
    if index is None and kwargs.get("locator") and ctx is not None:
        resolved = ctx.services.document.resolve_locator(
            ctx.doc, kwargs["locator"])
        index = resolved.get("para_index") if resolved else None
    if index is None:
        return None
    index = int(index)
    if index < 0:
        raise ValueError("paragraph_index cannot be negative.")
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


def read_paragraph(paragraph):
    state = {"indent": {}, "spacing": {}, "line_spacing": {}}
    for name, prop in INDENT_FIELDS:
        raw = property_value(paragraph, prop)
        state["indent"][name] = (
            bool(raw) if name == "automatic" and raw is not None
            else None if raw is None else hmm_to_mm(raw))
    for name, prop in SPACING_FIELDS:
        raw = property_value(paragraph, prop)
        state["spacing"][name] = (
            bool(raw) if name == "same_style_no_space" and raw is not None
            else None if raw is None else hmm_to_mm(raw))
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
        value = group[name]
        if value is None or isinstance(value, bool):
            raise ValueError("%s must be a number in mm." % name)
        value = float(value)
        if name != "first_line" and value < 0:
            raise ValueError("%s cannot be negative." % name)
        changes.append((prop, mm_to_hmm(value)))
    return changes


def flag_fields(group, fields):
    changes = []
    for name, prop in fields:
        if name in group:
            changes.append((prop, bool(group[name])))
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
        if (isinstance(value, (int, float)) and not isinstance(value, bool)
                and value < 0):
            raise ValueError("line spacing value cannot be negative.")
        if mode in PRESET_HEIGHTS and "value" not in group:
            height = PRESET_HEIGHTS[mode]
        elif mode == "proportional":
            if value is None or isinstance(value, bool):
                raise ValueError(
                    "proportional line spacing needs value in percent.")
            height = int(round(float(value)))
            if height < 6 or height > 1000:
                raise ValueError(
                    "proportional value must be between 6 and 1000.")
        else:
            if value is None or isinstance(value, bool):
                raise ValueError("%s line spacing needs value in mm." % mode)
            height = mm_to_hmm(value)
    if struct_factory is None:
        import uno
        struct_factory = lambda: uno.createUnoStruct(
            "com.sun.star.style.LineSpacing")
    struct = struct_factory()
    struct.Mode = MODE_BY_NAME.get(mode, 0)
    struct.Height = height
    return struct
