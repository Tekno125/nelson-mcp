# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import (
    available_numbering_styles, hmm_to_mm, mm_to_hmm,
    resolve_numbering_style)


ALIGNMENTS = {"start": "LEFT", "center": "CENTER", "end": "RIGHT"}
FOLLOWED_BY = {
    "tab": "LISTTAB", "space": "SPACE", "nothing": "NOTHING",
    "newline": "NEWLINE",
}
POSITION_FIELDS = (
    "aligned_at_mm", "alignment", "followed_by", "tab_stop_at_mm",
    "indent_at_mm",
)
RULES_TYPE = "[]com.sun.star.beans.PropertyValue"


def _constants(factory=None):
    if factory is None:
        import uno
        factory = uno.getConstantByName

    def const(name):
        return factory("com.sun.star.text." + name)

    return {
        "mode": const("PositionAndSpaceMode.LABEL_ALIGNMENT"),
        "alignment": {name: const("HoriOrientation." + suffix)
                      for name, suffix in ALIGNMENTS.items()},
        "followed_by": {name: const("LabelFollow." + suffix)
                        for name, suffix in FOLLOWED_BY.items()},
    }


def _property_factory():
    import uno
    return uno.createUnoStruct


def _any_factory():
    import uno
    return uno.Any


def wrap_rules(props, any_factory=None):
    if any_factory is None:
        any_factory = _any_factory()
    return any_factory(RULES_TYPE, tuple(props))


def property_map(props):
    return {prop.Name: prop.Value for prop in props}


def read_position(props, constants):
    values = property_map(props)
    indent = values.get("IndentAt", 0)
    first = values.get("FirstLineIndent", 0)
    adjust = values.get("Adjust")
    followed = values.get("LabelFollowedBy")
    alignment = next((name for name, value in constants["alignment"].items()
                      if value == adjust), None)
    followed_by = next((name for name, value in
                        constants["followed_by"].items()
                        if value == followed), None)
    return {
        "aligned_at_mm": hmm_to_mm(indent + first),
        "alignment": alignment,
        "followed_by": followed_by,
        "tab_stop_at_mm": hmm_to_mm(values.get("ListtabStopPosition")),
        "indent_at_mm": hmm_to_mm(indent),
    }


