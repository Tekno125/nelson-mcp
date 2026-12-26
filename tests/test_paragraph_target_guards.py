# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Paragraph-target guards: negative indexes and table body slots."""

import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

# The tools import a UNO constant at module-execution time; unit tests do not
# have pyuno, so provide the one constant they need.
for _name in ("com", "com.sun", "com.sun.star", "com.sun.star.text"):
    sys.modules.setdefault(_name, ModuleType(_name))
_cc = sys.modules.setdefault(
    "com.sun.star.text.ControlCharacter",
    ModuleType("com.sun.star.text.ControlCharacter"))
if not hasattr(_cc, "PARAGRAPH_BREAK"):
    _cc.PARAGRAPH_BREAK = 0

from plugin.modules.core.services import document as document_module
from plugin.modules.core.services.document import DocumentService
from plugin.modules.writer.tools import content


class _Para:
    def supportsService(self, name):
        return name == "com.sun.star.text.Paragraph"


class _Table:
    def supportsService(self, name):
        return False


class _FakeDocSvc:
    def __init__(self, target):
        self.target = target

    def get_paragraph_ranges(self, doc):
        return [self.target]

    def find_paragraph_element(self, doc, index):
        if index is None or index < 0:
            return None, 1
        return self.target, 1

    def not_a_paragraph(self, element, index):
        return DocumentService.not_a_paragraph(element, index)


class _Ctx:
    def __init__(self, target):
        self.doc = SimpleNamespace()
        self.services = SimpleNamespace(document=_FakeDocSvc(target))


def test_negative_index_never_indexes_from_the_end():
    svc = DocumentService.__new__(DocumentService)
    paras = ["first", "last"]
    with patch.object(svc, "get_paragraph_ranges", return_value=paras), \
            patch.object(document_module.DocumentCache, "get",
                         return_value=SimpleNamespace(para_ranges=None)):
        assert svc.find_paragraph_element(object(), -1) == (None, 2)
        assert svc.find_paragraph_element(object(), -2) == (None, 2)
        assert svc.find_paragraph_element(object(), None) == (None, 2)
        assert svc.find_paragraph_element(object(), 1) == ("last", 2)


def test_content_locator_takes_precedence_over_paragraph_index():
    class Svc:
        def resolve_locator(self, _doc, locator):
            assert locator == "bookmark:chosen"
            return {"para_index": 7}

    ctx = SimpleNamespace(
        doc=object(),
        services=SimpleNamespace(document=Svc()))
    assert content._resolve_para_index(
        ctx, {"locator": "bookmark:chosen", "paragraph_index": 2}) == 7


def test_not_a_paragraph_helper_distinguishes_paragraphs_from_tables():
    assert DocumentService.not_a_paragraph(_Para(), 0) is None
    refused = DocumentService.not_a_paragraph(_Table(), 1)
    assert refused["code"] == "not_a_paragraph"
    assert refused["status"] == "error"
    assert refused["retryable"] is False


class _Enum:
    def __init__(self, items):
        self.items = list(items)

    def hasMoreElements(self):
        return bool(self.items)

    def nextElement(self):
        return self.items.pop(0)


class _FakeText:
    def __init__(self, elements):
        self.elements = elements

    def createEnumeration(self):
        return _Enum(self.elements)

    def createTextCursorByRange(self, _range):
        raise AssertionError("a refused slot must not reach a cursor")


class _FakeDoc:
    def __init__(self, elements):
        self.text = _FakeText(elements)

    def getText(self):
        return self.text


def _enum_ctx(elements):
    return SimpleNamespace(
        doc=_FakeDoc(elements),
        services=SimpleNamespace(
            document=_FakeDocSvc(elements[0] if elements else None)))


def test_delete_and_duplicate_refuse_a_table_slot_without_mutating():
    ctx = _enum_ctx([_Para(), _Table()])
    deleted = content.DeleteParagraph().execute(ctx, paragraph_index=1)
    assert deleted["code"] == "not_a_paragraph"
    assert deleted["retryable"] is False

    # Duplicate spanning into the table refuses the whole call before
    # inserting anything (the cursor fake would raise otherwise).
    ctx = _enum_ctx([_Para(), _Table()])
    duplicated = content.DuplicateParagraph().execute(
        ctx, paragraph_index=0, count=2)
    assert duplicated["code"] == "not_a_paragraph"
    assert duplicated["retryable"] is False


class _TreeSvc:
    def build_heading_tree(self, _doc):
        return {}

    def _find_node_by_para_index(self, _tree, _index):
        return {"text": "Head"}

    def _count_all_children(self, _node):
        return 1  # total block size 2: the heading plus one element


def test_clone_heading_block_refuses_a_table_before_inserting_anything():
    # A table inside the block used to fail mid-loop on getString()
    # after the heading and first body paragraph were already cloned.
    elements = [_Para(), _Table()]
    ctx = SimpleNamespace(
        doc=_FakeDoc(elements),
        services=SimpleNamespace(
            document=_FakeDocSvc(elements[0]),
            get=lambda _name: _TreeSvc()))
    result = content.CloneHeadingBlock().execute(ctx, paragraph_index=0)
    assert result["status"] == "error"
    assert result["code"] == "not_a_paragraph"
    assert "nothing was cloned" in result["message"]


def test_text_read_refuses_negative_start_and_count():
    ctx = _Ctx(_Para())
    bad_start = content.ReadParagraphs().execute(ctx, start_index=-1)
    assert bad_start["status"] == "error"
    assert "start_index" in bad_start["message"]
    bad_count = content.ReadParagraphs().execute(ctx, count=-2)
    assert bad_count["status"] == "error"
    assert "count" in bad_count["message"]


def test_paragraph_tools_refuse_a_table_slot_without_mutating():
    ctx = _Ctx(_Table())
    tools = (
        (content.SetParagraphText(), {"text": "HACK"}),
        (content.SetParagraphStyle(), {"style": "Heading 1"}),
        (content.InsertParagraphsBatch(),
         {"paragraphs": [{"text": "HACK"}]}),
        (content.InsertAtParagraph(), {"text": "HACK"}),
    )
    for tool, kwargs in tools:
        result = tool.execute(ctx, paragraph_index=0, **kwargs)
        assert result["status"] == "error"
        assert result["code"] == "not_a_paragraph"
        assert result["retryable"] is False
