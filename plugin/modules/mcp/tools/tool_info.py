# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""``tool_info`` — full parameter schemas on compact endpoints (issue #3).

Only advertised (and only callable) on endpoints created with
``compact: true``; the MCP protocol handler hides it everywhere else.
Called without names it returns the tool list as a tree grouped by
``ToolBase.tool_group()``; called with names it returns the full MCP
schema (description + inputSchema, parameter descriptions included)
of each requested tool in one call. Aliases resolve to the current
tool name, and unknown names come back as an ``unknown`` list instead
of failing the whole call.
"""

from plugin.framework.schema_convert import to_mcp_schema
from plugin.framework.tool_base import ToolBase
from plugin.modules.mcp.compact import build_tree


def _registry(ctx):
    """The tool registry, via ``ctx.services`` (protocol uses the same)."""
    services = getattr(ctx, "services", None)
    registry = getattr(services, "tools", None)
    if registry is None and hasattr(services, "get"):
        registry = services.get("tools")
    return registry


class ToolInfo(ToolBase):
    name = "tool_info"
    description: (
        "Read full parameter details about other tools on this compact "
        "endpoint. The tool list already shows every tool's full "
        "description, but parameter descriptions are omitted there for "
        "non-core tools. Call with one or more tool names to get their "
        "complete parameter schemas in a single response — do that "
        "before using a tool whose parameters you are unsure about "
        "(this is also where the _document format is spelled out). "
        "Call without 'names' to get every tool grouped by family as a "
        "tree. Core tools (doc_list_open, nav_outline, text_read, "
        "text_find, text_insert, ...) are listed complete, parameter "
        "descriptions included, and need no lookup."
    )
    parameters = {
        "type": "object",
        "properties": {
            "names": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Optional. Tool names to describe in full. Omit "
                    "(or pass an empty list) for the grouped tree of "
                    "all tools instead."
                ),
            },
        },
    }
    doc_types = None
    requires_doc = False
    is_mutation = False

    def execute(self, ctx, **kwargs):
        registry = _registry(ctx)
        if registry is None:
            return {
                "status": "error",
                "code": "no_registry",
                "message": "Tool_info has no access to the tool registry.",
                "retryable": False,
            }

        names = kwargs.get("names") or []
        if not names:
            tools = [registry.get(name)
                     for name in registry.list_tool_names()]
            result = {"status": "ok", "mode": "tree"}
            result.update(build_tree([t for t in tools if t is not None]))
            return result

        detail, unknown = [], []
        for name in names:
            tool = registry.get(name) if isinstance(name, str) else None
            if tool is None:
                unknown.append(name)
                continue
            detail.append(to_mcp_schema(tool))
        result = {"status": "ok", "mode": "detail", "tools": detail}
        if unknown:
            result["unknown"] = unknown
        return result
