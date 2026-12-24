# Copyright 2026 Tekno125
# SPDX-License-Identifier: Apache-2.0

"""Tools that do not touch the document must say is_mutation=False.

Without the flag, detects_mutation falls back to the name prefix,
which a domain_verb name never matches -- so reads and gallery/index
tools were classified as writes: undo context, burned action id and
cache invalidation on whatever document happened to be active.
"""

from plugin.modules.documents.tools.get_doc import GetDocInfo
from plugin.modules.documents.tools.list_docs import ListDocs
from plugin.modules.documents.tools.providers import ListDocProviders
from plugin.modules.documents.tools.search_docs import SearchDocs
from plugin.modules.documents_folder.tools.rescan import RescanDocFolder
from plugin.modules.images.tools.providers import ListProviders
from plugin.modules.images_folder.tools.rescan import RescanImageFolder
from plugin.modules.writer.tools.images_doc import (
    DownloadImage,
    InsertImage,
    ListImages,
)


def test_documentless_reads_and_rescans_are_not_mutations():
    for cls in (GetDocInfo, ListDocs, SearchDocs, ListDocProviders,
                ListProviders, RescanDocFolder, RescanImageFolder,
                DownloadImage, ListImages):
        assert cls().detects_mutation() is False, cls.__name__


def test_real_writes_stay_mutations():
    assert InsertImage().detects_mutation() is True
