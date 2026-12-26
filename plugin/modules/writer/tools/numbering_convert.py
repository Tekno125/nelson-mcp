# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

import re

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer.paragraph_support import (
    NUMBERING_START_MAX, TARGET_PARAMETERS, available_numbering_styles,
    get_paragraph, is_paragraph, read_numbering, resolve_numbering_style,
    strict_bool, strict_int, target_indices)

DEFAULT_PATTERN = r"^[0-9]+\.\s+"
DEFAULT_STYLE = "Numbering 123"


def compile_pattern(pattern):
    """Return a regex that only strips a typed number at the start of a line.

    An unanchored pattern could delete text from the middle of a paragraph,
    and a pattern matching the empty string could delete nothing while still
    claiming a conversion. Refuse both before touching the document.
    """
    if not isinstance(pattern, str) or not pattern:
        raise ValueError("pattern must be a non-empty string.")
    if not pattern.startswith("^"):
        raise ValueError("pattern must start with '^' so it only strips a "
                         "number at the start of the paragraph.")
    try:
        regex = re.compile(pattern)
    except re.error as e:
        raise ValueError("Invalid regex: %s" % e)
    if regex.match(""):
        raise ValueError("pattern must match at least one character.")
    return regex


def matched_prefix(regex, text):
    """Return the leading typed number, or None when the text does not match."""
    match = regex.match(text or "")
    return match.group(0) if match else None


def delete_prefix(paragraph, prefix):
    """Remove *prefix* from the start of a paragraph, keeping later formatting.

    Only the matched characters are deleted with setString(""), so character
    formatting on the remaining text is left alone. The selection is checked
    against *prefix* first: a mismatch (for example a surrogate pair counted
    differently by UNO and Python) fails before anything is removed.
    """
    text = paragraph.getText()
    cursor = text.createTextCursorByRange(paragraph.getStart())
    if not cursor.goRight(len(prefix), True) or cursor.getString() != prefix:
        raise ValueError("Could not select the typed number '%s' at the "
                         "start of the paragraph." % prefix)
    cursor.setString("")


class TextNumberingConvert(ToolBase):
    name = "text_numbering_convert"
    description = (
        "Convert typed list numbers into real Writer numbering in one undo "
        "step. For each targeted paragraph, strip the leading number matched "
        "by pattern (default '^[0-9]+\\.\\s+') and apply a NumberingStyles "
        "style (default 'Numbering 123') at level 0-9. Use paragraph_index, "
        "paragraph_indices or locator; indices stay stable when using "
        "'bookmark:NAME' locators. 'start' numbers the first converted "
        "paragraph and cannot be combined with 'continue_previous'. "
        "Paragraphs that do not match are reported in 'skipped' and left "
        "untouched. One doc_undo restores both the text and the numbering. "
        "CAUTION: the matched prefix is deleted outright, so a broad custom "
        "pattern such as '^.+' can erase the whole paragraph text. Prefer the "
        "narrow default, check the returned 'converted'/'skipped' with "
        "text_read, and call doc_undo before saving if the result is wrong."
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_PARAMETERS,
            "pattern": {
                "type": "string",
                "description": (
                    "Regex matched at the start of each targeted paragraph; "
                    "the whole match is deleted, so a broad pattern like "
                    "'^.+' would erase the entire paragraph. Must begin with "
                    "'^'. Default: '^[0-9]+\\.\\s+'."),
            },
            "style": {
                "type": "string",
                "description": (
                    "NumberingStyles name, e.g. 'Numbering 123', "
                    "'Numbering ABC'. Default: 'Numbering 123'."),
            },
            "level": {
                "type": "integer",
                "description": "List level, 0-9 (default: 0).",
            },
            "start": {
                "type": "integer",
                "description": "Number for the first converted paragraph.",
            },
            "continue_previous": {
                "type": "boolean",
                "description": (
                    "Do not restart numbering at the first converted "
                    "paragraph; continue the preceding list."),
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    is_mutation = True

    @staticmethod
    def _error(message, **extra):
        result = {"status": "error", "message": message, "retryable": False}
        result.update(extra)
        return result

    def execute(self, ctx, **kwargs):
        pattern_text = kwargs.get("pattern", DEFAULT_PATTERN)
        try:
            regex = compile_pattern(pattern_text)
        except ValueError as e:
            return self._error(str(e))

        try:
            indices = target_indices(kwargs, ctx)
        except (ValueError, TypeError) as e:
            return self._error(str(e))
        if not indices:
            return self._error("Provide locator, paragraph_index or "
                               "paragraph_indices.")

        style_name = kwargs.get("style") or DEFAULT_STYLE
        resolved = resolve_numbering_style(ctx.doc, style_name)
        if not resolved:
            return self._error(
                "No numbering style named '%s'." % style_name,
                code="numbering_style_not_found",
                available=available_numbering_styles(ctx.doc))

        try:
            level = strict_int(kwargs.get("level", 0), "level", 0, 9)
            start = kwargs.get("start")
            if start is not None:
                start = strict_int(start, "start", 0, NUMBERING_START_MAX)
        except ValueError as e:
            return self._error(str(e))
        try:
            continue_previous = strict_bool(
                kwargs.get("continue_previous", False), "continue_previous")
        except ValueError as e:
            return self._error(str(e))
        if start is not None and continue_previous:
            return self._error("start cannot be combined with "
                               "continue_previous.")

        paragraphs = []
        for index in indices:
            paragraph = get_paragraph(ctx, index)
            if paragraph is None:
                return self._error("Paragraph %d not found." % index)
            if not is_paragraph(paragraph):
                return self._error(
                    "Locator points to a non-paragraph object at index %d."
                    % index)
            paragraphs.append((index, paragraph))

        converted = []
        skipped = []
        for position, (index, paragraph) in enumerate(paragraphs):
            old_text = paragraph.getString()
            prefix = matched_prefix(regex, old_text)
            if prefix is None:
                skipped.append({
                    "paragraph_index": index,
                    "text": old_text,
                    "reason": "pattern did not match",
                })
                continue

            before = read_numbering(paragraph)
            try:
                delete_prefix(paragraph, prefix)
            except (ValueError, RuntimeError) as e:
                return self._error(str(e))
            # The restart belongs to the first *converted* paragraph,
            # not the first targeted one: a skipped non-match ahead of
            # it must not consume the start value.
            restart = (start is not None and not converted
                       and not continue_previous)
            paragraph.setPropertyValue("NumberingStyleName", resolved)
            paragraph.setPropertyValue("NumberingLevel", level)
            paragraph.setPropertyValue("NumberingIsNumber", True)
            paragraph.setPropertyValue("ParaIsNumberingRestart", restart)
            if restart:
                paragraph.setPropertyValue("NumberingStartValue", start)
            converted.append({
                "paragraph_index": index,
                "prefix_removed": prefix,
                "text_before": old_text,
                "text_after": paragraph.getString(),
                "before": before,
                "after": read_numbering(paragraph),
            })

        result = {
            "status": "ok",
            "pattern": pattern_text,
            "style": resolved,
            "level": level,
            "converted": converted,
            "skipped": skipped,
            "count": len(converted),
        }
        if not converted:
            result["warning"] = (
                "No targeted paragraph matched %r; nothing was changed."
                % pattern_text)
        return result
