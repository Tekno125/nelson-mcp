# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Direct character formatting tools for Writer.

These are the Font-toolbar features that had no Nelson tool: Underline,
Strikethrough, Sub/Superscript and Highlighting Color, plus Clone Formatting
and Clear Direct Formatting. All of them work on an existing text range via
UNO properties; none of them rewrites the text.
"""

from plugin.framework.tool_base import ToolBase
from plugin.modules.writer import char_format_support as cfs
from plugin.modules.writer.paragraph_support import TARGET_PARAMETERS


TARGET_SCHEMA = {
    **TARGET_PARAMETERS,
    "start": {
        "type": "integer",
        "description": (
            "Start of a document-wide character range (0-based), the same "
            "coordinates as text_get_range(scope='range'). Must be given "
            "together with end; cannot be mixed with paragraph targets."),
    },
    "end": {
        "type": "integer",
        "description": (
            "End of a document-wide character range (exclusive). Must be "
            "given together with start."),
    },
}

TARGET_HELP = (
    " A target is required: provide locator or paragraph_index (or "
    "paragraph_indices), or start and end for a character range."
)

# Nested source/target objects of text_clone_format use the same shape as
# the top-level range parameters.
RANGE_OBJECT = {
    "type": "object",
    "description": (
        "One range: locator/paragraph_index (or paragraph_indices) for a "
        "whole paragraph, or start and end for a character range."),
    **TARGET_SCHEMA,
}


def _error(message):
    return {"status": "error", "message": message, "retryable": False}


def _resolve(ctx, spec):
    """Return ``(ranges, error_response)``; exactly one is non-None."""
    try:
        return cfs.resolve_ranges(ctx, spec), None
    except cfs.CharFormatError as exc:
        return None, _error(str(exc))


def _apply_changes(rng, changes):
    """Apply build_changes() output. Returns names that could not be set."""
    skipped = []
    for name, value in changes:
        try:
            if value is cfs.RESET:
                rng.setPropertyToDefault(name)
            else:
                rng.setPropertyValue(name, value)
        except Exception:
            skipped.append(name)
    return skipped


def _reset_direct(rng, names):
    """Restore style defaults, skipping properties that are already default."""
    reset, skipped = 0, []
    for name in names:
        if not cfs.is_direct(rng, name):
            continue
        try:
            rng.setPropertyToDefault(name)
            reset += 1
        except Exception:
            skipped.append(name)
    return reset, skipped


class TextCharFormat(ToolBase):
    """Apply, remove or inspect direct character formatting on a range."""

    name = "text_char_format"
    description = (
        "Apply or remove Writer's Font-toolbar character formatting on an "
        "existing text range: underline (with optional colour), "
        "strikethrough, subscript/superscript and character highlighting. "
        "action 'apply' writes direct formatting, 'remove' restores the "
        "style default for the named properties, 'get' reports current "
        "values without changing anything." + TARGET_HELP +
        " Highlight uses CharHighlight, the same property as Writer's "
        "Highlighting Color button, not character background."
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_SCHEMA,
            "action": {
                "type": "string",
                "enum": ["apply", "remove", "get"],
                "description": "Operation (default: apply).",
            },
            "properties": {
                "type": "object",
                "description": (
                    "underline: 'none', 'single', 'double', 'dotted', "
                    "'dash', 'wave', etc. or {style, color:'#RRGGBB'}; "
                    "strike: 'none', 'single', 'double', 'bold', 'slash', "
                    "'x'; script: 'none', 'super', 'sub'; highlight: "
                    "'#RRGGBB' or 'none'. For 'remove', list the keys to "
                    "clear; their values are ignored. For 'get', omit to "
                    "report all four."),
                "properties": {
                    "underline": {},
                    "strike": {"type": "string"},
                    "script": {"type": "string"},
                    "highlight": {},
                },
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    tier = "core"
    is_mutation = None

    def detects_mutation(self, **kwargs):
        return kwargs.get("action", "apply") != "get"

    def execute(self, ctx, **kwargs):
        action = kwargs.get("action", "apply")
        properties = kwargs.get("properties")
        try:
            changes = cfs.build_changes(properties, action)
        except cfs.CharFormatError as exc:
            return _error(str(exc))

        ranges, error = _resolve(ctx, kwargs)
        if error:
            return error

        targets = []
        skipped_all = []
        for rng in ranges:
            before = cfs.read_state(rng)
            if changes:
                skipped = _apply_changes(rng, changes)
                skipped_all.extend(skipped)
            after = cfs.read_state(rng)
            entry = {"before": before}
            if action != "get":
                entry["after"] = after
            else:
                entry["state"] = after
            targets.append(entry)

        result = {"status": "ok", "action": action, "count": len(targets),
                  "targets": targets}
        if skipped_all:
            result["skipped_properties"] = sorted(set(skipped_all))
        return result


class TextCloneFormat(ToolBase):
    """Copy direct character formatting from one range to others."""

    name = "text_clone_format"
    description = (
        "Clone Formatting for text: copy direct character formatting "
        "(font, size, weight, colour, underline, strikethrough, "
        "sub/superscript, background/highlight, character style) from a "
        "source range to one or more target ranges. Properties inherited "
        "from the style are not copied, so the target does not gain hard "
        "attributes the source only inherits."
        " The source object accepts locator/paragraph_index or start/end; "
        "targets is a non-empty array of the same objects."
    )
    parameters = {
        "type": "object",
        "properties": {
            "source": RANGE_OBJECT,
            "targets": {
                "type": "array",
                "items": RANGE_OBJECT,
                "description": "Non-empty list of ranges to format.",
            },
        },
        "required": ["source", "targets"],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        source_spec = kwargs.get("source")
        targets_spec = kwargs.get("targets")
        if not isinstance(targets_spec, list) or not targets_spec:
            return _error("targets must be a non-empty array.")

        source_ranges, error = _resolve(ctx, source_spec)
        if error:
            return error
        if len(source_ranges) != 1:
            return _error("source must be a single range.")

        pairs = cfs.properties_to_copy(source_ranges[0])
        if not pairs:
            return {"status": "ok", "copied": [], "count": 0,
                    "message": "Source has no direct character formatting."}

        # Resolve every target before applying any of them: applying
        # sequentially meant an invalid later target left the earlier
        # ones already cloned when the call then failed.
        resolved_targets = []
        for spec in targets_spec:
            ranges, error = _resolve(ctx, spec)
            if error:
                return error
            resolved_targets.extend(ranges)

        applied = 0
        skipped = []
        for rng in resolved_targets:
            for name in _apply_changes(rng, pairs):
                skipped.append(name)
            applied += 1

        result = {
            "status": "ok",
            "copied": [name for name, _value in pairs],
            "count": applied,
        }
        if skipped:
            result["skipped_properties"] = sorted(set(skipped))
        return result


class TextClearFormat(ToolBase):
    """Remove direct character formatting from a range."""

    name = "text_clear_format"
    description = (
        "Clear Direct Formatting for text: restore the style defaults of "
        "all character properties (font, size, weight, colour, underline, "
        "strikethrough, sub/superscript, background/highlight) on the "
        "target range. Set include_paragraph=true to also reset the common "
        "direct paragraph properties (alignment, indents, spacing)." +
        TARGET_HELP
    )
    parameters = {
        "type": "object",
        "properties": {
            **TARGET_SCHEMA,
            "include_paragraph": {
                "type": "boolean",
                "description": (
                    "Also reset direct paragraph alignment, indents and "
                    "spacing (default: false, character formatting only)."),
            },
        },
        "required": [],
    }
    doc_types = ["writer"]
    is_mutation = True

    def execute(self, ctx, **kwargs):
        ranges, error = _resolve(ctx, kwargs)
        if error:
            return error

        names = list(cfs.CLONE_CHAR_PROPERTIES)
        if kwargs.get("include_paragraph"):
            names.extend(cfs.CLEAR_PARA_PROPERTIES)

        reset = 0
        skipped = []
        for rng in ranges:
            count, failed = _reset_direct(rng, names)
            reset += count
            skipped.extend(failed)

        result = {"status": "ok", "count": len(ranges), "reset": reset}
        if skipped:
            result["skipped_properties"] = sorted(set(skipped))
        return result
