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


def test_not_a_paragraph_helper_distinguishes_paragraphs_from_tables():
    assert DocumentService.not_a_paragraph(_Para(), 0) is None
    refused = DocumentService.not_a_paragraph(_Table(), 1)
    assert refused["code"] == "not_a_paragraph"
    assert refused["status"] == "error"
    assert refused["retryable"] is False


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
