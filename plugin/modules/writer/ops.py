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

    Returns -1 if no match is found (like DocumentService's version;
    0 would silently attribute the range to the first paragraph).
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
    return -1


def get_selection_range(model):
    """Return ``(start_offset, end_offset)`` character positions of the
    current selection (or cursor insertion point).

    Offsets are document-wide, the same coordinates text_find
    reports: a selection inside a table cell is mapped through
    body_offset(), because a body cursor cannot gotoRange() into a
    cell (it raises, which used to collapse every cell selection to
    a silent ``(0, 0)``).

    Returns ``(0, 0)`` only when no selection/cursor range is
    available or the points cannot be resolved at all (e.g. a
    selection inside a frame, which document offsets cannot name).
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
        layout = body_offsets(text)
        return (body_offset(text, rng.getStart(), layout),
                body_offset(text, rng.getEnd(), layout))
    except InvalidRangeError:
        raise
    except Exception:
        log.debug("get_selection_range: failed", exc_info=True)
        return (0, 0)


# goRight(nCount, bExpand) takes a short; max 32767 per call.
_GO_RIGHT_CHUNK = 8192


class InvalidRangeError(ValueError):
    """A document-wide character range that must not be edited or read.

    Carries a stable ``code`` for the tool response. Raised instead of
    clamping: silently rewriting an out-of-bounds or cross-cell range
    edits text the caller did not ask for (and, across cells, used to
    replace the whole table).
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def validate_range_offsets(start, end, doc_len):
    """Refuse offsets that are not ``0 <= start <= end <= doc_len``.

    Returns ``(start, end)`` unchanged when valid.
    """
    for label, value in (("start", start), ("end", end)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise InvalidRangeError(
                "invalid_range",
                "Range %s must be an integer offset, got %r." % (label, value))
    if start < 0 or end < start or end > doc_len:
        raise InvalidRangeError(
            "range_out_of_bounds",
            "Range [%d, %d) is outside the document (length %d) or "
            "reversed. Search again with text_find and use a current "
            "start/end." % (start, end, doc_len))
    return start, end


def get_text_cursor_at_range(model, start, end, allow_cross_text=False):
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
    whose ends are in different texts is refused with
    :class:`InvalidRangeError` — snapping it to the whole table used to
    replace that table when the caller asked for one part of two cells.
    Callers that legitimately span the whole document (target='full')
    pass ``allow_cross_text=True`` and keep the old whole-table snap.

    Returns ``None`` on unexpected errors. Invalid offsets raise
    :class:`InvalidRangeError` instead of being clamped onto other text.
    """
    try:
        doc_len = _doc_length(model)
        start, end = validate_range_offsets(start, end, doc_len)
        text = model.getText()
        layout = body_offsets(text)
        if not allow_cross_text:
            for offset in {start, end}:
                if _unmapped_table_at(layout, offset):
                    raise InvalidRangeError(
                        "offset_mapping_failed",
                        "This range touches a table whose cell offsets could "
                        "not be mapped. Refusing to read or edit an uncertain "
                        "range.")
        first = position_at(text, layout, start)
        last = position_at(text, layout, end, at_end=True)
        if first.getText() != last.getText():
            if not allow_cross_text:
                raise InvalidRangeError(
                    "range_spans_multiple_texts",
                    "Range [%d, %d) crosses a table-cell/body boundary, "
                    "and a cursor cannot span separate texts. Narrow it "
                    "to a single paragraph or a single cell (text_find "
                    "reports cell_start/cell_end for cell matches), or "
                    "use target='full' for the whole document."
                    % (start, end))
            first = position_at(text, layout, start, allow_cells=False)
            last = position_at(text, layout, end, at_end=True,
                               allow_cells=False)
        cursor = first.getText().createTextCursorByRange(first)
        cursor.gotoRange(last, True)
        return cursor
    except InvalidRangeError:
        raise
    except Exception:
        log.debug("get_text_cursor_at_range: failed", exc_info=True)
        return None


def _unmapped_table_at(layout, offset):
    for _element, is_table, start, end, spans in layout:
        if (is_table and start <= offset <= (end if end is not None else start)
                and (_has_unmapped_span(spans)
                     or _unmapped_span_at(spans or [], offset))):
            return True
    return False


def _unmapped_span_at(spans, offset):
    for span in spans:
        if (span.get("mapped") is not True
                and span["start"] <= offset <= span["end"]):
            return True
        if _unmapped_span_at(span.get("nested") or [], offset):
            return True
    return False


def body_offsets(text):
    """[(element, is_table, start, end, extra)] for the body.

    A paragraph spans its getString() and is followed by as many characters
    as a text cursor reports for one paragraph break. That width is measured
    from the document: LibreOffice counts a break as ``\r\n`` on some builds
    and as ``\n`` on others, so a hardcoded 2 made every offset after a break
    drift. A table's span is measured: the offset of the paragraph after it,
    minus one so the table's inclusive end does not overlap that paragraph.
    The extra field is the local start for a paragraph, or the cell spans for
    a table.

    Cell spans are mapped against the string the body cursor actually reads
    across the table, not only counted arithmetically. A merged cell covers
    places that read as empty paragraphs, so counting getCellNames() alone
    drifts. Spans that cannot be mapped are marked ``mapped=False`` and
    callers keep the table whole rather than returning a wrong offset.
    """
    width = _break_width(text)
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
            run_text = _body_slice(text, entry[2], el.getStart(), width)
            entry[4] = _mapped_spans(entry[0], entry[2], entry[3], width,
                                     run_text)
            after_table = False
        end = offset + len(el.getString())
        layout.append([el, False, offset, end, offset])
        offset = end + width
    if after_table:
        entry = layout[-1]
        body_len = _body_length(text)
        entry[3] = max(entry[2], body_len - 1)
        run_text = _body_slice(text, entry[2], None, 0)
        entry[4] = _mapped_spans(entry[0], entry[2], entry[3], width,
                                 run_text)
    return layout


def _body_length(text):
    """Length of the cursor's string for the whole body."""
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    cursor.gotoEnd(True)
    return len(cursor.getString())


def _body_slice(text, begin, next_start, width):
    """Characters the body cursor reads from *begin* up to the next paragraph.

    The paragraph break before *next_start* is excluded: it separates the
    table from that paragraph, it is not part of the table. With
    *next_start=None* the slice runs to the end of the body.
    """
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    if next_start is None:
        cursor.gotoEnd(True)
    else:
        cursor.gotoRange(next_start, True)
    value = cursor.getString()
    end = len(value)
    if next_start is not None:
        if value.endswith("\r\n"):
            end -= 2
        elif value.endswith(("\r", "\n")):
            end -= 1
    raw_begin = _raw_index_at_offset(value, begin, width)
    return value[raw_begin:end]


def _raw_index_at_offset(value, offset, break_width):
    """Translate a document offset to an index in a cursor's raw string."""
    raw = 0
    logical = 0
    while raw < len(value) and logical < offset:
        if value.startswith("\r\n", raw):
            raw_width = 2
            logical_width = break_width
        elif value[raw] in "\r\n":
            raw_width = 1
            logical_width = break_width
        else:
            raw_width = 1
            logical_width = 1
        if logical + logical_width > offset:
            return raw + raw_width
        raw += raw_width
        logical += logical_width
    return raw


def _mapped_spans(table, start, end, width, run_text):
    """Cell spans mapped against *run_text*, or unmapped arithmetic spans."""
    try:
        spans = _cell_spans(table, start, end, width, run_text=run_text)
        for span in spans:
            span["mapped"] = True
        return spans
    except Exception:
        log.debug("table %s cells not mapped against the body text",
                  table.getName() if hasattr(table, "getName") else table,
                  exc_info=True)
        spans = _cell_spans(table, start, end, width)
        for span in spans:
            span["mapped"] = False
        return spans


def _break_width(text):
    """Characters a text cursor reports for one paragraph break in *text*.

    Measured, not assumed: `XText.getString()` and `XTextCursor.getString()`
    do not agree on the width of a break in every LibreOffice build. The
    width matters only where there is a break to count; a single-paragraph
    document can keep the historical default.
    """
    try:
        enum = text.createEnumeration()
        previous_end = None
        while enum.hasMoreElements():
            el = enum.nextElement()
            if _is_table(el):
                previous_end = None
                continue
            start = _measure(text, el.getStart())
            if previous_end is not None:
                return max(0, start - previous_end)
            previous_end = start + len(el.getString())
    except Exception:
        log.debug("_break_width: failed", exc_info=True)
    return 2


def _is_table(element):
    try:
        return element.supportsService("com.sun.star.text.TextTable")
    except Exception:
        return False


def _element_count(element, width=2):
    """Characters a body cursor counts for one body element."""
    if _is_table(element):
        try:
            return sum(_cell_count(element.getCellByName(name), width)
                       for name in element.getCellNames())
        except Exception:
            return 0
    try:
        return len(element.getString()) + width
    except Exception:
        return 0


def _cell_count(cell, width=2):
    """Characters a body cursor counts while reading a whole cell."""
    try:
        enum = cell.createEnumeration()
    except Exception:
        return 0
    total = 0
    while enum.hasMoreElements():
        total += _element_count(enum.nextElement(), width)
    return total


def _cell_spans(table, start, end=None, width=2, run_text=None):
    """[{'name', 'cell', 'table', 'start', 'end', 'nested'}] in cell order.

    *nested* holds the span lists of any tables inside each cell, so a match
    in a nested table can be mapped back to a document-wide offset too.

    With *run_text* — what the body cursor reads across the table — each
    cell is looked up by its actual string in turn, skipping only line ends.
    That is what makes a merged cell's empty paragraphs count: they are in
    the body cursor's text even though getCellNames() no longer covers that
    position. If the text does not read that way, ValueError is raised and
    the caller falls back to the old whole-table behaviour.
    """
    spans = []
    offset = start
    pos = 0
    try:
        names = list(table.getCellNames())
    except Exception:
        names = []
    for name in names:
        try:
            cell = table.getCellByName(name)
        except Exception:
            continue
        if run_text is None:
            cell_start = offset
            nested, count = _cell_layout(cell, cell_start, width)
        else:
            own = _measure_all(cell)
            while not run_text.startswith(own, pos) \
                    and pos < len(run_text) and run_text[pos] in "\r\n":
                pos += 1
            if not run_text.startswith(own, pos):
                raise ValueError("cell %s not where expected" % name)
            # pos is the index in the body cursor's text. The line ends
            # skipped above are real characters there, so the cell's
            # document offset follows pos, not a running sum of cell sizes.
            cell_start = start + pos
            count = len(own)
            nested, _ = _cell_layout(cell, cell_start, width)
            pos += count
        spans.append({"name": name, "cell": cell, "table": table,
                      "start": cell_start, "end": cell_start + count - 1,
                      "width": width, "nested": nested})
        offset = cell_start + count
    if spans and end is not None:
        spans[-1]["end"] = max(spans[-1]["start"], end)
    return spans


def _measure_all(text):
    """The string a cursor reads over the whole of *text*."""
    cursor = text.createTextCursor()
    cursor.gotoStart(False)
    cursor.gotoEnd(True)
    return cursor.getString()


def _cell_layout(cell, start, width=2):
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
            sub = _cell_spans(element, offset, width=width)
            nested.append(sub)
            offset += sum(s["end"] - s["start"] + 1 for s in sub)
        else:
            offset += _element_count(element, width)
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
        spans = entry[4] or []
        if _same_table(entry[0], table):
            require_mapped_table_spans(entry[0], entry[4])
            base = _cell_base(spans, table, cell)
            if base is None:
                raise _offset_mapping_error(table)
            return base + _measure(owner, point.getStart())
        base = _cell_base(spans, table, cell)
        if base is not None:
            return base + _measure(owner, point.getStart())
        if _spans_have_table(spans, table):
            raise _offset_mapping_error(table)
    raise _offset_mapping_error(table)


def _offset_mapping_error(table):
    try:
        name = table.getName()
    except Exception:
        name = "unknown"
    return InvalidRangeError(
        "offset_mapping_failed",
        "Could not map document offsets for table %s. No range was "
        "returned because its cell position is ambiguous." % name)


def _has_unmapped_span(spans):
    return any(
        span.get("mapped") is not True
        or _has_unmapped_span(span.get("nested"))
        for span in spans or []
    )


def require_mapped_table_spans(table, spans):
    """Raise rather than use absent or approximate spans for a nonempty table."""
    try:
        has_cells = bool(table.getCellNames())
    except Exception:
        has_cells = True
    if has_cells and (not spans or _has_unmapped_span(spans)):
        raise _offset_mapping_error(table)


def _spans_have_table(spans, table):
    """Whether *spans* (or a nested list) describes *table*."""
    for span in spans:
        if _same_table(span["table"], table):
            return True
        if _spans_have_table(span.get("nested") or [], table):
            return True
    return False


def _cell_base(spans, table, cell):
    """Document offset of *cell*, searching nested tables as needed."""
    for span in spans:
        if span.get("mapped") is not True:
            continue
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
    if not layout:
        return text.getStart()
    for i, (el, is_table, s, e, extra) in enumerate(layout):
        table_end = e if e is not None else s
        table_range_end = table_end + (1 if at_end else 0)
        if is_table and s <= offset <= table_range_end:
            if allow_cells:
                require_mapped_table_spans(el, extra)
                for span in extra or []:
                    if span.get("mapped") is False:
                        continue
                    if span["start"] <= offset <= span["end"]:
                        return _cell_point(span, offset, at_end)
                    if at_end and offset == span["end"] + 1:
                        # Exclusive end exactly after this cell's content:
                        # the offset sits in the paragraph-break gap before
                        # the next cell, which no span covers. It belongs
                        # to this cell's end, not to the next paragraph.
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
    return _point_in_cell(span["cell"], offset - span["start"], at_end,
                          span["width"])


def _point_in_cell(cell, local, at_end, width=2):
    """The point *local* characters into a cell, descending into nested tables."""
    cell_text = cell.getText()
    enum = cell_text.createEnumeration()
    pos = 0
    while enum.hasMoreElements():
        element = enum.nextElement()
        if _is_table(element):
            spans = _cell_spans(element, pos, width=width)
            count = sum(s["end"] - s["start"] + 1 for s in spans)
            if pos <= local < pos + count:
                require_mapped_table_spans(element, spans)
                target = next(s for s in spans
                              if s["start"] <= local <= s["end"])
                return _point_in_cell(target["cell"],
                                      local - target["start"], at_end, width)
            pos += count
            continue
        try:
            length = len(element.getString())
        except Exception:
            length = 0
        if local <= pos + length:
            return _inside(cell_text, element, local - pos, at_end)
        pos += length + width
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
    """Return the document-wide character length used by text_find offsets."""
    try:
        text = model.getText()
        cursor = text.createTextCursor()
        cursor.gotoStart(False)
        cursor.gotoEnd(True)
        cursor_length = len(cursor.getString())
    except Exception:
        log.debug("_doc_length: cursor measurement failed", exc_info=True)
        return 0
    try:
        layout = body_offsets(text)
        layout_length = max(
            (entry[3] + 1 if entry[1] else entry[3] for entry in layout),
            default=0,
        )
    except Exception:
        log.debug("_doc_length: layout measurement failed", exc_info=True)
        return cursor_length
    return max(cursor_length, layout_length)
