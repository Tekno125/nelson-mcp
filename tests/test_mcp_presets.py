# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Pure-Python checks for the static MCP endpoint presets.

Presets are hand-maintained lists: a new tool is never added automatically.
These tests guard the fork additions so they cannot silently disappear.
"""

from plugin.modules.mcp import PRESETS


def test_writer_read_includes_table_get():
    """table_get is a pure read tool (is_mutation = False)."""
    assert "table_get" in PRESETS["writer-read"]


def test_writer_fork_lists_the_fork_formatting_tools():
    assert PRESETS["writer-fork"] == [
        "text_numbering", "text_paragraph", "text_numbering_convert",
        "text_char_format", "table_border", "table_cells",
    ]


def test_writer_read_stays_read_only():
    """Dual-mode tools can also apply edits, so they stay out of 'read'."""
    for name in ("text_numbering", "text_numbering_position", "text_tab_stops",
                 "table_border", "text_paragraph", "text_char_format",
                 "text_clone_format", "text_clear_format",
                 "text_numbering_convert", "table_cells", "table_size"):
        assert name not in PRESETS["writer-read"]


def test_presets_have_no_duplicate_tool_names():
    for preset, tools in PRESETS.items():
        assert len(tools) == len(set(tools)), preset
