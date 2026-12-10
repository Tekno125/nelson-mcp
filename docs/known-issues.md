# Known Issues

## DOCX round trip: what LibreOffice's filter may change

**Status**: LibreOffice behaviour, not a Nelson bug (GitHub #49). Nelson saves
`.docx` through LibreOffice's own `MS Word 2007 XML` export filter and adds
nothing of its own, so a save and reopen gives what LibreOffice gives.

**Preserved**: text, paragraph and character styles, tables and their cells,
page size and body margins, and equations, which stay editable OMML with the
same content.

**May be normalized** (each reproduced with LibreOffice alone, no Nelson):

- **Equations**: the OMML is regenerated from LibreOffice's Math model, so
  run boundaries change and explicit run properties can be dropped. The
  StarMath source is normalized too: `{b_1}` reads back as
  `{{b} rsub {1}}`.
- **Equation names**: a `.docx` does not store object names, so on reopen
  the equations are named `Object1`, `Object2`… in document order. A name
  taken before a save and reopen may point to another equation: list them
  again after a reopen.
- **Equation source**: spacing, braces and symbols are normalized:
  `sum from {i=1} to {n} i` reads back `sum from {i = 1} to {n} {i}`, and
  `+-` reads back as `±`. Compare formulas loosely, not as strings.
- **Tracked changes**: the changes themselves survive (authors, the text
  with all accepted, the text with all rejected), but not their count:
  adjacent deletions are merged and paragraph-mark changes become empty
  `<w:ins>` elements. Counting `w:ins`/`w:del` reports a change where there
  is none; compare the accepted and rejected texts instead.
- **Package parts and settings**: empty parts (`footnotes.xml`,
  `endnotes.xml`, `webSettings.xml`…) are dropped, a single footer can come
  back as one per page style (`footer1` to `footer3`), and `settings.xml`
  loses Word's `w:rsid` entries and other Word-only settings. A structural
  diff of the package looks large for a save that changed nothing.
- **Unused section properties**: a header or footer distance with no header
  or footer is not kept: `w:header="720"` comes back as `w:header="0"`.
- **Layout metrics**: LibreOffice lays out the re-exported file again, and
  positions can shift by a point or two.

**For tests**: compare against the saved file after closing and reopening
it. A comparison made before the reopen does not see these changes.

## Range offsets (Writer)

**Status**: Fixed for body text and matches in table cells (Unreleased).

Offsets from `text_find` are the length of the body text before a point,
as a text cursor's `getString()` counts it: table cells and tracked deletions
count, a paragraph break counts as many characters as that cursor reports
(`\r\n` on some LibreOffice builds, `\n` on others), and objects anchored as
characters count nothing. `ops.body_offsets()` used to add a fixed number of
characters per break, so every range after the first paragraph drifted, even
in plain text with no equation. It now measures the break width from the
document and counts the break the way the cursor does. `text_get_range` and
`text_apply_range` find the position with the same mapping (`ops.position_at`),
including inside a table cell; `text_find(start=...)` also places its start
by measuring. Using `goRight()` there skipped the match at that very offset.
A `text_find`
match inside a table cell used to be measured from the cell's own text;
it is now measured from the body like any other match and additionally
reports `in_table`, `table`, `cell` and the cell-relative `cell_start`/
`cell_end`. `text_get_range`, `text_apply_range` and the character-format
tools take those same offsets and resolve to the exact cell. Smoke checks
`range offsets plain`, `ranges follow text_find` and `cell range offsets`
cover all three cases.

## AI Horde improvements

Open items for the ai_horde image module:

- **Progress feedback**: Generation can take minutes but sidebar only shows "Running...". The `AiHordeClient` receives progress events — thread them to the UI status bar.
- **Smart image dimensions**: `image_edit` hardcodes replacement to 512x512. Should read the original image dimensions and pass them to the generation request.
- **Translation visibility**: Prompt translation acts silently; show "Translating prompt..." status before generation starts.
