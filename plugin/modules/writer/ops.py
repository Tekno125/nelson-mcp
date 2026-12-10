# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Writer helper operations used by tools.

Low-level UNO helpers for paragraph navigation, selection ranges,
and text cursor manipulation. Tools delegate here rather than
duplicating UNO details.
"""

import logging

log = logging.getLogger("nelson.writer")


def find_paragraph_for_range(anchor, para_ranges, text_obj):
    """Return the 0-based paragraph index that contains *anchor*.

    Iterates *para_ranges* and uses ``compareRegionStarts`` on
    *text_obj* to locate the paragraph whose start/end brackets
    the anchor's start position.

    Returns 0 if no match is found.
    """
    try:
        match_start = anchor.getStart()
        for i, para in enumerate(para_ranges):
            try:
                cmp_start = text_obj.compareRegionStarts(
                    match_start, para.getStart()
                )
                cmp_end = text_obj.compareRegionStarts(
                    match_start, para.getEnd()
                )
                if cmp_start <= 0 and cmp_end >= 0:
                    return i
            except Exception:
                continue
    except Exception:
        log.debug("find_paragraph_for_range: failed", exc_info=True)
    return 0


def get_selection_range(model):
    """Return ``(start_offset, end_offset)`` character positions of the
    current selection (or cursor insertion point).

    Returns ``(0, 0)`` on error or when no text range is available.
    """
    try:
        sel = model.getCurrentController().getSelection()
        if not sel or sel.getCount() == 0:
            rng = model.getCurrentController().getViewCursor()
        else:
            rng = sel.getByIndex(0)

        if not rng or not hasattr(rng, "getStart") or not hasattr(rng, "getEnd"):
            return (0, 0)

        text = model.getText()
        cursor = text.createTextCursor()
        cursor.gotoStart(False)
        cursor.gotoRange(rng.getStart(), True)
        start_offset = len(cursor.getString())

        cursor.gotoStart(False)
        cursor.gotoRange(rng.getEnd(), True)
        end_offset = len(cursor.getString())

        return (start_offset, end_offset)
    except Exception:
        log.debug("get_selection_range: failed", exc_info=True)
        return (0, 0)


# goRight(nCount, bExpand) takes a short; max 32767 per call.
_GO_RIGHT_CHUNK = 8192


def get_text_cursor_at_range(model, start, end):
    """Create a text cursor that selects the character range ``[start, end)``.

    Offsets are the ones text_find and the selection report: the length of
    the body text before a point, as getString() counts it. That count
    includes table cells and tracked deletions but not equations and other
    objects anchored as characters, while goRight() steps over those too:
    moving goRight(start) from the top drifted one character per object,
    which is the "range coordinate mismatch" of docs/known-issues.md.
    The positions are found by measuring instead; see position_at.

    Both ends may land inside a table cell; a cursor cannot cross XText
    objects, so such a range stays in the cell that contains it. A range
    whose ends are in different texts falls back to the old behaviour of
    keeping the whole table.

    Returns ``None`` on error or invalid range.
    """
    try:
        doc_len = _doc_length(model)
        start = max(0, min(start, doc_len))
        end = max(0, min(end, doc_len))
        if start > end:
            start, end = end, start
        text = model.getText()
        layout = body_offsets(text)
        first = position_at(text, layout, start)
        last = position_at(text, layout, end, at_end=True)
        if first.getText() != last.getText():
            first = position_at(text, layout, start, allow_cells=False)
            last = position_at(text, layout, end, at_end=True,
                               allow_cells=False)
        cursor = first.getText().createTextCursorByRange(first)
        cursor.gotoRange(last, True)
        return cursor
    except Exception:
        log.debug("get_text_cursor_at_range: failed", exc_info=True)
        return None


def body_offsets(text):
    """[(element, is_table, start, end, extra)] for the body.

    A paragraph spans its getString() and is followed by the two characters
    that a text cursor's getString() reports for a paragraph break. A
    table's span is measured: the offset of the paragraph after it, minus
    one so the table's inclusive end does not overlap that paragraph. The
    extra field is the local start for a paragraph, or the cell spans for a
    table. Cell spans make offsets inside a table addressable instead of
    snapping to the table's edge.
    """
    layout = []
    enum = text.createEnumeration()
    offset = 0
    after_table = False
    while enum.hasMoreElements():
        el = enum.nextElement()
        if _is_table(el):
            layout.append([el, True, offset, None, None])
            after_table = True
            continue
        if after_table:
            offset = _measure(text, el.getStart())
            entry = layout[-1]
            entry[3] = max(entry[2], offset - 1)
            entry[4] = _cell_spans(entry[0], entry[2], entry[3])
            after_table = False
        end = offset + len(el.getString())
        layout.append([el, False, offset, end, offset])
        # A cursor's getString() reports a paragraph break as two characters
        # (\r\n), which is also how text_find and document_length count it.
        offset = end + 2
    if after_table:
        entry = layout[-1]
        entry[3] = entry[2]
        entry[4] = _cell_spans(entry[0], entry[2], entry[2])
    return layout


def _is_table(element):
    try:
        return element.supportsService("com.sun.star.text.TextTable")
    except Exception:
        return False


def _element_count(element):
    """Characters a body cursor counts for one body element."""
    if _is_table(element):
        try:
            return sum(_cell_count(element.getCellByName(name))
                       for name in element.getCellNames())
        except Exception:
            return 0
    try:
        return len(element.getString()) + 2
    except Exception:
        return 0


def _cell_count(cell):
    """Characters a body cursor counts while reading a whole cell."""
    try:
        enum = cell.createEnumeration()
    except Exception:
        return 0
    total = 0
    while enum.hasMoreElements():
        total += _element_count(enum.nextElement())
    return total


def _cell_spans(table, start, end=None):
    """[{'name', 'cell', 'table', 'start', 'end', 'nested'}] in cell order.

    *nested* holds the span lists of any tables inside each cell, so a match
    in a nested table can be mapped back to a document-wide offset too.
    """
    spans = []
    offset = start
    try:
        names = list(table.getCellNames())
    except Exception:
        names = []
    for name in names:
        try:
            cell = table.getCellByName(name)
        except Exception:
            continue
        nested, count = _cell_layout(cell, offset)
        spans.append({"name": name, "cell": cell, "table": table,
                      "start": offset, "end": offset + count - 1,
                      "nested": nested})
        offset += count
    if spans and end is not None:
        spans[-1]["end"] = max(spans[-1]["start"], end)
    return spans


def _cell_layout(cell, start):
    """([nested span lists], character count) for one cell."""
    nested = []
    offset = start
    try:
        enum = cell.createEnumeration()
    except Exception:
        return nested, 0
    while enum.hasMoreElements():
        element = enum.nextElement()
        if _is_table(element):
            sub = _cell_spans(element, offset)
            nested.append(sub)
            offset += sum(s["end"] - s["start"] + 1 for s in sub)
        else:
            offset += _element_count(element)
    return nested, offset - start


def table_cell_of(point):
    """(table, cell) when a UNO range lives in a table cell, else (None, None)."""
    try:
        table = point.getPropertyValue("TextTable")
        cell = point.getPropertyValue("Cell")
        if table is not None and cell is not None:
            return table, cell
    except Exception:
        pass
    return None, None


def _same_table(a, b):
    try:
        return a.getName() == b.getName()
    except Exception:
        return a == b


def _cell_index(spans, cell):
    name = None
    try:
        name = cell.getPropertyValue("CellName")
    except Exception:
        pass
    for i, span in enumerate(spans):
        if span["cell"] == cell or (name and span["name"] == name):
            return i
    return None


def body_offset(text, point, layout=None):
    """Body character offset of a UNO range, including ranges in table cells.

    A body cursor cannot ``gotoRange()`` a point inside a cell (UNO raises
    RuntimeException), so the offset is measured arithmetically: the table's
    start, the count of every cell before the target cell, then the local
    offset measured in the cell's own XText.
    """
    owner = point.getText()
    if owner is None or owner == text:
        return _measure(text, point.getStart())
    table, cell = table_cell_of(point)
    if table is None or cell is None:
        return _measure(text, point.getStart())
    if layout is None:
        layout = body_offsets(text)
    for entry in layout:
        if not entry[1]:
            continue
        base = _cell_base(entry[4] or [], table, cell)
        if base is not None:
            return base + _measure(owner, point.getStart())
    return _measure(text, point.getStart())


def _cell_base(spans, table, cell):
    """Document offset of *cell*, searching nested tables as needed."""
    for span in spans:
        if _same_table(span["table"], table):
            index = _cell_index(spans, cell)
            if index is not None:
                return spans[index]["start"]
        for sub in span.get("nested") or []:
            base = _cell_base(sub, table, cell)
            if base is not None:
                return base
    return None


def position_at(text, layout, offset, at_end=False, allow_cells=True):
    """A text range at *offset* (see body_offsets).

    With *allow_cells*, an offset inside a table resolves to the exact cell
    and character, the inverse of body_offset(). Otherwise it snaps outside
    the table, keeping the table whole. With *at_end*, objects sitting right
    at the offset are taken in (the end of a range includes them).
    """
    paras = [e for e in layout if not e[1]]
    if not paras:
        return text.getStart()
    for i, (el, is_table, s, e, extra) in enumerate(layout):
        if is_table and s <= offset <= (e or s):
            if allow_cells:
                for span in extra or []:
                    if span["start"] <= offset <= span["end"]:
                        return _cell_point(span, offset, at_end)
            if at_end:
                nxt = next((x for x in layout[i + 1:] if not x[1]), None)
                return nxt[0].getStart() if nxt else text.getEnd()
            prev = next((x for x in reversed(layout[:i]) if not x[1]), None)
            return prev[0].getEnd() if prev else text.getStart()
        if not is_table and s <= offset <= e:
            return _inside(text, el, offset - s, at_end)
    return text.getEnd()


def _cell_point(span, offset, at_end):
    """The point *offset* characters into a table cell span."""
    return _point_in_cell(span["cell"], offset - span["start"], at_end)


def _point_in_cell(cell, local, at_end):
    """The point *local* characters into a cell, descending into nested tables."""
    cell_text = cell.getText()
    enum = cell_text.createEnumeration()
    pos = 0
    while enum.hasMoreElements():
        element = enum.nextElement()
        if _is_table(element):
            spans = _cell_spans(element, pos)
            count = sum(s["end"] - s["start"] + 1 for s in spans)
            if pos <= local < pos + count:
                target = next(s for s in spans
                              if s["start"] <= local <= s["end"])
                return _point_in_cell(target["cell"],
                                      local - target["start"], at_end)
            pos += count
            continue
        try:
            length = len(element.getString())
        except Exception:
            length = 0
        if local <= pos + length:
            return _inside(cell_text, element, local - pos, at_end)
        pos += length + 2
    return cell_text.getEnd()


def _inside(text, para, k, at_end):
    """The point *k* characters (getString count) into *para*."""
    cursor = text.createTextCursorByRange(para.getStart())
    # Objects add steps but no characters, so stepping the characters still
    # missing never overshoots: repeat until the count is reached.
    got = 0
    for _ in range(10000):              # a pass short only by objects
        if got >= k or not cursor.goRight(
                min(k - got, _GO_RIGHT_CHUNK), True):
            break
        got = len(cursor.getString())
    if at_end:
        while True:
            probe = text.createTextCursorByRange(cursor)
            if not probe.goRight(1, True) or len(probe.getString()) != k \
                    or text.compareRegionEnds(probe, para.getEnd()) < 0:
                break
            cursor = probe
    end = cursor.getEnd()
    return text.createTextCursorByRange(end)


def _measure(text, point):
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    cursor.gotoRange(point, True)
    return len(cursor.getString())


def _doc_length(model):
    """Return total character length of the document body text."""
    try:
        text = model.getText()
        cursor = text.createTextCursor()
        cursor.gotoStart(False)
        cursor.gotoEnd(True)
        return len(cursor.getString())
    except Exception:
        return 0
