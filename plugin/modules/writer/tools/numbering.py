# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import (
    NUMBERING_START_MAX, TARGET_PARAMETERS, available_numbering_styles,
    get_paragraph, is_paragraph, read_numbering, resolve_numbering_style,
    strict_bool, strict_int, target_indices)


class TextNumbering(ToolBase):
    name = "text_numbering"
    aliases = ["numbering_set"]
    description = (
        "Apply, remove or inspect real Writer list numbering on paragraphs. "
        "action: 'apply' uses a NumberingStyles style (default 'Numbering "
        "123'), level (0-9), start (first number) and continue_previous. "
        "Use paragraph_index, paragraph_indices or locator; indices stay "
        "stable when using 'bookmark:NAME' locators. "
        "'get' reports the numbering state without changing anything."
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_PARAMETERS,
            "action": {
                "type": "string",
                "enum": ["apply", "remove", "get"],
                "description": "Operation (default: apply).",
            },
            "style": {
                "type": "string",
                "description": (
                    "NumberingStyles name, e.g. 'Numbering 123', "
                    "'Numbering ABC', 'List 1'. Default: 'Numbering 123'."),
            },
            "start": {
                "type": "integer",
                "description": "Number for the first target paragraph.",
            },
            "level": {
                "type": "integer",
                "description": "List level, 0-9 (default: 0).",
            },
            "continue_previous": {
                "type": "boolean",
                "description": (
                    "Do not restart numbering at the first target; "
                    "continue the preceding list."),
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

        style_name = kwargs.get("style") or "Numbering 123"
        resolved = None
        if action == "apply":
            resolved = resolve_numbering_style(ctx.doc, style_name)
            if not resolved:
                return {
                    "status": "error",
                    "code": "numbering_style_not_found",
                    "message": "No numbering style named '%s'." % style_name,
                    "available": available_numbering_styles(ctx.doc),
                    "retryable": False,
                }

        try:
            level = strict_int(kwargs.get("level", 0), "level", 0, 9)
            start = kwargs.get("start")
            if start is not None:
                start = strict_int(start, "start", 0, NUMBERING_START_MAX)
        except ValueError as e:
            return {"status": "error", "retryable": False,
                    "message": str(e)}
        try:
            continue_previous = strict_bool(
                kwargs.get("continue_previous", False), "continue_previous")
        except ValueError as e:
            return {"status": "error", "retryable": False,
                    "message": str(e)}
        if start is not None and continue_previous:
            return {"status": "error", "retryable": False,
                    "message": "start cannot be combined with "
                               "continue_previous."}

        paragraphs = []
        for index in indices:
            paragraph = get_paragraph(ctx, index)
            if paragraph is None:
                return {"status": "error",
                        "message": "Paragraph %d not found." % index}
            if not is_paragraph(paragraph):
                return {"status": "error", "retryable": False,
                        "message": "Locator points to a non-paragraph object "
                                   "at index %d." % index}
            paragraphs.append((index, paragraph))

        changes = []
        for position, (index, paragraph) in enumerate(paragraphs):
            before = read_numbering(paragraph)
            if action == "apply":
                paragraph.setPropertyValue("NumberingStyleName", resolved)
                paragraph.setPropertyValue("NumberingLevel", level)
                paragraph.setPropertyValue("NumberingIsNumber", True)
                restart = (start is not None and position == 0
                           and not continue_previous)
                paragraph.setPropertyValue("ParaIsNumberingRestart", restart)
                if restart:
                    paragraph.setPropertyValue("NumberingStartValue", start)
            elif action == "remove":
                no_list = resolve_numbering_style(ctx.doc, "No List")
                paragraph.setPropertyValue(
                    "NumberingStyleName", no_list or "")
                paragraph.setPropertyValue("NumberingIsNumber", False)
                paragraph.setPropertyValue("ParaIsNumberingRestart", False)
                paragraph.setPropertyValue("NumberingStartValue", 1)
            changes.append({
                "paragraph_index": index,
                "before": before,
                "after": read_numbering(paragraph),
            })

        result = {"status": "ok", "action": action,
                  "paragraphs": changes, "count": len(changes)}
        if action == "apply":
            result["style"] = resolved
        return result
