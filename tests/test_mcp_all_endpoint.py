# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Pure-Python checks for endpoints that list every open document type.

An endpoint with ``open_documents=True`` advertises the union of the types
of all open documents, still narrowed by its tool lines. With nothing open
it advertises only tools that need no document — never every tool. The
default /mcp endpoint keeps the old active-document filtering.
"""

from plugin.framework.tool_base import ToolBase
from plugin.framework.tool_registry import ToolRegistry
from plugin.framework.service_registry import ServiceRegistry
from plugin.modules.mcp import _flag, parse_tool_lines
from plugin.modules.mcp.active_doc import ActiveDocumentWatcher
from plugin.modules.mcp.protocol import MCPProtocolHandler


OFFICE_DOC = "com.sun.star.document.OfficeDocument"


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


class FakeComponents:
    def __init__(self, docs):
        self._docs = docs

    def createEnumeration(self):
        return FakeEnum(self._docs)


class FakeDesktop:
    def __init__(self, docs):
        self._docs = docs

    def getComponents(self):
        return FakeComponents(self._docs)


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

    def get_default_save_dir(self):
        return "/home/u/Documents"


class WriterTool(ToolBase):
    name = "writer_only"
    description = "Writer only"
    parameters = {"type": "object", "properties": {}}
    doc_types = ["writer"]

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


class CalcTool(ToolBase):
    name = "calc_sheet"
    description = "Calc only"
    parameters = {"type": "object", "properties": {}}
    doc_types = ["calc"]

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


class UniversalTool(ToolBase):
    name = "doc_list_open"
    description = "Everywhere"
    parameters = {"type": "object", "properties": {}}
    doc_types = None

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


class MultiTypeTool(ToolBase):
    name = "multi"
    description = "Writer and Calc"
    parameters = {
        "type": "object",
        "properties": {
            "writer": {"type": "object", "properties": {}},
            "calc": {"type": "object", "properties": {}},
        },
    }
    doc_types = ["writer", "calc"]

    def execute(self, ctx, **kwargs):
        return {"status": "ok"}


def make_registry():
    reg = ToolRegistry(ServiceRegistry())
    for tool in (WriterTool(), CalcTool(), UniversalTool(), MultiTypeTool()):
        reg.register(tool)
    return reg


class FakeServices:
    def __init__(self, registry, watcher):
        self.tools = registry
        self._watcher = watcher

    def get(self, name):
        return self._watcher if name == "active_document" else None


def make_handler(watcher, open_documents=False, tool_filter=None):
    return MCPProtocolHandler(
        FakeServices(make_registry(), watcher),
        open_documents=open_documents, tool_filter=tool_filter)


def names_of(handler):
    return {t["name"] for t in handler._mcp_tools_list({})["tools"]}


def test_watcher_collects_types_of_every_open_document():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    svc = DocSvc(active=calc, docs=[writer, calc])
    seen = []
    watcher = ActiveDocumentWatcher(svc, on_types_change=seen.append)
    watcher.refresh()
    assert watcher.snapshot()["open_doc_types"] == frozenset(
        {"writer", "calc"})
    assert watcher.snapshot()["doc_type"] == "calc"


def test_watcher_notifies_only_when_the_set_changes():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    svc = DocSvc(active=writer, docs=[writer])
    seen = []
    watcher = ActiveDocumentWatcher(svc, on_types_change=seen.append)
    watcher.refresh()                     # baseline
    watcher.refresh()
    svc.docs.append(calc)
    watcher.refresh()
    svc.docs.remove(writer)
    watcher.refresh()
    assert seen == [frozenset({"writer", "calc"}), frozenset({"calc"})]


def test_open_documents_ignores_which_window_is_active():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    watcher = ActiveDocumentWatcher(DocSvc(active=calc, docs=[writer, calc]))
    watcher.refresh()
    names = names_of(make_handler(watcher, open_documents=True))
    assert {"writer_only", "calc_sheet", "doc_list_open", "multi"} <= names


def test_open_documents_only_advertises_open_document_types():
    writer = FakeDoc("writer", "w")
    watcher = ActiveDocumentWatcher(DocSvc(active=writer, docs=[writer]))
    watcher.refresh()
    names = names_of(make_handler(watcher, open_documents=True))
    assert "writer_only" in names
    assert "calc_sheet" not in names


def test_nothing_open_advertises_only_doc_independent_tools():
    watcher = ActiveDocumentWatcher(DocSvc(active=None, docs=[]))
    watcher.refresh()
    names = names_of(make_handler(watcher, open_documents=True))
    assert names == {"doc_list_open"}
    assert "writer_only" not in names and "calc_sheet" not in names


def test_custom_filter_still_narrows_the_open_documents_endpoint():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    watcher = ActiveDocumentWatcher(DocSvc(active=calc, docs=[writer, calc]))
    watcher.refresh()
    handler = make_handler(watcher, open_documents=True,
                           tool_filter={"writer_only"})
    assert names_of(handler) == {"writer_only"}


def test_wildcards_in_tool_lines_narrow_the_endpoint():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    watcher = ActiveDocumentWatcher(DocSvc(active=calc, docs=[writer, calc]))
    watcher.refresh()
    handler = make_handler(watcher, open_documents=True,
                           tool_filter={"calc_*", "doc_list_open"})
    assert names_of(handler) == {"calc_sheet", "doc_list_open"}
    assert handler._allows("calc_sheet")
    assert not handler._allows("writer_only")


def test_parse_tool_lines_and_checkbox_values():
    assert parse_tool_lines("calc_*  # family\n# comment\ndoc_list_open") \
        == {"calc_*", "doc_list_open"}
    assert _flag(True) and _flag(" true ") and _flag("1")
    assert not _flag(False) and not _flag("") and not _flag("0")


def test_default_endpoint_keeps_active_document_filtering():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    watcher = ActiveDocumentWatcher(DocSvc(active=calc, docs=[writer, calc]))
    watcher.refresh()
    names = names_of(make_handler(watcher))
    assert "calc_sheet" in names
    assert "writer_only" not in names


def test_multi_type_schema_keeps_all_blocks_only_when_needed():
    writer, calc = FakeDoc("writer", "w"), FakeDoc("calc", "c")
    watcher = ActiveDocumentWatcher(DocSvc(active=calc, docs=[writer, calc]))
    watcher.refresh()
    reg = make_registry()

    def props_for(schemas):
        return next(s for s in schemas if s["name"] == "multi")[
            "inputSchema"]["properties"]

    both = props_for(reg.get_mcp_schemas_for_types({"writer", "calc"}))
    assert "writer" in both and "calc" in both

    one = props_for(reg.get_mcp_schemas_for_types({"calc"}))
    assert "calc" in one
    assert "writer" not in one

    # No document open: only tools that need no document, never all tools.
    assert [s["name"] for s in reg.get_mcp_schemas_for_types(set())] == [
        "doc_list_open"]


def test_open_documents_instructions_explain_document_targeting():
    watcher = ActiveDocumentWatcher(DocSvc(active=None, docs=[]))
    watcher.refresh()
    result = make_handler(watcher, open_documents=True)._mcp_initialize({})
    instructions = result["instructions"]
    assert "_document" in instructions
    assert "every type of document open" in instructions
    assert "incompatible_doc_type" in instructions
    assert "THE TOOL LIST DEPENDS" not in instructions
