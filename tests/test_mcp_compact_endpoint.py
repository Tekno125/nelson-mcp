# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Pure-Python checks for compact endpoints (issue #3, writer-compact).

A compact endpoint lists every tool with its full original description
and the same parameter shapes, but — for non-core tools only — without
the ``description`` text inside ``inputSchema``. Starter-pack tools are
listed complete, and the ``tool_info`` meta tool, which returns the
full original schemas, exists only there. The registered tools are
never modified.
"""

import pytest

from plugin.framework.service_registry import ServiceRegistry
from plugin.framework.tool_base import ToolBase
from plugin.framework.tool_context import ToolContext
from plugin.framework.tool_registry import ToolRegistry
from plugin.modules.mcp.active_doc import ActiveDocumentWatcher
from plugin.modules.mcp.compact import compact_schemas, \
    strip_schema_descriptions
from plugin.modules.mcp.protocol import MCPProtocolHandler
from plugin.modules.mcp.tools.tool_info import ToolInfo

OFFICE_DOC = "com.sun.star.document.OfficeDocument"

LONG_READING = (
    "Reads the document text. Paragraphs come back numbered so later "
    "calls can target them, and a locator may be given instead. "
    "Tables are reported separately from body paragraphs."
)
LONG_FORMAT = (
    "Formats paragraphs. Indents and spacing are set in millimetres. "
    "A cell target formats a single table cell paragraph instead of a "
    "body paragraph. Line spacing accepts a preset or an explicit value."
)

LOCATOR_DESC = "Target paragraph index (0-based)."


class FakeDoc:
    def __init__(self, doc_type, doc_id):
        self.type = doc_type
        self.id = doc_id

    def supportsService(self, name):
        return name == OFFICE_DOC


class FakeEnum:
    def __init__(self, docs):
        self._docs = list(docs)
        self._i = 0

    def hasMoreElements(self):
        return self._i < len(self._docs)

    def nextElement(self):
        doc = self._docs[self._i]
        self._i += 1
        return doc


class FakeDesktop:
    def __init__(self, docs):
        self._docs = docs

    def getComponents(self):
        return FakeComponents(self._docs)


class FakeComponents:
    def __init__(self, docs):
        self._docs = docs

    def createEnumeration(self):
        return FakeEnum(self._docs)


class DocSvc:
    def __init__(self, active=None, docs=()):
        self.doc = active
        self.docs = list(docs)

    def _get_desktop(self):
        return FakeDesktop(self.docs)

    def get_active_document(self):
        return self.doc

    def detect_doc_type(self, doc):
        return doc.type if doc is not None else None

    def get_doc_id(self, doc):
        return doc.id if doc is not None else None


class StarterTool(ToolBase):
    # text_read is in the starter pack: listed complete, never stripped.
    name = "text_read"
    description = LONG_READING
    parameters = {"type": "object", "properties": {
        "start_index": {"type": "integer",
                        "description": "Starting paragraph index."},
        "locator": {"type": "string",
                    "description": "Locator for the start position."},
    }, "required": ["start_index"]}
    doc_types = ["writer"]

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


class LongTool(ToolBase):
    name = "text_paragraph"
    aliases = ["text_para_format"]
    description = LONG_FORMAT
    parameters = {"type": "object", "properties": {
        "locator": {"type": "string", "description": LOCATOR_DESC},
        "indent": {
            "type": "object",
            "description": "Indents, in mm.",
            "properties": {
                "before_text": {"type": "number",
                                "description": "Indent before text."},
            },
        },
        "action": {"type": "string", "enum": ["apply", "get"],
                   "description": "Operation (default: apply)."},
    }, "required": ["locator"]}
    doc_types = ["writer"]

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


class CalcTool(ToolBase):
    name = "calc_sheet"
    description = "Rename, list or switch sheets. A summary action " \
                  "describes the active sheet. Nothing is deleted here."
    parameters = {"type": "object", "properties": {
        "name": {"type": "string", "description": "Sheet name."}}}
    doc_types = ["calc"]

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


def make_registry():
    reg = ToolRegistry(ServiceRegistry())
    for tool in (StarterTool(), LongTool(), CalcTool(), ToolInfo()):
        reg.register(tool)
    return reg


class FakeServices:
    def __init__(self, registry, watcher):
        self.tools = registry
        self._watcher = watcher

    def get(self, name):
        return self._watcher if name == "active_document" else None


def make_watcher(*docs):
    svc = DocSvc(active=docs[0] if docs else None, docs=docs)
    watcher = ActiveDocumentWatcher(svc)
    watcher.refresh()
    return watcher


def make_handler(watcher, compact=False, open_documents=False,
                 tool_filter=None):
    return MCPProtocolHandler(
        FakeServices(make_registry(), watcher),
        open_documents=open_documents, tool_filter=tool_filter,
        compact=compact)


def schemas_of(handler):
    return {s["name"]: s for s in handler._mcp_tools_list({})["tools"]}


def has_description_key(obj):
    if isinstance(obj, dict):
        return "description" in obj or any(
            has_description_key(v) for v in obj.values())
    if isinstance(obj, list):
        return any(has_description_key(v) for v in obj)
    return False


def execute_tool_info(tool_allowed=None, **kwargs):
    reg = make_registry()
    services = FakeServices(reg, make_watcher())
    ctx = ToolContext(doc=None, ctx=None, doc_type="writer",
                      services=services, caller="test",
                      tool_allowed=tool_allowed)
    return reg.execute("tool_info", ctx, **kwargs)


# ── strip_schema_descriptions / compact_schemas ───────────────────────

def test_strip_schema_descriptions_is_pure_and_deep():
    source = {"description": "outer", "properties": {
        "a": {"type": "object", "description": "inner", "properties": {
            "b": {"type": "string", "description": "leaf"}}}}}
    stripped = strip_schema_descriptions(source)
    assert not has_description_key(stripped)
    assert source["properties"]["a"]["description"] == "inner"


def test_compact_equals_full_schema_minus_descriptions():
    reg = make_registry()
    for doc_type in ("writer", "calc"):
        full = {s["name"]: s for s in reg.get_mcp_schemas(doc_type)}
        for schema in compact_schemas(list(full.values())):
            if schema["name"] in ("text_read", "tool_info"):
                assert schema["inputSchema"] == \
                    full[schema["name"]]["inputSchema"]
            else:
                assert schema["inputSchema"] == \
                    strip_schema_descriptions(
                        full[schema["name"]]["inputSchema"])
            assert schema["description"] == \
                full[schema["name"]]["description"]


# ── compact listing ───────────────────────────────────────────────────

def test_compact_keeps_tool_descriptions_verbatim():
    writer = FakeDoc("writer", "w")
    schemas = schemas_of(make_handler(make_watcher(writer), compact=True))
    assert schemas["text_paragraph"]["description"] == LONG_FORMAT
    assert schemas["text_read"]["description"] == LONG_READING


def test_compact_strips_param_descriptions_for_non_starter_only():
    writer = FakeDoc("writer", "w")
    schemas = schemas_of(make_handler(make_watcher(writer), compact=True))

    stripped = schemas["text_paragraph"]["inputSchema"]
    assert not has_description_key(stripped)
    # Shapes survive: types, enum, required, and the _document slot.
    assert stripped["properties"]["action"]["enum"] == ["apply", "get"]
    assert stripped["required"] == ["locator"]
    assert stripped["properties"]["_document"] == {"type": "string"}

    starter = schemas["text_read"]["inputSchema"]
    assert starter["properties"]["locator"]["description"] == \
        "Locator for the start position."
    assert "description" in starter["properties"]["_document"]


def test_plain_listing_is_untouched_and_hides_tool_info():
    writer = FakeDoc("writer", "w")
    schemas = schemas_of(make_handler(make_watcher(writer)))
    assert schemas["text_paragraph"]["description"] == LONG_FORMAT
    assert schemas["text_paragraph"]["inputSchema"]["properties"][
        "locator"]["description"] == LOCATOR_DESC
    assert "tool_info" not in schemas


def test_compact_adds_tool_info_full_even_when_filter_omits_it():
    writer = FakeDoc("writer", "w")
    handler = make_handler(make_watcher(writer), compact=True,
                           tool_filter={"text_paragraph"})
    schemas = schemas_of(handler)
    assert set(schemas) == {"text_paragraph", "tool_info"}
    assert schemas["tool_info"]["description"] == ToolInfo.description
    assert "description" in schemas["tool_info"]["inputSchema"][
        "properties"]["names"]


def test_compact_combines_with_open_documents():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    handler = make_handler(make_watcher(writer, calc), compact=True,
                           open_documents=True)
    schemas = schemas_of(handler)
    assert "calc_sheet" in schemas and "text_read" in schemas
    assert not has_description_key(schemas["calc_sheet"]["inputSchema"])
    assert has_description_key(schemas["text_read"]["inputSchema"])
    assert "tool_info" in schemas


def test_tool_info_call_gate():
    writer = FakeDoc("writer", "w")
    plain = make_handler(make_watcher(writer))
    plain._execute_with_backpressure = lambda name, args: {"status": "ok"}
    with pytest.raises(ValueError, match="compact"):
        plain._mcp_tools_call({"name": "tool_info", "arguments": {}})

    compact = make_handler(make_watcher(writer), compact=True,
                           tool_filter={"text_read"})
    compact._execute_with_backpressure = \
        lambda name, args: {"status": "ok"}
    result = compact._mcp_tools_call(
        {"name": "tool_info", "arguments": {"names": ["text_read"]}})
    assert result["isError"] is False


def test_compact_instructions_explain_document_once():
    writer = FakeDoc("writer", "w")
    plain = make_handler(make_watcher(writer))._mcp_initialize({})
    assert "tool_info" not in plain["instructions"]

    compact = make_handler(make_watcher(writer), compact=True) \
        ._mcp_initialize({})
    instructions = compact["instructions"]
    assert "COMPACT" in instructions
    assert "tool_info" in instructions
    # The _document format is spelled out once, here, instead of in
    # every tool's schema.
    assert "id:<doc_id>" in instructions and "path:<file>" in instructions


# ── tool_info itself ──────────────────────────────────────────────────

def test_tool_info_is_not_a_mutation_and_needs_no_document():
    assert ToolInfo.is_mutation is False
    assert ToolInfo.requires_doc is False
    assert ToolInfo.doc_types is None


def test_tool_info_tree_groups_tools():
    result = execute_tool_info()
    assert result["status"] == "ok" and result["mode"] == "tree"
    assert "text_read" in result["groups"]["text"]
    assert "text_paragraph" in result["groups"]["text"]
    assert "tool_info" in result["tree"]


def test_tool_info_detail_batch_alias_and_unknown():
    result = execute_tool_info(names=[
        "text_para_format", "text_read", "no_such_tool"])
    assert result["mode"] == "detail"
    by_name = {t["name"]: t for t in result["tools"]}
    assert set(by_name) == {"text_paragraph", "text_read"}
    assert by_name["text_paragraph"]["description"] == LONG_FORMAT
    assert result["unknown"] == ["no_such_tool"]


def test_tool_info_accepts_a_single_name_string():
    result = execute_tool_info(names="text_read")
    assert result["status"] == "ok" and result["mode"] == "detail"
    assert [t["name"] for t in result["tools"]] == ["text_read"]


def test_tool_info_rejects_non_list_names():
    result = execute_tool_info(names=123)
    assert result["status"] == "error"
    assert result["code"] == "invalid_params"
    assert result["retryable"] is False


def test_tool_info_tree_and_detail_respect_the_endpoint_filter():
    only_reading = lambda name: name == "text_read"  # noqa: E731
    result = execute_tool_info(
        tool_allowed=only_reading, names=["text_paragraph", "text_read"])
    assert [t["name"] for t in result["tools"]] == ["text_read"]
    assert result["unknown"] == ["text_paragraph"]

    tree = execute_tool_info(tool_allowed=only_reading)
    assert tree["mode"] == "tree"
    assert "text_paragraph" not in tree["groups"].get("text", [])


def test_tool_info_returns_original_param_descriptions():
    """The registered schema is unchanged: tool_info hands back the
    parameter descriptions the compact listing omitted."""
    result = execute_tool_info(names=["text_paragraph"])
    props = result["tools"][0]["inputSchema"]["properties"]
    assert props["locator"]["description"] == LOCATOR_DESC
    assert props["indent"]["description"] == "Indents, in mm."
    assert "id:<doc_id>" in props["_document"]["description"]
