# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Shared helpers for the direct character-formatting tools.

Kept free of UNO imports at module level, like ``style_props.py`` and
``paragraph_support.py``, so the validation and mapping logic can be unit
tested without LibreOffice. UNO is imported only inside the functions that
need a live document.

The four user-facing features are Writer's Font toolbar toggles that had no
Nelson tool: Underline, Strikethrough, Sub/Superscript and Highlighting
Color. They are applied as direct formatting on a text range, never by
rewriting HTML: rewriting would replace the text and would lose comments
and fields inside the range.
"""

import re

# com.sun.star.awt.FontUnderline (offapi/com/sun/star/awt/FontUnderline.idl)
UNDERLINE = {
    "none": 0,
    "single": 1,
    "double": 2,
    "dotted": 3,
    "dash": 5,
    "long_dash": 6,
    "dash_dot": 7,
    "dash_dot_dot": 8,
    "small_wave": 9,
    "wave": 10,
    "double_wave": 11,
    "bold": 12,
    "bold_dotted": 13,
    "bold_dash": 14,
    "bold_long_dash": 15,
    "bold_dash_dot": 16,
    "bold_dash_dot_dot": 17,
    "bold_wave": 18,
}

# com.sun.star.awt.FontStrikeout
STRIKE = {
    "none": 0,
    "single": 1,
    "double": 2,
    "bold": 4,
    "slash": 5,
    "x": 6,
}

# Writer's own superscript/subscript presets (editeng/escapementitem.hxx:
# DFLT_ESC_SUPER=33, DFLT_ESC_SUB=-8, DFLT_ESC_PROP=58). Values are
# (CharEscapement, CharEscapementHeight).
SCRIPT = {
    "none": (0, 100),
    "super": (33, 58),
    "sub": (-8, 58),
}

UNDERLINE_BACK = {value: key for key, value in UNDERLINE.items()}
STRIKE_BACK = {value: key for key, value in STRIKE.items()}
SCRIPT_BACK = {value: key for key, value in SCRIPT.items()}

# Properties copied by text_clone_format and reset by text_clear_format.
# Deliberately explicit: copying *every* Char* property would also drag
# hyperlink and ruby state along with the visible formatting.
CLONE_CHAR_PROPERTIES = (
    "CharFontName", "CharFontStyleName", "CharHeight", "CharWeight",
    "CharPosture", "CharColor",
    "CharUnderline", "CharUnderlineHasColor", "CharUnderlineColor",
    "CharStrikeout", "CharEscapement", "CharEscapementHeight",
    "CharBackColor", "CharBackTransparent", "CharHighlight",
    "CharKerning", "CharCaseMap", "CharStyleName",
)

# Only reset when the caller opts in with include_paragraph=true.
CLEAR_PARA_PROPERTIES = (
    "ParaAdjust", "ParaLeftMargin", "ParaRightMargin",
    "ParaFirstLineIndent", "ParaTopMargin", "ParaBottomMargin",
    "ParaLineSpacing",
)

PROPERTY_KEYS = ("underline", "strike", "script", "highlight")

#: Sentinel used in the output of ``build_changes``: restore the style
#: default instead of writing a value.
RESET = object()

_COLOR_RE = re.compile(r"#?[0-9A-Fa-f]{6}\Z")


class CharFormatError(ValueError):
    """Bad arguments, with a message safe to return to the caller."""


def parse_color(value, label="color"):
    """Validate a ``#RRGGBB`` string and return its integer value."""
    if not isinstance(value, str) or not _COLOR_RE.fullmatch(value.strip()):
        raise CharFormatError("%s must be a colour like #1A2B3C, got %r"
                              % (label, value))
    return int(value.strip().lstrip("#"), 16)


def color_back(raw):
    """Render a UNO colour, including the -1 'automatic' value."""
    if raw is None or int(raw) < 0:
        return None
    return "#%06X" % int(raw)


def _enum_name(table, value, fallback):
    try:
        return table.get(int(value), fallback)
    except (TypeError, ValueError):
        return fallback


def _normalise_properties(properties):
    """Validate the readable properties dict. Returns it unchanged.

    ``underline`` may be a style name or ``{"style": ..., "color": ...}``.
    ``highlight`` is a colour or ``none``. Every other key is an enum name.
    """
    if not isinstance(properties, dict) or not properties:
        raise CharFormatError("properties must be a non-empty object.")
    unknown = sorted(set(properties) - set(PROPERTY_KEYS))
    if unknown:
        raise CharFormatError(
            "unknown character property: %s. Allowed: %s"
            % (", ".join(unknown), ", ".join(PROPERTY_KEYS)))

    normalised = {}
    for key, value in properties.items():
        if key == "underline":
            if isinstance(value, dict):
                style = value.get("style", "single")
                raw_color = value.get("color")
                if raw_color is not None:
                    parse_color(raw_color, "underline.color")
                if style not in UNDERLINE:
                    raise CharFormatError(
                        "underline.style must be one of %s, got %r"
                        % (", ".join(sorted(UNDERLINE)), style))
                normalised[key] = {"style": style, "color": raw_color}
            else:
                if value is None:
                    value = "none"
                if value not in UNDERLINE:
                    raise CharFormatError(
                        "underline must be one of %s, got %r"
                        % (", ".join(sorted(UNDERLINE)), value))
                normalised[key] = {"style": value, "color": None}
        elif key == "strike":
            if value is None:
                value = "none"
            if value not in STRIKE:
                raise CharFormatError(
                    "strike must be one of %s, got %r"
                    % (", ".join(sorted(STRIKE)), value))
            normalised[key] = value
        elif key == "script":
            if value is None:
                value = "none"
            if value not in SCRIPT:
                raise CharFormatError(
                    "script must be one of %s, got %r"
                    % (", ".join(sorted(SCRIPT)), value))
            normalised[key] = value
        elif key == "highlight":
            if value is None or (isinstance(value, str)
                                 and value.lower() == "none"):
                normalised[key] = None
            else:
                normalised[key] = parse_color(value, "highlight")
    return normalised