def _length(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("%s must be a number in mm." % name)
    if value < 0:
        raise ValueError("%s cannot be negative." % name)
    return float(value)


def position_changes(props, position, constants):
    """Return {UNO property: value}; unset fields keep their current value."""
    if not isinstance(position, dict):
        raise ValueError("position must be an object.")
    unknown = [key for key in position if key not in POSITION_FIELDS]
    if unknown:
        raise ValueError("unknown position field(s): %s."
                         % ", ".join(unknown))
    if not position:
        raise ValueError("provide at least one field in position.")
    values = property_map(props)
    indent = values.get("IndentAt", 0)
    aligned = indent + values.get("FirstLineIndent", 0)
    new_indent = _length(position["indent_at_mm"], "indent_at_mm") \
        if "indent_at_mm" in position else hmm_to_mm(indent)
    new_aligned = _length(position["aligned_at_mm"], "aligned_at_mm") \
        if "aligned_at_mm" in position else hmm_to_mm(aligned)
    changes = {
        "PositionAndSpaceMode": constants["mode"],
        "IndentAt": mm_to_hmm(new_indent),
        "FirstLineIndent": mm_to_hmm(new_aligned - new_indent),
    }
    if "tab_stop_at_mm" in position:
        changes["ListtabStopPosition"] = mm_to_hmm(
            _length(position["tab_stop_at_mm"], "tab_stop_at_mm"))
    if "alignment" in position:
        name = position["alignment"]
        if name not in ALIGNMENTS:
            raise ValueError("alignment must be one of %s."
                             % ", ".join(ALIGNMENTS))
        changes["Adjust"] = constants["alignment"][name]
    if "followed_by" in position:
        name = position["followed_by"]
        if name not in FOLLOWED_BY:
            raise ValueError("followed_by must be one of %s."
                             % ", ".join(FOLLOWED_BY))
        changes["LabelFollowedBy"] = constants["followed_by"][name]
    return changes


def _property(factory, name, value):
    prop = factory("com.sun.star.beans.PropertyValue")
    prop.Name = name
    prop.Value = value
    return prop


def patch_rules(props, changes, factory=None):
    if factory is None:
        factory = _property_factory()
    result = []
    for prop in props:
        if prop.Name in changes:
            # Pop the key so only properties absent from the original rules
            # are appended below; a fresh struct carries the changed value.
            # NOTE: this intentionally consumes entries from *changes*.
            result.append(_property(factory, prop.Name, changes.pop(prop.Name)))
        else:
            result.append(prop)
    for name, value in changes.items():
        result.append(_property(factory, name, value))
    return tuple(result)


class TextNumberingPosition(ToolBase):
    name = "text_numbering_position"
    description = (
        "Inspect or change the Bullets and Numbering > Position settings of "
        "one level of a Writer NumberingStyles style. This edits the style's "
        "NumberingRules level, not a paragraph, so all paragraphs using the "
        "style are affected. action 'get' only reads; 'apply' changes only "
        "the supplied fields in position {aligned_at_mm, alignment "
        "(start|center|end), followed_by (tab|space|nothing|newline), "
        "tab_stop_at_mm, indent_at_mm}. Changing indent_at_mm alone keeps the "
        "label at its current absolute position. level is 0-9 (dialog 1-10 "
        "minus 1). Style defaults to 'Numbering 123'."
    )
    parameters = {
        "type": "object",
        "properties": {
            "style": {"type": "string",
                      "description": "NumberingStyles name."},
            "level": {"type": "integer",
                      "description": "Numbering level, 0-9 (default: 0)."},
            "action": {"type": "string", "enum": ["apply", "get"],
                       "description": "Operation (default: apply)."},
            "position": {
                "type": "object",
                "description": "Position fields to change, all optional.",
                "properties": {
                    "aligned_at_mm": {"type": "number"},
                    "alignment": {"type": "string",
                                  "enum": list(ALIGNMENTS)},
                    "followed_by": {"type": "string",
                                    "enum": list(FOLLOWED_BY)},
                    "tab_stop_at_mm": {"type": "number"},
                    "indent_at_mm": {"type": "number"},
                },
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    is_mutation = None
    # Injectable for pure-Python tests; production uses the real UNO values.
    constants = None
    factory = None
    any_factory = None

    def detects_mutation(self, **kwargs):
        return kwargs.get("action", "apply") != "get"

    def execute(self, ctx, **kwargs):
        action = kwargs.get("action", "apply")
        if action not in ("apply", "get"):
            return {"status": "error", "retryable": False,
                    "message": "action must be apply or get."}
        style_name = kwargs.get("style") or "Numbering 123"
        resolved = resolve_numbering_style(ctx.doc, style_name)
        if not resolved:
            return {"status": "error", "code": "numbering_style_not_found",
                    "message": "No numbering style named '%s'." % style_name,
                    "available": available_numbering_styles(ctx.doc),
                    "retryable": False}
        try:
            level = int(kwargs.get("level", 0))
        except (TypeError, ValueError):
            return {"status": "error", "retryable": False,
                    "message": "level must be an integer."}
        if level < 0 or level > 9:
            return {"status": "error", "retryable": False,
                    "message": "level must be between 0 and 9."}
        constants = self.constants or _constants()
        families = ctx.doc.getStyleFamilies()
        styles = families.getByName("NumberingStyles")
        style = styles.getByName(resolved)
        rules = style.getPropertyValue("NumberingRules")
        props = rules.getByIndex(level)
        before = read_position(props, constants)
        if action == "get":
            return {"status": "ok", "action": "get", "style": resolved,
                    "level": level, "before": before, "position": before}
        try:
            changes = position_changes(props, kwargs.get("position"),
                                       constants)
        except ValueError as e:
            return {"status": "error", "message": str(e), "retryable": False}
        patched = patch_rules(list(props), changes, factory=self.factory)
        rules.replaceByIndex(level, wrap_rules(
            patched, any_factory=self.any_factory))
        style.setPropertyValue("NumberingRules", rules)
        after = read_position(
            style.getPropertyValue("NumberingRules").getByIndex(level),
            constants)
        return {"status": "ok", "action": "apply", "style": resolved,
                "level": level, "before": before, "after": after}
