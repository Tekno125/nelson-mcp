# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import (
    CELL_TARGET_PARAMETERS, INDENT_FIELDS, SPACING_FIELDS,
    TARGET_PARAMETERS, flag_fields, get_paragraph, is_paragraph,
    length_fields, line_spacing_change, parse_table_cell_locator,
    read_paragraph, resolve_cell_target, target_indices)


def _resolve_targets(ctx, kwargs):
    """Return [(label, paragraph)] for body or cell targets, or None.

    A cell target is either table + cell (+ cell_paragraph) or a
    'table_cell:TABLE.CELL' locator. It cannot be mixed with body indices;
    a table or cell given alone is an error rather than a guess.
    """
    locator = kwargs.get("locator")
    is_cell_locator = (
        isinstance(locator, str)
        and locator.partition(":")[0].casefold() == "table_cell")
    table = kwargs.get("table") or kwargs.get("table_name")
    cell = kwargs.get("cell")

    if is_cell_locator:
        located_table, located_cell = parse_table_cell_locator(locator)
        if table and table.casefold() != located_table.casefold():
            raise ValueError("Conflicting table names in locator and 'table'.")
        if cell and cell.casefold() != located_cell.casefold():
            raise ValueError("Conflicting cell names in locator and 'cell'.")
        table, cell = located_table, located_cell

    if table or cell or is_cell_locator:
        if (kwargs.get("paragraph_indices")
                or kwargs.get("paragraph_index") is not None):
            raise ValueError(
                "A cell target cannot be combined with paragraph_index or "
                "paragraph_indices.")
        if not table or not cell:
            raise ValueError(
                "Provide both table and cell, e.g. table='Table2', "
                "cell='A2'.")
        info = resolve_cell_target(
            ctx, table, cell, kwargs.get("cell_paragraph", 0))
        if not is_paragraph(info["paragraph"]):
            raise ValueError(
                "Cell '%s' does not contain a paragraph." % info["cell"])
        label = {key: info[key]
                 for key in ("table", "cell", "cell_paragraph")}
        return [(label, info["paragraph"])]

    indices = target_indices(kwargs, ctx)
    if not indices:
        return None
    targets = []
    for index in indices:
        paragraph = get_paragraph(ctx, index)
        if paragraph is None:
            raise ValueError("Paragraph %d not found." % index)
        if not is_paragraph(paragraph):
            raise ValueError(
                "Locator points to a non-paragraph object at index %d." % index)
        targets.append(({"paragraph_index": index}, paragraph))
    return targets


