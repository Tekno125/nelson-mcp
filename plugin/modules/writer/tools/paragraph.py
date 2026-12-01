# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import (
    INDENT_FIELDS, SPACING_FIELDS, TARGET_PARAMETERS, flag_fields,
    get_paragraph, is_paragraph, length_fields, line_spacing_change,
    read_paragraph, target_indices)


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
        "current values. Use paragraph_index, paragraph_indices or locator."
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_PARAMETERS,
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
            indices = target_indices(kwargs, ctx)
        except ValueError as e:
            return {"status": "error", "message": str(e), "retryable": False}
        if not indices:
            return {"status": "error",
                    "message": "Provide locator, paragraph_index or "
                               "paragraph_indices."}

        indent = kwargs.get("indent") or {}
        spacing = kwargs.get("spacing") or {}
        line = kwargs.get("line_spacing") or {}
        for name, group in (("indent", indent), ("spacing", spacing),
                            ("line_spacing", line)):
            if not isinstance(group, dict):
                return {"status": "error",
                        "message": "%s must be an object." % name}
        if action == "apply" and not (indent or spacing or line):
            return {"status": "error",
                    "message": "Provide at least one field in indent, "
                               "spacing or line_spacing."}

        pending = []
        for index in indices:
            paragraph = get_paragraph(ctx, index)
            if paragraph is None:
                return {"status": "error",
                        "message": "Paragraph %d not found." % index}
            if not is_paragraph(paragraph):
                return {"status": "error", "retryable": False,
                        "message": "Locator points to a non-paragraph object "
                                   "at index %d." % index}
            before = read_paragraph(paragraph)
            changes = []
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
            pending.append((index, paragraph, before, changes))

        results = []
        for index, paragraph, before, changes in pending:
            if action == "apply":
                for prop, value in changes:
                    paragraph.setPropertyValue(prop, value)
            results.append({
                "paragraph_index": index,
                "before": before,
                "after": read_paragraph(paragraph),
            })

        return {"status": "ok", "action": action,
                "paragraphs": results, "count": len(results)}