def build_changes(properties, action):
    """Translate readable properties to ``(uno_property, value)`` pairs.

    A value of ``RESET`` means ``setPropertyToDefault``. For ``action='get'``
    the result is empty. Unknown keys and bad values raise ``CharFormatError``.
    """
    if action not in ("apply", "remove", "get"):
        raise CharFormatError("action must be apply, remove or get.")
    if action == "get":
        return ()
    normalised = _normalise_properties(properties)
    changes = []

    for key, spec in normalised.items():
        if key == "underline":
            if action == "remove":
                changes.extend((name, RESET) for name in (
                    "CharUnderline", "CharUnderlineHasColor",
                    "CharUnderlineColor"))
            else:
                changes.append(("CharUnderline", UNDERLINE[spec["style"]]))
                if spec["color"] is not None:
                    changes.append(("CharUnderlineHasColor", True))
                    changes.append(("CharUnderlineColor",
                                    parse_color(spec["color"],
                                                "underline.color")))
                else:
                    changes.append(("CharUnderlineHasColor", False))
        elif key == "strike":
            changes.append(("CharStrikeout",
                            RESET if action == "remove" else STRIKE[spec]))
        elif key == "script":
            escapement, height = SCRIPT[spec]
            if action == "remove":
                changes.extend((("CharEscapement", RESET),
                                ("CharEscapementHeight", RESET)))
            else:
                changes.append(("CharEscapement", escapement))
                changes.append(("CharEscapementHeight", height))
        elif key == "highlight":
            if action == "remove" or spec is None:
                changes.append(("CharHighlight", RESET))
            else:
                changes.append(("CharHighlight", spec))
    return tuple(changes)


def read_state(rng):
    """Report the four features from a live UNO text range."""
    def get(name, default=None):
        try:
            return rng.getPropertyValue(name)
        except Exception:
            return default

    under = get("CharUnderline", 0)
    has_color = bool(get("CharUnderlineHasColor", False))
    under_color = color_back(get("CharUnderlineColor", -1))
    strike = get("CharStrikeout", 0)
    esc = get("CharEscapement", 0)
    height = get("CharEscapementHeight", 100)
    high = color_back(get("CharHighlight", -1))

    try:
        key = (int(esc), int(height))
        script = SCRIPT_BACK.get(key, "custom")
    except (TypeError, ValueError):
        script = "custom"

    state = {
        "underline": _enum_name(UNDERLINE_BACK, under, str(under)),
        "strike": _enum_name(STRIKE_BACK, strike, str(strike)),
        "script": script,
        "script_escapement": esc,
        "script_height": height,
        "highlight": high or "none",
    }
    if has_color and under_color:
        state["underline_color"] = under_color
    return state


def _property_state_name(state):
    """PyUNO returns an enum; compare by its ``value`` where available."""
    return getattr(state, "value", state)


def properties_to_copy(source):
    """Return ``(name, value)`` pairs that are direct formatting on *source*.

    DEFAULT_VALUE properties are skipped: those come from the paragraph or
    character style and must not be turned into hard attributes on the target.
    """
    pairs = []
    for name in CLONE_CHAR_PROPERTIES:
        try:
            state = source.getPropertyState(name)
        except Exception:
            continue
        if _property_state_name(state) == "DEFAULT_VALUE":
            continue
        try:
            pairs.append((name, source.getPropertyValue(name)))
        except Exception:
            continue
    return tuple(pairs)


def resolve_ranges(ctx, spec):
    """Resolve one target spec to UNO text ranges.

    A spec accepts either ``start`` + ``end`` (document-wide character
    offsets, the same coordinates as ``text_get_range(scope='range')``) or
    ``locator`` / ``paragraph_index`` / ``paragraph_indices`` for whole
    paragraphs. Mixing both is refused rather than guessed.
    """
    from plugin.modules.writer.ops import get_text_cursor_at_range
    from plugin.modules.writer.paragraph_support import (
        get_paragraph, is_paragraph, target_indices)

    if not isinstance(spec, dict):
        raise CharFormatError("target must be an object.")

    start, end = spec.get("start"), spec.get("end")
    if start is not None or end is not None:
        if start is None or end is None:
            raise CharFormatError("start and end must be provided together.")
        try:
            start, end = int(start), int(end)
        except (TypeError, ValueError):
            raise CharFormatError("start and end must be integers.")
        rng = get_text_cursor_at_range(ctx.doc, start, end)
        if rng is None:
            raise CharFormatError("invalid character range.")
        return [rng]

    try:
        indices = target_indices(spec, ctx)
    except ValueError as exc:
        raise CharFormatError(str(exc))
    if not indices:
        raise CharFormatError(
            "Provide locator, paragraph_index, paragraph_indices or "
            "start and end.")
    ranges = []
    for index in indices:
        paragraph = get_paragraph(ctx, index)
        if paragraph is None:
            raise CharFormatError("Paragraph %d not found." % index)
        if not is_paragraph(paragraph):
            raise CharFormatError(
                "Locator points to a non-paragraph object at index %d." % index)
        ranges.append(paragraph)
    return ranges