class TextParagraph(ToolBase):
    name = "text_paragraph"
    aliases = ["text_indent"]
    description = (
        "Apply or inspect paragraph Indents & Spacing in millimetres. "
        "Three optional groups: indent (before_text, after_text, first_line, "
        "automatic), spacing (above, below, same_style_no_space), "
        "line_spacing (mode, value, activate_page). Only supplied fields are "
        "changed; omitted fields keep their current value. line_spacing.mode "
        "is single, 1.15, 1.5, double, proportional, at_least, leading or "
        "fixed; value is a percentage for proportional and millimetres for "
        "at_least/leading/fixed. Do not supply value together with a preset "
        "mode (single, 1.15, 1.5, double) — those modes already define the "
        "height and the call will be rejected. action 'get' reports all "
        "current values. Use paragraph_index, paragraph_indices or locator "
        "for body text, or table + cell (+ cell_paragraph, 0-based) / "
        "locator 'table_cell:Table2.A2' for a paragraph inside a table cell. "
        "Cell targeting is supported by text_paragraph only: text_numbering, "
        "text_numbering_convert and text_tab_stops still target body "
        "paragraphs only."
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_PARAMETERS,
            **CELL_TARGET_PARAMETERS,
            "action": {
                "type": "string",
                "enum": ["apply", "get"],
                "description": "Operation (default: apply).",
            },
            "indent": {
                "type": "object",
                "description": "Indents, in mm (first_line may be negative).",
                "properties": {
                    "before_text": {"type": "number"},
                    "after_text": {"type": "number"},
                    "first_line": {"type": "number"},
                    "automatic": {"type": "boolean"},
                },
            },
            "spacing": {
                "type": "object",
                "description": "Space above/below the paragraph, in mm.",
                "properties": {
                    "above": {"type": "number"},
                    "below": {"type": "number"},
                    "same_style_no_space": {"type": "boolean"},
                },
            },
            "line_spacing": {
                "type": "object",
                "description": (
                    "Line spacing mode and value. value is percent for "
                    "proportional, mm for at_least/leading/fixed, and must "
                    "not be supplied with preset modes (single, 1.15, 1.5, "
                    "double)."),
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": [
                            "single", "1.15", "1.5", "double",
                            "proportional", "at_least", "leading", "fixed",
                        ],
                    },
                    "value": {"type": "number"},
                    "activate_page": {"type": "boolean"},
                },
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    is_mutation = None

    def detects_mutation(self, **kwargs):
        return kwargs.get("action", "apply") != "get"

    def execute(self, ctx, **kwargs):
        action = kwargs.get("action", "apply")
        try:
            targets = _resolve_targets(ctx, kwargs)
        except (ValueError, TypeError) as e:
            return {"status": "error", "message": str(e), "retryable": False}
        if not targets:
            return {"status": "error",
                    "message": "Provide locator, paragraph_index, "
                               "paragraph_indices or a cell target."}

        indent = kwargs.get("indent") or {}
        spacing = kwargs.get("spacing") or {}
        line = kwargs.get("line_spacing") or {}
        for name, group in (("indent", indent), ("spacing", spacing),
                            ("line_spacing", line)):
            if not isinstance(group, dict):
                return {"status": "error",
                        "message": "%s must be an object." % name}
        # Unknown keys and non-boolean flags are refused here, before
        # the per-target loop: length_fields runs inside a try there,
        # but flag_fields does not, and a typo'd key used to report ok
        # while changing nothing.
        _allowed = {
            "indent": {name for name, _prop in INDENT_FIELDS},
            "spacing": {name for name, _prop in SPACING_FIELDS},
            "line_spacing": {"mode", "value", "activate_page"},
        }
        _flags = (("indent", indent, "automatic"),
                  ("spacing", spacing, "same_style_no_space"),
                  ("line_spacing", line, "activate_page"))
        for _name, _group in (("indent", indent), ("spacing", spacing),
                              ("line_spacing", line)):
            _unknown = sorted(set(_group) - _allowed[_name])
            if _unknown:
                return {"status": "error", "retryable": False,
                        "message": "%s has unknown field(s): %s. Allowed: %s."
                        % (_name, ", ".join(_unknown),
                           ", ".join(sorted(_allowed[_name])))}
        for _name, _group, _flag in _flags:
            if _flag in _group and not isinstance(_group[_flag], bool):
                return {"status": "error", "retryable": False,
                        "message": "%s.%s must be a boolean."
                        % (_name, _flag)}
        if action == "apply" and not (indent or spacing or line):
            return {"status": "error",
                    "message": "Provide at least one field in indent, "
                               "spacing or line_spacing."}

        # Validate and prepare every target before writing any of them, so a
        # bad field on a later paragraph cannot leave earlier ones half-edited.
        pending = []
        for label, paragraph in targets:
            before = read_paragraph(paragraph)
            changes = []
            # The final entry of each *_FIELDS tuple is a boolean flag, not a
            # length in mm: handle the length fields and the flag separately.
            try:
                changes.extend(length_fields(indent, INDENT_FIELDS[:-1]))
                changes.extend(length_fields(spacing, SPACING_FIELDS[:-1]))
            except ValueError as e:
                return {"status": "error", "message": str(e),
                        "retryable": False}
            changes.extend(flag_fields(indent, INDENT_FIELDS[-1:]))
            changes.extend(flag_fields(spacing, SPACING_FIELDS[-1:]))
            if line:
                try:
                    changes.append(
                        ("ParaLineSpacing", line_spacing_change(
                            paragraph, line)))
                except ValueError as e:
                    return {"status": "error", "message": str(e),
                            "retryable": False}
                if "activate_page" in line:
                    changes.append(("ParaRegisterModeActive",
                                    bool(line["activate_page"])))
            pending.append((label, paragraph, before, changes))

        results = []
        for label, paragraph, before, changes in pending:
            if action == "apply":
                for prop, value in changes:
                    paragraph.setPropertyValue(prop, value)
            results.append({
                **label,
                "before": before,
                "after": read_paragraph(paragraph),
            })

        return {"status": "ok", "action": action,
                "paragraphs": results, "count": len(results)}
