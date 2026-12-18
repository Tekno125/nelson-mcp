# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Compact schemas for the ``writer-compact`` endpoint (issue #3).

Every tool stays listed and directly callable with its full original
description. What a compact listing omits — for non-core tools only —
is the ``description`` text inside ``inputSchema``: parameter names,
types, ``required`` and ``enum`` values remain, so the call shape is
still visible, while the per-parameter prose (by far the largest part
of a tool list) is dropped. The full parameter schemas remain one
``tool_info`` call away.

Core ("starter pack") tools are exempt and listed complete, parameter
descriptions included, because a fresh agent session needs them most
and should not have to ask first (issue section 4.4).

This module only transforms already-built MCP schemas. The registered
tools and their parameters are never modified, so every other endpoint
and ``tool_info`` itself keep returning the full original schemas.
"""

#: Tool carrying full schemas on compact endpoints. Never compacted.
INFO_TOOL = "tool_info"

#: Core tools listed complete on compact endpoints, parameter
#: descriptions included. ``tool_info`` is included for completeness
#: even though it is also special-cased as never compacted.
STARTER_PACK = frozenset((
    "doc_list_open",
    "doc_create",
    "doc_open",
    "nav_outline",
    "nav_tree",
    "text_read",
    "text_find",
    "text_replace",
    "text_insert",
    "text_set",
    INFO_TOOL,
))


def strip_schema_descriptions(obj):
    """Copy *obj* with every ``description`` key removed, at any depth.

    Pure: dicts and lists are rebuilt, scalars pass through, and the
    input is never mutated. Applied only inside ``inputSchema``, never
    to a tool's own top-level description.
    """
    if isinstance(obj, dict):
        return {key: strip_schema_descriptions(value)
                for key, value in obj.items() if key != "description"}
    if isinstance(obj, list):
        return [strip_schema_descriptions(value) for value in obj]
    return obj


def compact_schemas(schemas):
    """Return *schemas* with parameter descriptions stripped.

    The tool-level ``description`` is passed through verbatim for every
    tool. Starter-pack tools (and ``tool_info`` itself) keep their
    ``inputSchema`` complete as well; all other tools lose only the
    ``description`` keys inside it.
    """
    out = []
    for schema in schemas:
        if schema.get("name") in STARTER_PACK:
            out.append(schema)
            continue
        compacted = dict(schema)
        compacted["inputSchema"] = strip_schema_descriptions(
            schema.get("inputSchema") or {})
        out.append(compacted)
    return out


def build_tree(tools):
    """Group *tools* by ``tool_group()`` into a tree for ``tool_info``.

    Returns ``{"groups": {group: [names]}, "tree": "group: a, b\\n..."}``
    with groups and names sorted, so the output is stable across calls.
    """
    groups = {}
    for tool in tools:
        groups.setdefault(tool.tool_group(), []).append(tool.name)
    for names in groups.values():
        names.sort()
    lines = ["%s: %s" % (group, ", ".join(groups[group]))
             for group in sorted(groups)]
    return {"groups": groups, "tree": "\n".join(lines)}
