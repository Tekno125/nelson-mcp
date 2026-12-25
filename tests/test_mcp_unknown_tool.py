# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Unknown MCP tool names are rejected before document resolution."""

from types import SimpleNamespace

import pytest

from plugin.modules.mcp.protocol import MCPProtocolHandler


@pytest.mark.parametrize("active_document", [False, True])
def test_unknown_tool_returns_structured_error_without_document_lookup(
        active_document):
    class Registry:
        def get(self, _name):
            return None

    handler = object.__new__(MCPProtocolHandler)
    handler.tool_registry = Registry()
    handler.services = SimpleNamespace(document=object())
    result = handler._execute_tool_on_main("missing_tool", {
        "_document": "doc-id" if active_document else None,
    })
    assert result == {
        "status": "error",
        "code": "unknown_tool",
        "message": "Unknown tool: missing_tool",
        "retryable": False,
    }
