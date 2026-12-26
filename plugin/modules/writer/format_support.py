# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Format conversion helpers for Writer tools.

Handles exporting documents as markdown/HTML, importing formatted
content via ``insertDocumentFromURL``, format-preserving text
replacement, and text search utilities.
"""

import contextlib
import logging
import os
import re
import tempfile

log = logging.getLogger("nelson.writer")


# ---------------------------------------------------------------------------
# Format configuration
# ---------------------------------------------------------------------------

FORMAT_CONFIG = {
    "markdown": {"filter": "Markdown", "extension": ".md"},
    "html": {"filter": "HTML (StarWriter)", "extension": ".html"},
}

MAX_SEARCH_REPLACEMENTS = 200

# System temp directory (cross-platform).
TEMP_DIR = tempfile.gettempdir()


def _get_format(config_svc=None):
    """Return the configured export format (``'markdown'`` or ``'html'``).

    ``core.document_format`` in Options; ``'markdown'`` when unset or
    unknown (#2650).
    """
    if config_svc is not None:
        try:
            fmt = config_svc.get("core.document_format", caller_module=None)
            if fmt and fmt in FORMAT_CONFIG:
                return fmt
        except Exception:
            pass
    return "markdown"


def resolve_export_format(config_svc=None, requested=None):
    """The format to read a document out in: the call's, else the setting."""
    if requested in FORMAT_CONFIG:
        return requested
    return _get_format(config_svc)


# HTML is recognised by its tags; a '<' in prose ("a < b") is not a tag.
_HTML_TAG = re.compile(
    r"<(?:!doctype|/?(?:html|body|head|p|br|hr|h[1-6]|ul|ol|li|table|thead|"
    r"tbody|tr|td|th|div|span|b|i|u|s|strong|em|a|img|pre|code|blockquote|"
    r"sup|sub|font|center)\b)[^>]*>", re.IGNORECASE)

_MARKDOWN_LINE = re.compile(
    r"^(?:#{1,6}\s|\s*[-*+]\s+\S|\s*\d+[.)]\s+\S|\s*>\s|\s*\|.*\||"
    r"```|\s*[-*_]{3,}\s*$)", re.MULTILINE)
_MARKDOWN_INLINE = re.compile(
    r"\*\*[^*\n]+\*\*|__[^_\n]+__|`[^`\n]+`|\[[^\]\n]+\]\([^)\s]+\)")


def detect_content_format(content):
    """``'html'``, ``'markdown'`` or ``None`` (plain text) for *content*.

    HTML wins when both appear: a '#' or '*' inside HTML is text, while
    tags inside Markdown are rare and LibreOffice's Markdown import would
    show them literally anyway.
    """
    if not isinstance(content, str) or not content.strip():
        return None
    if _HTML_TAG.search(content):
        return "html"
    if _MARKDOWN_LINE.search(content) or _MARKDOWN_INLINE.search(content):
        return "markdown"
    return None


def resolve_import_format(content, requested=None):
    """The filter to import *content* with: the call's format if given,
    else what the content looks like. Plain text keeps the HTML path, which
    turns blank lines into paragraphs (#2635: never the global setting)."""
    if requested in FORMAT_CONFIG:
        return requested
    return detect_content_format(content) or "html"


# ---------------------------------------------------------------------------
# UNO helpers (import inside functions to avoid import-time dependency)
# ---------------------------------------------------------------------------

def _file_url(path):
    """Return a ``file://`` URL for *path*."""
    import urllib.parse
    import urllib.request
    return urllib.parse.urljoin(
        "file:", urllib.request.pathname2url(os.path.abspath(path))
    )


def _create_property_value(name, value):
    """Create a ``com.sun.star.beans.PropertyValue``."""
    import uno
    p = uno.createUnoStruct("com.sun.star.beans.PropertyValue")
    p.Name = name
    p.Value = value
    return p


@contextlib.contextmanager
def _with_temp_buffer(content=None, fmt="html"):
    """Context manager that yields ``(path, file_url)`` for a temp file
    with the extension of *fmt*.

    If *content* is not ``None`` it is written to the file.
    The file is deleted on exit.
    """
    ext = FORMAT_CONFIG.get(fmt, FORMAT_CONFIG["html"])["extension"]
    fd, path = tempfile.mkstemp(suffix=ext, dir=TEMP_DIR)
    try:
        if content is not None:
            if isinstance(content, list):
                content = "\n".join(str(x) for x in content)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(content)
        else:
            os.close(fd)
        yield (path, _file_url(path))
    finally:
        try:
            os.unlink(path)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# HTML helpers
# ---------------------------------------------------------------------------

def _strip_html_boilerplate(html_string):
    """Extract content between ``<body>`` tags if present."""
    if not html_string or not isinstance(html_string, str):
        return html_string
    match = re.search(
        r"<body[^>]*>(.*?)</body>", html_string, re.DOTALL | re.IGNORECASE
    )
    if match:
        return match.group(1).strip()
    return html_string


def _wrap_html_fragment(html_content):
    """Wrap an HTML fragment in a full document structure for LO's filter."""
    if not html_content or not isinstance(html_content, str):
        return html_content
    has_html = "<html" in html_content.lower() and "</html>" in html_content.lower()
    has_body = "<body" in html_content.lower() and "</body>" in html_content.lower()
    if has_html and has_body:
        return html_content
    return (
        "<!DOCTYPE html>\n<html>\n<head>\n"
        '<meta charset="UTF-8">\n</head>\n<body>\n'
        "%s\n</body>\n</html>" % html_content
    )


def _ensure_html_linebreaks(content):
    """Convert newlines to ``<br>``/``<p>`` when content is plain text
    and the active format is HTML, so LO's filter preserves them.
    """
    if not isinstance(content, str) or not content:
        return content
    import html as html_mod

    unescaped = html_mod.unescape(content)
    html_tags = [
        "<p>", "<br>", "</h1>", "</h2>", "</h3>",
        "</ul>", "</li>", "</div>", "<html>",
    ]
    has_html = any(tag in unescaped.lower() for tag in html_tags)
    if has_html:
        return _wrap_html_fragment(unescaped)

    content = re.sub(r"\n{3,}", "\n\n", content)
    paras = content.split("\n\n")
    out = []
    for p in paras:
        if not p.strip():
            continue
        p_html = p.replace("\n", "<br>\n")
        out.append("<p>%s</p>" % p_html)
    return _wrap_html_fragment("\n".join(out))


# ---------------------------------------------------------------------------
# Document -> content
# ---------------------------------------------------------------------------

# com.sun.star.text.ControlCharacter.PARAGRAPH_BREAK
_PARAGRAPH_BREAK = 0


def document_to_content(model, ctx, services, max_chars=None,
                        scope="full", range_start=None, range_end=None,
                        fmt=None):
    """Export a Writer document (or part of it) as markdown/HTML.

    Args:
        model: UNO document model.
        ctx: UNO component context.
        services: ServiceRegistry.
        max_chars: Truncate result to this length.
        scope: ``'full'``, ``'selection'``, or ``'range'``.
        range_start: Character offset start (for scope ``'range'``).
        range_end: Character offset end (for scope ``'range'``).

    Returns:
        Content string.
    """
    config_svc = services.get("config") if services else None
    fmt = resolve_export_format(config_svc, fmt)

    if scope == "selection":
        from plugin.modules.writer.ops import get_selection_range
        start, end = get_selection_range(model)
        return _finish(_export_copy(model, ctx, fmt, start, end) or "",
                       fmt, max_chars)

    if scope == "range":
        from plugin.modules.writer import ops as _writer_ops
        start = int(range_start) if range_start is not None else 0
        end = int(range_end) if range_end is not None else 0
        # Same coordinates as the mutating range path: refuse instead of
        # clamping, so a read cannot silently return different text than
        # the offsets asked for. Cross-cell ranges are refused downstream
        # in _export_copy (InvalidRangeError propagates).
        _writer_ops.validate_range_offsets(
            start, end, _writer_ops._doc_length(model))
        if _writer_ops.get_text_cursor_at_range(model, start, end) is None:
            raise _writer_ops.InvalidRangeError(
                "offset_mapping_failed",
                "Could not safely map the requested document range.")
        return _finish(_export_copy(model, ctx, fmt, start, end) or "",
                       fmt, max_chars)

    # scope == "full"
    try:
        filter_name = FORMAT_CONFIG[fmt]["filter"]
        content = None
        from plugin.modules.writer import equations
        if equations.math_objects(model):
            content = _export_copy(model, ctx, fmt)
        if content is None:
            with _with_temp_buffer(None, fmt) as (path, file_url):
                props = (_create_property_value("FilterName", filter_name),)
                model.storeToURL(file_url, props)
                with open(path, "r", encoding="utf-8",
                          errors="replace") as f:
                    content = f.read()
        return _finish(content, fmt, max_chars)
    except Exception as exc:
        log.debug("document_to_content (full) failed: %s", exc)
        return ""


def _finish(content, fmt, max_chars):
    if fmt == "html":
        content = _strip_html_boilerplate(content)
    if max_chars and len(content) > max_chars:
        content = content[:max_chars] + "\n\n[... truncated ...]"
    return content


def _export_copy(model, ctx, fmt, start=None, end=None):
    """Export a hidden copy of *model*, cut to ``[start, end)`` if given.

    Two things the filters cannot do on the document itself:

    - a part of it: the copy is cut to the range, offsets as text_find
      gives them, so formatting, tables and tracked changes come out as in
      a full export. This replaced a rebuild from paragraph strings, which
      lost all of that (GitHub #49);
    - equations as text: the Markdown and HTML filters write an equation as
      its picture, base64 inside the text. In the copy each one becomes a
      plain-letter token, which no filter escapes, and the tokens become
      [equation: <StarMath>] afterwards.

    Returns None when the export failed.
    """
    import html as html_mod
    from plugin.modules.writer import equations
    from plugin.modules.writer import ops as _writer_ops
    get_text_cursor_at_range = _writer_ops.get_text_cursor_at_range

    copy = None
    odt_fd, odt_path = tempfile.mkstemp(suffix=".odt", dir=TEMP_DIR)
    os.close(odt_fd)
    try:
        model.storeToURL(_file_url(odt_path), (
            _create_property_value("FilterName", "writer8"),))
        desktop = ctx.getServiceManager().createInstanceWithContext(
            "com.sun.star.frame.Desktop", ctx)
        copy = desktop.loadComponentFromURL(
            _file_url(odt_path), "_blank", 0,
            (_create_property_value("Hidden", True),))
        # The copy inherits change recording: cuts and tokens would come
        # out as tracked deletions and insertions.
        try:
            copy.setPropertyValue("RecordChanges", False)
        except Exception:
            pass
        if start is not None:
            if end is None or end <= start:
                return ""
            text = copy.getText()
            kept = get_text_cursor_at_range(copy, start, end)
            if kept is None:
                raise _writer_ops.InvalidRangeError(
                    "offset_mapping_failed",
                    "Could not safely map the requested document range.")
            owner = kept.getText()
            if owner == text:
                tail = text.createTextCursorByRange(kept.getEnd())
                tail.gotoEnd(True)
                tail.setString("")
                head = text.createTextCursorByRange(kept.getStart())
                head.gotoStart(True)
                head.setString("")
            else:
                # A range inside a cell: the body cursors cannot cross
                # XText objects. Clear everything else in the copy, then cut
                # the prefix and suffix inside the target cell itself.
                for table in copy.getTextTables():
                    for name in table.getCellNames():
                        cell = table.getCellByName(name)
                        if cell.getText() != owner:
                            cell.setString("")
                enum = text.createEnumeration()
                while enum.hasMoreElements():
                    el = enum.nextElement()
                    if not el.supportsService("com.sun.star.text.TextTable"):
                        el.setString("")
                tail = owner.createTextCursorByRange(kept.getEnd())
                tail.gotoEnd(True)
                tail.setString("")
                head = owner.createTextCursorByRange(kept.getStart())
                head.gotoStart(True)
                head.setString("")
        markers = {}
        for i, obj in enumerate(equations.math_objects(copy).values()):
            token = "NelsonEquation%05dMarker" % i
            markers[token] = "[equation: %s]" % equations.source(obj)
            anchor = obj.getAnchor()
            anchor.getText().insertString(anchor.getStart(), token, False)
            anchor.getText().removeTextContent(obj)
        with _with_temp_buffer(None, fmt) as (path, file_url):
            copy.storeToURL(file_url, (_create_property_value(
                "FilterName", FORMAT_CONFIG[fmt]["filter"]),))
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        for token, marker in markers.items():
            if fmt == "html":
                marker = html_mod.escape(marker, quote=False)
            content = content.replace(token, marker)
        return content
    except _writer_ops.InvalidRangeError:
        # A refused user range must surface as an error, not as an
        # empty-but-ok export of some other span.
        raise
    except Exception as exc:
        log.debug("export of a copy failed: %s", exc)
        return None
    finally:
        if copy is not None:
            try:
                copy.close(True)
            except Exception:
                pass
        try:
            os.unlink(odt_path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Content -> Document
# ---------------------------------------------------------------------------

def insert_content_at_position(model, ctx, content, position,
                               config_svc=None, fmt=None):
    """Insert formatted content at *position* (``'beginning'``,
    ``'end'``, or ``'selection'``) using ``insertDocumentFromURL``.
    """
    fmt = resolve_import_format(content, fmt)
    if fmt == "html":
        import html as html_mod
        content = html_mod.unescape(content)
        content = _ensure_html_linebreaks(content)

    with _with_temp_buffer(content, fmt) as (_path, file_url):
        text = model.getText()
        cursor = text.createTextCursor()

        if position == "beginning":
            cursor.gotoStart(False)
        elif position == "end":
            cursor.gotoEnd(False)
        elif position == "selection":
            # Insert through a cursor in the selection's own text: a
            # body cursor cannot gotoRange() into a table cell, and
            # the old fallback (delete the selection, then gotoEnd)
            # silently inserted at the document end instead. The
            # insertion cursor is created before anything is deleted,
            # so a resolution failure errors before any mutation.
            controller = model.getCurrentController()
            sel = controller.getSelection()
            if sel and sel.getCount() > 0:
                rng = sel.getByIndex(0)
                cursor = rng.getText().createTextCursorByRange(rng.getStart())
                rng.setString("")
            else:
                vc = controller.getViewCursor()
                cursor = vc.getText().createTextCursorByRange(vc.getStart())
        else:
            raise ValueError("Unknown position: %s" % position)

        filter_name = FORMAT_CONFIG[fmt]["filter"]
        filter_props = (_create_property_value("FilterName", filter_name),)
        cursor.insertDocumentFromURL(file_url, filter_props)


def replace_full_document(model, ctx, content, config_svc=None, fmt=None):
    """Clear the document and insert *content*."""
    fmt = resolve_import_format(content, fmt)
    if fmt == "html":
        import html as html_mod
        content = html_mod.unescape(content)
        content = _ensure_html_linebreaks(content)

    with _with_temp_buffer(content, fmt) as (_path, file_url):
        text = model.getText()
        cursor = text.createTextCursor()
        cursor.gotoStart(False)
        cursor.gotoEnd(True)
        cursor.setString("")
        cursor.gotoStart(False)
        filter_name = FORMAT_CONFIG[fmt]["filter"]
        filter_props = (_create_property_value("FilterName", filter_name),)
        cursor.insertDocumentFromURL(file_url, filter_props)


def apply_content_at_range(model, ctx, content, start, end,
                           config_svc=None, fmt=None, cursor=None):
    """Replace character range ``[start, end)`` with rendered *content*."""
    if cursor is None:
        from plugin.modules.writer import ops as _writer_ops

        cursor = _writer_ops.get_text_cursor_at_range(model, start, end)
    if cursor is None:
        raise _writer_ops.InvalidRangeError(
            "offset_mapping_failed",
            "Could not safely map the requested document range (%d, %d)."
            % (start, end),
        )

    fmt = resolve_import_format(content, fmt)
    if fmt == "html":
        import html as html_mod
        content = html_mod.unescape(content)
        content = _ensure_html_linebreaks(content)

    with _with_temp_buffer(content, fmt) as (_path, file_url):
        cursor.setString("")
        filter_name = FORMAT_CONFIG[fmt]["filter"]
        filter_props = (_create_property_value("FilterName", filter_name),)
        cursor.insertDocumentFromURL(file_url, filter_props)


def apply_content_at_search(model, ctx, content, search,
                            all_matches=False, case_sensitive=True,
                            config_svc=None, fmt=None):
    """Find *search* in the document and replace with rendered *content*.

    Returns ``(replacement_count, truncated)``.
    """
    fmt = resolve_import_format(content, fmt)
    prepared = content
    if fmt == "html":
        import html as html_mod
        prepared = html_mod.unescape(content)
        prepared = _ensure_html_linebreaks(prepared)

    with _with_temp_buffer(prepared, fmt) as (_path, file_url):
        filter_name = FORMAT_CONFIG[fmt]["filter"]
        filter_props = (_create_property_value("FilterName", filter_name),)

        limit = MAX_SEARCH_REPLACEMENTS + 1 if all_matches else 1
        matches = find_text_ranges(
            model, ctx, search, limit=limit, case_sensitive=case_sensitive,
            skip_deleted=True)
        truncated = all_matches and len(matches) > MAX_SEARCH_REPLACEMENTS
        matches = matches[:MAX_SEARCH_REPLACEMENTS]
        from plugin.modules.writer import ops
        count = 0
        for match in reversed(matches):
            cursor = ops.get_text_cursor_at_range(
                model, match["start"], match["end"])
            if cursor is None:
                raise ValueError(
                    "Could not create cursor for match range "
                    "(%d, %d)" % (match["start"], match["end"]))
            cursor.setString("")
            cursor.insertDocumentFromURL(file_url, filter_props)
            count += 1
        return count, truncated


# ---------------------------------------------------------------------------
# Text search
# ---------------------------------------------------------------------------

def find_text_ranges(model, ctx, search, start=0, limit=None,
                     case_sensitive=True, skip_deleted=False):
    """Find occurrences of *search*, returning a list of
    ``{"start": int, "end": int, "text": str}`` dicts.

    A nonzero *start* is placed by measuring, not by goRight(): goRight
    counts a paragraph break differently from a cursor's getString(), so
    searching from a text_find offset used to skip the match at that very
    offset.

    Offsets are document-wide, including for matches inside table cells.
    A cell offset used to be measured from the cell's own XText, so it could
    not be handed to text_get_range/text_apply_range. The layout is built
    once per search and reused for every match.

    With *skip_deleted*, matches wholly inside a tracked deletion are left
    out (used by replace-all): that text no longer reads as part of the
    document. *limit* then counts only the matches returned, so a deleted
    match never consumes one of the 200 replacement slots.
    """
    if not search:
        return []
    from plugin.modules.writer import ops

    try:
        sd = model.createSearchDescriptor()
        sd.SearchString = search
        sd.SearchRegularExpression = False
        sd.SearchCaseSensitive = case_sensitive

        text = model.getText()
        layout = ops.body_offsets(text)
        if not any(not entry[1] for entry in layout):
            from plugin.modules.writer import tracked_text
            deleted = tracked_text.deletions(model)
            return _find_table_only_ranges(
                layout, search, start, limit, case_sensitive, deleted,
                skip_deleted=skip_deleted)
        if start > 0:
            point = ops.position_at(text, layout, start)
            cursor = point.getText().createTextCursorByRange(point)
        else:
            cursor = text.createTextCursor()
            cursor.gotoStart(False)

        # Searching finds tracked deletions too; flag those matches, as the
        # text no longer reads that way (GitHub #48).
        from plugin.modules.writer import tracked_text
        deleted = tracked_text.deletions(model)

        matches = []
        found = model.findNext(cursor, sd)
        while found:
            in_deletion = (tracked_text.in_deletion(found, deleted)
                           if deleted else False)
            if not (skip_deleted and in_deletion is not False):
                m_start = ops.body_offset(text, found.getStart(), layout)
                matched_text = found.getString()
                m_end = m_start + len(matched_text)
                match = {"start": m_start, "end": m_end,
                         "text": matched_text}
                table, cell = ops.table_cell_of(found)
                if table is not None and cell is not None:
                    local = ops._measure(found.getText(), found.getStart())
                    match.update({
                        "in_table": True,
                        "table": table.getName(),
                        "cell": cell.getPropertyValue("CellName"),
                        "cell_start": local,
                        "cell_end": local + len(matched_text),
                    })
                if in_deletion:
                    match["in_deletion"] = True
                matches.append(match)
                if limit and len(matches) >= limit:
                    break
            found = model.findNext(found, sd)
        return matches
    except ops.InvalidRangeError:
        raise
    except Exception as exc:
        log.debug("find_text_ranges failed: %s", exc)
        return []


def _find_table_only_ranges(layout, search, start, limit, case_sensitive,
                            deleted, skip_deleted=False):
    """Search cell paragraphs when a Writer document has no body paragraphs."""
    from plugin.modules.writer import ops, tracked_text

    if not search:
        return []
    for element, is_table, _begin, _end, spans in layout:
        if is_table:
            ops.require_mapped_table_spans(element, spans)
    flags = 0 if case_sensitive else re.IGNORECASE
    pattern = re.compile(re.escape(search), flags)
    matches = []

    def scan_cell(span):
        if limit and len(matches) >= limit:
            return
        cell = span["cell"]
        cell_text = cell.getText()
        local = 0
        enum = cell_text.createEnumeration()
        while enum.hasMoreElements():
            element = enum.nextElement()
            if ops._is_table(element):
                nested_spans = ops._cell_spans(
                    element, span["start"] + local, width=span["width"])
                ops.require_mapped_table_spans(element, nested_spans)
                for nested in nested_spans:
                    scan_cell(nested)
                    if limit and len(matches) >= limit:
                        return
                local += sum(
                    nested["end"] - nested["start"] + 1
                    for nested in nested_spans)
                continue

            paragraph_text = element.getString()
            for hit in pattern.finditer(paragraph_text):
                match_start = span["start"] + local + hit.start()
                if match_start < start:
                    continue
                first = ops._inside(
                    cell_text, element, hit.start(), at_end=False)
                last = ops._inside(
                    cell_text, element, hit.end(), at_end=True)
                cursor = cell_text.createTextCursorByRange(first)
                cursor.gotoRange(last, True)
                match = {
                    "start": match_start,
                    "end": match_start + len(hit.group()),
                    "text": hit.group(),
                }
                table, target_cell = ops.table_cell_of(cursor)
                if table is not None and target_cell is not None:
                    cell_start = local + hit.start()
                    match.update({
                        "in_table": True,
                        "table": table.getName(),
                        "cell": target_cell.getPropertyValue("CellName"),
                        "cell_start": cell_start,
                        "cell_end": cell_start + len(hit.group()),
                    })
                in_deletion = (tracked_text.in_deletion(cursor, deleted)
                               if deleted else False)
                if skip_deleted and in_deletion is not False:
                    continue
                if in_deletion:
                    match["in_deletion"] = True
                matches.append(match)
                if limit and len(matches) >= limit:
                    return
            local += len(paragraph_text) + span["width"]

    for element, is_table, _begin, _end, spans in layout:
        if not is_table:
            continue
        for span in spans or []:
            scan_cell(span)
            if limit and len(matches) >= limit:
                return matches
    return matches


# ---------------------------------------------------------------------------
# Markup detection & format-preserving replacement
# ---------------------------------------------------------------------------

def content_has_markup(content):
    """Return ``True`` if *content* appears to contain Markdown or HTML."""
    return detect_content_format(content) is not None


def replace_preserving_format(model, target_range, new_text, ctx=None):
    """Replace text in *target_range* with *new_text* character by
    character, preserving per-character formatting (bold, italic,
    font, color, etc.).

    Each single-character ``setString()`` inherits ALL character
    properties from the character it replaces.

    Three cases take a plain replace instead (the new text takes the format
    of the first character):

    - change recording is on: a deleted character stays in the text, so a
      character-by-character pass shifts on every one and garbles the
      result ("closes" -> "ends" read "Deltandses"); one deletion and one
      insertion is also what a reviewer wants to see;
    - the range holds an object (an equation): it has no character in the
      string, so the two would not line up;
    - the range contains a paragraph/cell break: the cursor string counts
      it as two characters but goRight steps over it in one, so the pass
      drifts off old_text's indexes (see the check below).

    Positions are taken from the range itself. They used to come from
    goRight() from the top of the body, which drifted past equations and
    was wrong for a range in a table cell.
    """
    text = target_range.getText()
    old_text = target_range.getString()
    old_len = len(old_text)
    new_len = len(new_text)

    if old_text == new_text:
        return
    if old_len == 0 and new_len == 0:
        return
    if old_len == 0:
        cursor = text.createTextCursorByRange(target_range.getStart())
        text.insertString(cursor, new_text, False)
        return

    probe = text.createTextCursorByRange(target_range.getStart())
    probe.goRight(old_len, True)
    # A range containing a paragraph/cell break cannot go char-by-char:
    # the cursor string counts the break as two characters ("\r\n") but
    # goRight steps over it in one, so the main cursor drifts behind
    # old_text's indexes. The equality shortcut below then retains
    # whatever character the drifted cursor happens to sit on (observed:
    # a full-document replace kept CELLTWO's "t" where the new text and
    # old_text both had "E"). Plain replacement stays correct there;
    # single-line ranges are unaffected.
    if (_recording(model) or probe.getString() != old_text
            or "\r" in old_text):
        cursor = text.createTextCursorByRange(target_range)
        cursor.setString("")
        if new_text:
            text.insertString(cursor, new_text, False)
        return

    overlap = min(old_len, new_len)

    # Optional toolkit for UI responsiveness.
    toolkit = None
    if ctx:
        try:
            toolkit = ctx.getServiceManager().createInstanceWithContext(
                "com.sun.star.awt.Toolkit", ctx
            )
        except Exception:
            pass

    main_cursor = text.createTextCursorByRange(target_range.getStart())

    for i in range(overlap):
        if i > 0 and i % 500 == 0 and toolkit:
            try:
                toolkit.processEvents()
            except Exception:
                toolkit = None

        if new_text[i] == old_text[i]:
            main_cursor.goRight(1, False)
            continue

        ins = text.createTextCursorByRange(main_cursor)
        ins.goRight(1, False)
        text.insertString(ins, new_text[i], False)

        deleter = text.createTextCursorByRange(main_cursor)
        deleter.goRight(1, True)
        deleter.setString("")

        main_cursor.goRight(1, False)

    # main_cursor now sits after the first *overlap* characters.
    if new_len > old_len:
        text.insertString(main_cursor, new_text[old_len:], False)
    elif old_len > new_len:
        leftover = text.createTextCursorByRange(main_cursor)
        leftover.goRight(old_len - new_len, True)
        leftover.setString("")


def _recording(model):
    try:
        return bool(model.getPropertyValue("RecordChanges"))
    except Exception:
        return False
