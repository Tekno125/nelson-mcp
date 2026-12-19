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


def test_writer_compact_preset_covers_writer_families_by_wildcard():
    """Issue #3: the compact preset lists families, not tool names, so a
    new Writer tool is covered without editing the preset. tool_info is
    deliberately absent: the protocol handler adds it on compact
    endpoints whether it is listed or not."""
    lines = PRESETS["writer-compact"]
    for family in ("doc_*", "text_*", "table_*", "nav_*"):
        assert family in lines
    assert "tool_info" not in lines


def test_all_preset_is_single_wildcard():
    """The 'all' preset recreates /mcp/all: one '*' line matching every
    tool name, so the user never lists tools by hand and new tools are
    covered automatically. on_create_preset pairs it with
    open_documents=true."""
    assert PRESETS["all"] == ["*"]
