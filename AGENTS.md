# AGENTS.md — Quickstart cheatsheet for AI agents

> [!IMPORTANT]
> Update this file after making nontrivial changes.

## Local additions (fork)

This is a fork by Tekno125 of `quazardous/nelson-mcp` (noted at the top of
`README.md`). Upstream code stays MPL 2.0 (`LICENSE`); fork-added files carry
`Copyright 2026 Tekno125` / `SPDX-License-Identifier: Apache-2.0` and are
licensed under Apache 2.0 (`LICENSE-APACHE-2.0`). Both are documented in
the README License section — do not remove the MPL 2.0 terms. The build
copies both into the `.oxt` as `registration/license.txt` and
`registration/license-apache.txt`; keep that pair in sync with the root files.

`plugin/modules/writer/tools/numbering.py` adds `text_numbering` (apply/remove/get
list numbering via UNO `NumberingStyleName`, `NumberingLevel`,
`NumberingStartValue`, `ParaIsNumberingRestart`); `tools/paragraph.py` adds
`text_paragraph` (combined Indents & Spacing in mm, alias `text_indent`;
  body paragraphs or a table cell via `table`/`cell`/`cell_paragraph` or a
  `table_cell:Table2.A2` locator. Cell targeting is only in this tool:
  `text_numbering`, `text_numbering_convert` and `text_tab_stops` still take
  body paragraphs only);
`tools/table_border.py` adds `table_border` (TableBorder2/BorderLine2 and cell
padding); `tools/tab_stops.py` adds `text_tab_stops` (ParaTabStops via
`uno.Any("[]com.sun.star.style.TabStop", ...)`, one paragraph per call, 0-based
remove index); `tools/numbering_position.py` adds `text_numbering_position`
(NumberingRules level Position fields via
`uno.Any("[]com.sun.star.beans.PropertyValue", ...)`, style + level target,
apply/get); `tools/numbering_convert.py` adds `text_numbering_convert` (strip a
typed number from targeted paragraphs with a UNO cursor, then apply real
numbering in one tool call / one undo step). Shared UNO helpers moved to
`plugin/modules/writer/paragraph_support.py`.
`writer/ops.py` translates document offsets to raw body-cursor string indices
when mapping cell spans. Missing or unmapped top-level/nested spans are refused
with `offset_mapping_failed` by offset-based reads/writes/formatting rather
than guessed at the table edge; `target="full"` remains the explicit
cross-text path. Live regression `unmapped cell span candidates` in
`scripts/smoke_test.py` covers repeated/multi-paragraph cells, nested tables,
table-only docs, consecutive tables, and merged empty cells against an
out-of-band UNO oracle.
`tools/char_format.py` adds `text_char_format` (underline with optional
colour, strikethrough, sub/superscript and highlighting on an existing range;
`action: apply|remove|get`), `text_clone_format` (copy direct `Char*`
properties from a source range to targets, skipping style defaults) and
`text_clear_format` (`XPropertyState.setPropertyToDefault` on character
properties, optional `include_paragraph`). Highlight uses `CharHighlight`
(Writer's Highlighting Color button), **not** `CharBackColor`; these tools
never rewrite HTML because that would replace the text and lose comments
and fields in the range. Shared maps/validation live in
`plugin/modules/writer/char_format_support.py` (no UNO import at module
level, like `style_props.py`). A target is required via
locator/paragraph_index/paragraph_indices or document-wide `start`/`end`.
`text_char_format` and `text_clone_format` preflight property availability
across all targets before mutation. UNO setter/reset failures in all three
formatting tools are returned as `failed_properties` with `status: partial`
when some writes succeeded, or `status: error` when none did.
`style_props.py` extends `style_set` with style-level indents
(`indent_before_text`, `indent_first_line`, `same_style_no_space`,
`activate_page`) and CellStyles `border`/`padding`/`cell_background`; one
readable name may map to several UNO properties (`MULTI`). `style_list` touches
every family once because Writer creates `CellStyles` lazily.
`table_set` also accepts `vertical: top|center|bottom` and writes cell
`VertOrient` (UNO constants with documented fallback). New tool
`tools/table_get.py` reports a table's shape and layout plus per-cell vertical
alignment (`include_cells=true`) and, with `include_content=true`, the cell
strings as a 2D array — the shared `read_table_data()` helper in `tables.py`
is also used by `table_list(table_name=...)`, which keeps reading contents
without layout. Borders/padding stay in `table_border(action="get")` — do not
merge the two.
`table_structure` also accepts `position: above|below|before|after` (add only)
with `at_index` or a `cell` name; `group_cell_names` resolves cell targets so
merged/split cells do not shift the index. Without `position`, old `at_index`
behaviour is unchanged. `table_create` and added structure are capped at
100,000 total cells; one structure-add call is also capped at 1,000 rows or
columns. These are resource limits, reported in tool descriptions.
`tools/table_cells.py` adds `table_cells` (merge/split via
`XTextTableCursor.mergeRange()`/`splitRange()`): target with `cells` **or**
`range`, strict rectangular validation (dotted names from earlier split/merge
are refused), `direction=horizontal|vertical` follows the Writer dialog
(horizontal adds rows, vertical adds columns — IDL prose says the opposite,
but C++ source and the smoke check prove it). `count` is the total number of
pieces; UNO gets `count-1` because `splitRange(nCount, ...)` counts only the
added cells. Equal proportions is skipped in v1; the response carries
`cells_before`/`cells_after`/`added`/`removed` instead of guessed names.
`tools/table_size.py` adds `table_size` with the six Optimize Size commands
(`minimal_row_height`, `minimal_column_width`, `optimal_row_height`,
`optimal_column_width`, `distribute_rows`, `distribute_columns`). Writer text
tables have no UNO property for these (`OptimalWidth`/`OptimalHeight` belong to
Calc services; Writer's `getColumns().getByIndex()` is `None`), so the tool
dispatches `.uno:` commands via `DispatchHelper`. `controller.select(table)` is
NOT enough — dispatch silently does nothing; select an `XTextTableCursor`
covering the whole table (`createCursorByCellName('A1')` +
`gotoCellByName(last, True)`) and restore the old selection afterwards. Works
on irregular tables; response carries `geometry_before`/`geometry_after`.
The headless integration check is `check_table_size` in
`scripts/smoke_test.py`: it runs all six actions and verifies live geometry
through a separate UNO connection. A manual headless test with 5–500-character
cell contents confirmed row-height changes; this does not verify visual
rendering, which requires a GUI.
`table_set(equal_columns=true)` is unchanged.
Writer target and border validation: `target_indices()` and
`resolve_cell_target()` reject booleans, strings, floats and negative
paragraph/cell indexes instead of coercing them; `text` content helpers
give a locator precedence over `paragraph_index`. `table_border` refuses
non-list `sides`, unknown padding keys, booleans, non-finite lengths and
negative lengths before applying UNO properties.
`.github/workflows/upstream-watch.yml` runs daily, compares `upstream/main`
against the last SHA recorded in an `upstream`-labelled issue, and opens a new
assigned issue for each batch of new upstream commits. It only reports: it
never merges, rebases or pushes, and old issues stay open.
`text_find` offsets are document-wide, including matches inside table cells;
such a match also carries `in_table`/`table`/`cell` plus cell-relative
`cell_start`/`cell_end`, and `text_get_range`, `text_apply_range` and the
char-format tools resolve the same offsets into the exact cell. The mapping
lives in `plugin/modules/writer/ops.py` (`body_offset`, `body_offsets`,
`position_at`): a body cursor cannot `gotoRange()` into a cell, so the offset
is measured from the table start, the mapped cell and the local offset. Cell
spans are mapped against the string the body cursor actually reads across the
table (`_cell_spans` with `run_text`), not only counted from `getCellNames()`:
a merged cell leaves an empty paragraph in the body cursor for every position
it covers, so counting names alone drifts. When a table cannot be mapped, its
spans are marked `mapped=False`; offset-dependent operations fail with
`code="offset_mapping_failed"` rather than snapping to body text or guessing
an offset. Explicit whole-document `target="full"` keeps the prior
whole-table behavior.
The paragraph-break width is still measured from the document (`_break_width`):
a cursor reports `\r\n` on some LibreOffice builds and `\n` on others, so the
old hardcoded 2 drifted on CI. Tables nested in a cell are described
recursively in each cell span. If nested spans are not `mapped=True`, the
parent table's offset operations also fail closed; Writer can return an empty
cursor for a seemingly valid range around a nested table. Smoke checks
`cell range offsets` and `cell range offsets edge cases` verify this against a
UNO-measured cursor offset,
not `getString().find()`; the edge case includes a merge over an empty cell.
For table-only documents, `body_offsets()` includes the trailing table's cell
spans and `DocumentService.get_document_length()` uses that document-wide
length. `text_apply_range(target="range")` accepts optional `expect`; when
provided, a mismatch returns `code="range_mismatch"` without editing.
Range offsets are strict (no clamping): out-of-bounds or reversed offsets
return `code="range_out_of_bounds"`, and a range whose ends land in
different texts (cell↔cell, cell↔body) returns
`code="range_spans_multiple_texts"` — both without editing. That applies
to reads too (`text_get_range(scope="range")` and the char-format offset
targets share `ops.validate_range_offsets` /
`get_text_cursor_at_range`); the only cross-text path left is
`allow_cross_text=True` for `target="full"`. An exclusive end exactly at
a cell's content end falls in the break gap no span owns and resolves to
that cell's end (`position_at(at_end=True)`), not to the paragraph after
the table. Search
replace-all snapshots up to 200 original matches and applies them in reverse
offset order, so inserted text is not searched again; matches wholly inside a
tracked deletion are left out (and do not consume the 200 slots). When there
are more than 200 live matches, the response reports `truncated` and the limit.
Deletion detection checks both the UNO range and the deleted redline text:
LibreOffice can report overlapping ranges for an inserted replacement and its
deleted source. If the source text cannot be read, replace-all skips that
ambiguous match rather than editing it.
With Track Changes on, range replacement explicitly records deletion then
insertion. `replace_preserving_format` goes char-by-char only for
single-line ranges: a range containing a paragraph/cell break (`\r` in the
cursor string) takes the plain fallback, because the string counts the
break as two characters while `goRight` steps over it in one, which drifts
the pass off `old_text`'s indexes and can keep the wrong character where
old and new happen to share one. Smoke check `full replace over table`.
`DocumentService.find_paragraph_element()` refuses negative indexes, and
`DocumentService.not_a_paragraph()` returns `code="not_a_paragraph"`
instead of a raw UNO error when a paragraph tool targets a table slot. Smoke
checks: `replace-all snapshot`, `replace-all skips deletions`,
`stale range expect`, `table-only range offsets`, and
`tracked replace-all redlines`.

Tests: `tests/test_numbering_tools.py`, `tests/test_table_border_tools.py`,
`tests/test_tab_stops_tools.py`, `tests/test_numbering_position_tools.py`,
`tests/test_numbering_convert_tools.py`, `tests/test_paragraph_cell_tools.py`,
`tests/test_writer_range_safety.py`, `tests/test_tracked_text.py`,
`tests/test_table_get_tools.py`, `tests/test_table_structure_tools.py`,
`tests/test_table_cells_tools.py`, `tests/test_table_size_tools.py`,
`tests/test_fork_bug_probes.py` (regressions for confirmed fork bugs),
`tests/test_fork_suspected_bugs.py` (all confirmed bugs fixed; remaining tests
document limits). All are auto-discovered; no registry edit needed. No inch
units anywhere.
Tool descriptions were clarified (text-only, no logic change): every tool that
uses `_resolve_para_index()` now says in its description and parameter text
that a target is required via `locator` **or** `paragraph_index`
(`text_insert`, `text_set`, `text_set_style`, `text_delete`, `text_duplicate`,
`nav_heading_clone`, `text_insert_batch`, and `equation_insert`, which also
accepts `table_name` + `cell`). The `required` schema lists were deliberately
left unchanged. Context: `dev/bugs/fork-validation-gaps.md`.
`text_paragraph` now rejects `line_spacing.value` together with a preset
`mode` (single/1.15/1.5/double), and `text_numbering` rejects non-numeric
`level`/`start` cleanly. Bug notes are indexed in `dev/bugs/README.md`;
details and fix status live in `dev/bugs/fork-validation-gaps.md`.
All features tracked in `docs/future-features.md` are implemented (numbering
Position, tab stops, one-step manual-number conversion, table-cell targeting,
style properties, table size/cells/borders, direct character formatting); that
file records each one's status.
Local bug fixes: `table_delete` falls back to the body text when a table anchor
has no `getText()`; nav table discovery uses the body element
enumeration (`document.find_table_paragraph_index`) because a table anchor is
not a paragraph range; `table_border(action="get")` reads both cell
`TopBorder`/etc. and the table's `TableBorder2`. Inside one
`batch_execute`, the document cache is invalidated between mutating steps
(classified via `detects_mutation` on the effective, alias-pinned args), so
every step resolves indexes against the layout the previous steps left —
a raw `paragraph_index` after an insert means the *new* layout; use
`$last`/`$step.N` chaining as before. Cache deferral still keeps numbering
stable *within* one step. Smoke check `batch cache between steps`.

## Project

**Nelson MCP** — LibreOffice extension (Python/UNO) exposing document tools via MCP server.

## Where is what

```
plugin/main.py              Entry point, bootstrap
plugin/version.py           Version (single source of truth)
plugin/plugin.yaml          Global config schema
plugin/_manifest.py         Generated — do not edit
plugin/framework/           Core engine (services, tools, events, config, http, dialogs)
plugin/modules/<name>/      Feature modules (module.yaml + __init__.py + tools/ + services/)
extension/                  Static LO files (XCU, manifest, assets)
scripts/                    Build & deploy scripts
tests/                      Pytest suite (must pass — 'make test' is a gate)
Makefile                    All build/dev targets
install.ps1 / install.sh    Dev environment setup (installs bash, make, pyyaml, vendor deps)
```

## Setup & dev loop

```bash
./install.ps1               # Windows: installs deps (bash, make, pyyaml, vendor)
./install.sh                # Linux/macOS equivalent
make build                  # Build .oxt
make deploy                 # Build + reinstall + restart LO + show log
make log                    # Show ~/nelson.log
make test                   # Pytest
make set-config             # List all config keys
make help                   # All targets
```

Without Docker/make, `python scripts/build_local.py` runs the same pipeline
(vendor, manifest, icons, rdb, sqlite3 payload, HTML docs, assemble --check)
and self-verifies the .oxt. It fails loudly rather than shipping stale icons
if `icon.svg` changed without a rasterizer (magick/inkscape/rsvg-convert),
and likewise for the checked-in `.rdb` when the IDL changed without the LO
SDK. `--compare OTHER.oxt` diffs entry contents (except `_build_id.py`).

> **AI agent note:** `make deploy` takes 60–120 seconds (kills LO, reinstalls
> extension, restarts LO, waits for bootstrap). **Do not** pipe its output
> (`| tail`, `| grep`) — this causes buffering freezes. Run it plain with a long
> timeout (300s+).

### Manual build + deploy on Windows (when `make` is unavailable)

Use the safe script — it enforces the rules below. Do **not** hand-roll the
old sequence (`Stop-Process -Force`, then deleting `uno_packages\cache` and
`extensions` wholesale): that once wiped a user's other extensions and
settings and left LibreOffice looking freshly installed.

```powershell
.\scripts\deploy_nelson.ps1              # dev profile (%LOCALAPPDATA%\Temp\lo_dev_profile) — safe default
.\scripts\deploy_nelson.ps1 -DryRun      # print the plan, change nothing
.\scripts\deploy_nelson.ps1 -Live -Yes   # live profile %APPDATA%\LibreOffice\4 (only on explicit request)
.\scripts\deploy_nelson.ps1 -NoStart     # install only, do not launch LO
```

Rules the script enforces (keep them if you ever edit it):

- **Never touch the live profile by default.** The live profile
  (`%APPDATA%\LibreOffice\4\user`) is only reached with explicit `-Live`.
  Pointing `-ProfileDir` at it without `-Live` is refused.
- **Backup before anything**: the target profile is copied (locks skipped)
  and the installed extension identifiers are recorded; the script aborts
  if the backup fails.
- **Never guess the profile**: it reads running `soffice` command lines
  (`-env:UserInstallation=...`, absent = live profile) and aborts if a
  different profile is running or several are.
- **Close gently**: `CloseMainWindow()` first; force-kill only after 30s
  and only once the backup succeeded.
- **Remove only Nelson**: `unopkg.com remove org.extension.nelson`, then
  delete only extracted cache dirs that contain `nelson.oxt`. Never wipe
  the shared `extensions` folder or the whole `uno_packages\cache`.
- **Console binary, checked exit code**: use `unopkg.com` and require
  `add` exit 0 (`unopkg.exe` returned no exit code in one session and the
  install silently did not happen). A stale lock at
  `%APPDATA%\LibreOffice\4\.lock` also makes `unopkg` refuse to start.
- **No `NELSON_SET_CONFIG` for permanent settings**: it is cleared for the
  launch the script starts; permanent values belong in Options.
- **Verify**: Nelson is listed afterwards and every pre-existing extension
  identifier is still present; otherwise the script fails and points at
  the backup (`Documents\LO-profile-backup-<timestamp>` for live).

> **Ask before deploying to the live profile:** closing LibreOffice loses
> unsaved documents. Run it only when the user explicitly asked to
> install/deploy in the current turn, or after they confirm. Do not run it
> merely because another session reads this file — check the active
> document and ask first.

Verify the deployed code, not only `install-exit=0`: inside
`uno_packages\cache\uno_packages\<id>\nelson.oxt` the extension is an
**extracted folder**, not a zip. Check that a changed file is present there.
The MCP tool list in an already-running opencode session can stay stale until
opencode is restarted.

**Under wbox** (the usual agent loop) use the MCP tools instead, in this order —
never deploy while soffice is running:

```
mcp__lo-wbox__kill  →  mcp__lo-wbox__deploy  →  mcp__lo-wbox__launch
```

The same loop is available from make, without MCP — offscreen by default,
`WBOX_VISIBLE=1` to get a window:

```bash
make wbox-deploy     # stop, build + install into /tmp/lo_dev_profile, start
make wbox-up         # start the dev instance (Nelson on port 8767)
make wbox-down       # stop it
make wbox-shot       # screenshot into dev/lo-wbox/screenshots/
make wbox-log        # tail the live Nelson log
```

It is the same instance the MCP tools drive (same config, same instance name),
so the two can be mixed. `scripts/wbox_ctl.py` does the work and runs under
wbox's own venv interpreter (`WBOX_PYTHON`, resolved from `wbox-mcp`), since
wbox and pyuno need different Pythons.

Headless is what an automated check should use; a visible session is for when
the assertion is something you have to *look* at.

> **`unopkg add -f` does not reliably replace the installed code.** It can
> report success while LibreOffice keeps running the previous version, which
> looks exactly like your fix not working — and costs a debugging cycle every
> time. If a change does not appear to take effect, verify what is actually
> deployed before doubting the code:
>
> ```bash
> NEW=$(ls -dt /tmp/lo_dev_profile/user/uno_packages/cache/uno_packages/*/nelson.oxt | head -1)
> grep -c my_new_symbol "$NEW/plugin/.../file.py"     # 0 = stale install, not a bug
> ```
>
> In a **throwaway** dev profile (`/tmp/lo_dev_profile`, wbox), the reliable
> sequence is remove, wipe the cache, then add:
> `unopkg remove org.extension.nelson` → `rm -rf $PROFILE/user/uno_packages/cache
> $PROFILE/user/extensions` → `unopkg add -f`. Note `ls -d` is unsorted — use
> `ls -dt` or you will inspect an old cache directory and conclude the wrong thing.
> Never apply that wholesale wipe to a real Windows profile — there, use
> `scripts\deploy_nelson.ps1`, which removes only Nelson and only Nelson's
> own cache directory.

> `Address already in use` on the HTTP port at startup is **not** benign, despite
> what this file used to say. It means the server did not bind, and the
> `HTTP server ready` line will be missing. It is a known intermittent bug —
> see `dev/bugs/http-server-duplicate-start.md`. Do not dismiss it; if the
> instance nonetheless answers, say so, because that combination is unexplained.

## Release

**Use `make release`.** Do not hand-roll `gh release create` — the script exists
because a release has gates that are easy to skip, most importantly that the
`.oxt` must contain the bundled Windows `pysqlite3` payload. A Linux build that
skips it produces an extension that installs and then fails on Windows.

```bash
# 1. bump EXTENSION_VERSION in plugin/version.py
# 2. add the matching section to CHANGELOG.md (the script extracts release notes from it)
make release-dry     # runs every gate, builds, publishes nothing
make release         # tags, pushes, creates the GitHub release with the .oxt
```

Gates: on `main`, no uncommitted tracked changes, in sync with origin, tag free,
CHANGELOG section present, `server.json` advertising the same version, and the
built `.oxt` verified to carry the Windows payload. `make test` must be green
before you start.

Pushing the tag also publishes `server.json` to the official MCP registry
(the `registry` job in `.github/workflows/ci.yml`, after the smoke, through
GitHub OIDC; no secret). The registry refuses a `localhost` URL in `remotes`
and a description over 100 characters, so `server.json` declares no remote:
`websiteUrl` points to the install instructions, the documented shape for a
server embedded in an application. Check it with `mcp-publisher validate`.

Two things the script can only *remind* you of, because neither can be
automated. It prints both after publishing:

- the `.oxt` is never registration-tested on a non-UTF-8 / CJK Windows box,
  which is the class of bug behind #16/#17;
- **the listing on `extensions.libreoffice.org` does not update itself.** The
  site runs Silverstripe behind TDF's SSO and exposes no API, so pushing a new
  `.oxt` there is manual. Skip it and the public listing falls behind the
  releases with nothing saying so — which is exactly what happened before 0.13.0.

The remaining manual gate is Windows: the `.oxt` is never registration-tested on
a non-UTF-8 / CJK Windows box, which is the class of bug behind #16/#17.

## Build pipeline

```
module.yaml -> generate_manifest.py -> _manifest.py + XCS/XCU + XDL
icon.svg    -> magick (ImageMagick)  -> build/generated/assets/*.png
extension/ + plugin/ + vendor/ + build/generated/ -> build_oxt.py -> .oxt
```

**Icons**: PNGs are generated from `extension/assets/icon.svg` into `build/generated/assets/` (requires ImageMagick `magick`). The Docker builder includes ImageMagick — use `make docker-build` if `magick` is not installed locally.

## Module structure

Each module in `plugin/modules/<name>/`:
- `module.yaml` — deps, config schema, actions, menus
- `__init__.py` — extends `ModuleBase`
- `tools/` — extends `ToolBase`
- `services/` — extends `ServiceBase`

Auto-discovered at build time by `generate_manifest.py`.

## Critical rules

- **UNO context**: NEVER store `ctx` from `initialize()`. Use `get_ctx()` from `framework/uno_context.py`.
- **Config**: Namespaced `"module.key"`, access via `ModuleConfigProxy`. Override: `NELSON_SET_CONFIG="key=val,..."`.
- **Document scoping**: `self.xFrame.getController().getModel()` — never `desktop.getCurrentComponent()`.
- **Sidebar**: Panels use programmatic layout (`plugin/framework/panel_layout.py`), not XDL. Use `create_panel_window()` + `add_control()` for new panels.
- **Writer drawing layer**: `hasattr(model, "getDrawPages")` is True for Writer. Use `supportsService()`.
- **Doc types**: `detect_doc_type()` returns `"writer"`, `"calc"`, `"impress"`, or `"draw"` (Impress and Draw are distinct). Use `doc_types = ["draw", "impress"]` for tools that work on both.
- **Doc-type param namespacing**: Unified tools use nested objects (`"writer": {...}`, `"calc": {...}`) for doc-type-specific params. `_flatten_doc_type_params()` in `ToolRegistry` merges the matching block before `execute()`. Tool code stays flat.
- **Draw page resolution**: Use `get_draw_page(ctx, page_index=, sheet_name=)` from `draw/bridge.py` — handles Writer (single page), Calc (per-sheet), Draw/Impress (multi-page).
- **Mutation classification is name-derived**: when a tool leaves `is_mutation` unset, `ToolBase.detects_mutation()` infers it from a name *prefix* (`get_`, `read_`, `list_`, `find_`, `search_`, `resolve_`…). Since tools are named `domain_verb`, the verb is at the **end**, so the fallback no longer matches — **always set `is_mutation` explicitly on a new tool**. Getting it wrong is silent: a read classified as a write auto-enables track changes, opens an undo context and burns an action id on every call. A tool that dispatches on an `action` argument should override `detects_mutation(**kwargs)` instead.
- **Tool names are strings, never identifiers**: renaming a tool means editing string literals only. `image_utils.insert_image()`, `ImageService.generate_image()` and the vendored `aihordeclient.generate_image()` are *functions* that happen to share names with tools — a blind search/replace corrupts them. Never touch `plugin/lib/` (vendored).
- **Former names must keep working**: add the old name to `aliases` rather than breaking callers. For a merged tool use the mapping form, which pins the arguments the old name implied: `aliases = {"add_table_rows": {"action": "add", "axis": "rows"}}`.

## Cross-renderer testing

Sidebar panels use programmatic layout (no XDL) — test on multiple VCL backends to catch rendering issues:

```bash
SAL_USE_VCLPLUGIN=kf6 make deploy      # KDE/Qt6 (install: dnf install libreoffice-kf6)
SAL_USE_VCLPLUGIN=gtk3 make deploy     # GNOME (default)
SAL_USE_VCLPLUGIN=gtk4 make deploy     # GTK4
SAL_USE_VCLPLUGIN=gen make deploy      # X11 pure
```

Check: sidebar controls visible and non-overlapping, resize works, settings dropdowns functional. If the backend is missing, LO silently falls back to default — verify visually.

## HTTP API

See [`API.md`](API.md) for the full HTTP API reference.

Key endpoints on `http://localhost:8766`:
- `GET /health` — health check (always on)
- `GET /api/config?module=X` — read config (requires `http.enable_config_api = true`)
- `POST /api/config` — write config (requires `http.enable_config_api = true`)
- `POST /api/debug` — debug actions: eval, call_tool, trigger, services (requires `debug.enable_api = true`)

> Both `/api/config` and `/api/debug` are **disabled by default**. Enable them in Options.
> `/api/config` handlers are dispatched on LibreOffice's main thread because
> both registry reads and writes use UNO.

Custom MCP endpoint presets live in `plugin/modules/mcp/__init__.py` (`PRESETS`)
and are **static lists**: adding a tool never adds it to a preset. The upstream
`writer-edit`/`writer-read` lists predate the fork tools; `table_get` was added
to `writer-read` and the fork formatting tools are available in the main tool
catalog, not through a dedicated preset. `writer-compact` and `all` are the
wildcard exceptions (family patterns, and `*` respectively), so new tools
are covered automatically; creating either preset also sets its flag
(`compact` / `open_documents`). A custom endpoint whose tool lines parse
to nothing is not registered at all (its routes 404) — that skip, and the
bad-path/disabled ones, now log a warning naming the endpoint instead of
passing silently. Creating a preset endpoint from the dialog appends it to
that pending list (visible and selected immediately; OK/Apply saves, Cancel
discards) instead of writing the registry right away — the immediate-write
path remains only as a fallback when the action runs outside a dialog (both
paths refuse duplicate paths, and registration deduplicates by path with a
warning, so an endpoint can never be registered twice). The
dispatch context lives in `framework.dialogs`, not `options_handler`: LO
loads the latter as a separate top-level component module, so globals there
are invisible to `plugin.*` importers (the first dialog-local attempt
silently fell back to immediate writes for exactly this reason).

The Mcp page button **Reset All Nelson Settings** (schema `confirm:` shown
by `options_handler`) first snapshots every changed key to
`~/nelson-config-backup-<timestamp>.json`, then
`ConfigService.reset_defaults()` writes manifest defaults back through the
LO registry update access — the dialog's own write path — with one batch
`config:changed`. That is the safe way to factory-reset Nelson: never edit
`registrymodifications.xcu` with external XML tools, and never combine that
with `unopkg remove` — LO's backend then rewrites the file and other LO
settings are lost (observed 2026-12-19: 714 registry items collapsed and the
profile looked freshly installed; recovery was restoring the pre-edit backup
byte-for-byte). HTTP port/host reset values apply only after toggling the
HTTP server or restarting LO.

A preset only curates `tools/list` — it is not a read-only/security boundary,
so dual-mode tools with `action="get"` were deliberately kept out of
`writer-read` (the same tool could also apply edits).

A custom endpoint with `open_documents: true` (checkbox in `module.yaml`,
ported from upstream `02fae7f`) advertises tools for the **union of the types
of all open documents**, not just the active one. Its tool lines still narrow
that union (`_allows()` accepts wildcards such as `table_*`), and with nothing
open it advertises only tools that need no document — **never every tool**.
`MCPProtocolHandler(open_documents=True)` uses
`get_mcp_schemas_for_types()`; the old fork's `/mcp/all` built-in route and
`expose_all` option are gone (`expose_all` is still read as a legacy alias in
saved configs). `ActiveDocumentWatcher.refresh()` (main thread) computes
`open_doc_types` from `desktop.getComponents()`; a change fires the same
`notifications/tools/list_changed` as an active-type switch, but only when an
endpoint uses `open_documents`. Note `tools_for_doc_types(None)` still means
*no* type filter — that is used by `GET /api/tools`, which deliberately lists
every tool — while the endpoint path above never passes an empty set through
it. `tools_for_doc_type(None)` returns only universal tools.
Execution is still gated by the **target** document's type (`_document`, else
active), so a visible tool for another open type returns `incompatible_doc_type`
when called without `_document` — the `initialize` instructions say so.

A custom endpoint with `compact: true` (issue #3; the `writer-compact`
preset sets it, and unlike the other presets it lists tool **families by
wildcard** so new Writer tools are covered automatically) advertises the
same tools with their **full original descriptions**, but for non-core
tools every `description` key inside `inputSchema` is omitted in
`tools/list` (`plugin/modules/mcp/compact.py`, applied in
`MCPProtocolHandler._mcp_tools_list`): parameter names, types, `required`
and `enum` survive, only the per-parameter prose goes — that prose, not
the tool descriptions, is most of a tool list's weight. The registered
schemas are never modified, so every other endpoint and `/api/tools`
stay full. The starter pack (`STARTER_PACK`: the `doc_*` entry tools,
`nav_outline`/`nav_tree`, `text_read`, `text_find`, `text_replace`,
`text_insert`, `text_set`) is exempt and listed complete, parameter
descriptions included, so core tools need no lookup. The repeated
`_document` description is stripped like any other and explained once
in the compact endpoint's `initialize` instructions instead. The real
`tool_info` tool (`plugin/modules/mcp/tools/`, `is_mutation = False`,
`doc_types = None`, `requires_doc = False`) is stripped from every
non-compact listing and uncallable there; on a compact endpoint the
protocol always adds it in full, even when the endpoint's tool lines
omit it. Without `names` it returns the tool tree grouped by
`tool_group()`; with names, the full original schemas in one call
(aliases resolved, unknown names reported per name). Measured on the
Writer registry: −37.6% of `tools/list` (≈9.1k tokens, `tool_info`
included; the `doc_*` entry tools are absent without UNO, so the LO
figure is slightly lower). An earlier revision that shortened tool
descriptions instead measured only −14.5% and was replaced.
Tests: `tests/test_mcp_compact_endpoint.py` (no smoke check yet — none
was run when this landed).
Config changes from the Options dialog reach the module in both shapes:
`ConfigService.set()` emits `key=`, `set_batch()` emits `changes=[...]`; the
MCP module handles both and re-registers custom endpoints when
`mcp.custom_endpoints` changes, so edits apply without a restart.
Tests: `tests/test_mcp_all_endpoint.py`, `tests/test_mcp_config_live.py`;
smoke check `open documents endpoint`.

## Verifying a change

Nelson runs inside LibreOffice, so a change is not verified until a real
LibreOffice has run it. `make test` covers pure-Python framework logic only —
run it (it must stay green), but it proves nothing about UNO behaviour.

```bash
make test        # fast, pure Python, never starts LibreOffice
make smoke       # installs the built .oxt, runs LO headless, drives it over MCP
make smoke-wbox  # the same checks against LO's real GUI in a wbox compositor
```

`soffice --headless` never starts the VCL event loop and has no Start Center,
so it cannot see anything that depends on either. `make smoke-wbox` runs the
same checks with the real GUI, offscreen. It is **not** a release gate — it
needs wbox installed — but it is the one to use for anything touching startup,
document activation or the main thread. It already shows a bug headless hides:
a tool called right after `doc_create` can still see the Start Center as the
current component (#34's family), so `doc-type filtering` and `deprecated
aliases` fail there and pass headless.

This does not mean headless cannot verify UNO mutations: `check_table_size` in
`scripts/smoke_test.py` runs all six Optimize Size actions and checks the live
table geometry over the UNO socket. The manual test also confirmed row sizing
changes with variable-length cell content; visual layout still requires a GUI.

`make smoke` is the one that can catch a real regression: it asserts the bugs
that actually shipped (#11 mutation classification and aliases, #19 save-as,
#20 doc_id, #22 change recording), checking the md5 of files on disk and the
live document through the UNO socket rather than the tool's own answer.
`scripts/release.sh` runs it as a hard gate. Add a check there whenever you fix
something a unit test cannot see — that is the whole point of it.
The smoke harness selects an available Python that can import `uno` for its
independent oracle (including `/usr/bin/python3` when the launch interpreter
does not include pyuno).

**Do not trust a tool's own response as proof.** Asking Nelson whether Nelson
worked is circular: if the bug is in how it reports state, the check cannot see
it. Verify against something outside the tool:

| what you changed | check it against |
|---|---|
| anything written to a file | the bytes on disk — `unzip -p f.xlsx xl/comments1.xml`, `unzip -p f.odt content.xml` |
| live document state | the UNO socket (below) — a process that is not Nelson |
| anything visual (layout, overlap, position) | `mcp__lo-wbox__screenshot`. A response saying `status: ok` cannot tell you an image overlaps the body text |
| anything at all | the **live** log, for errors it did not report to you |

### Reading live document state from outside

The dev instance accepts UNO connections on port 2002
(`--accept=socket,host=localhost,port=2002;urp;`). Any external process can
inspect the *same live objects* — useful for state Nelson exposes no tool for:

```python
import uno
local = uno.getComponentContext()
ctx = local.ServiceManager.createInstanceWithContext(
    "com.sun.star.bridge.UnoUrlResolver", local).resolve(
    "uno:socket,host=localhost,port=2002;urp;StarOffice.ComponentContext")
desktop = ctx.ServiceManager.createInstanceWithContext(
    "com.sun.star.frame.Desktop", ctx)
comps = desktop.getComponents().createEnumeration()
while comps.hasMoreElements():
    doc = comps.nextElement()
    print(doc.getURL(), doc.getPropertyValue("RecordChanges"))
```

### Logs

| File | Content |
|------|---------|
| `dev/lo-wbox/log/nelson.log` | **the live plugin log** when running under wbox — this is the one you want |
| `~/nelson.log` | plugin log for a *native* LO run. **Stale under wbox** — it keeps an old session's content and will happily answer "no errors" about a run that never happened |
| `~/soffice-debug.log` | LO internal errors |

`mcp__lo-wbox__nelson_log` reads the correct path. Empty log = `main.py` never
loaded = extension not installed (`make check-ext`).

## E4 confirmed fixes (25 Dec 2026)

Unknown MCP tool calls now return a structured `unknown_tool` error before document lookup. Config writes and resets report registry failures instead of emitting success diffs; reset uses the exact snapshot written to backup, and backup files are created exclusively with collision-resistant names. EventBus emits over a stable subscriber snapshot. Failed AsyncCallback initialization remains retryable. Custom MCP endpoint refresh registers replacements before removing stale routes to avoid a temporary 404. Regression tests: full pytest **687 passed**. Local `build_local.py` built and verified a 401-entry `build/nelson.oxt`; targeted headless smoke `unknown tool error` + `open documents endpoint` passed **3/3**, including clean log and same-path refresh/removal. B4 unmapped spans was live-confirmed and made fail-closed. See `dev/bugs/audit-2026-12-22.md`.

## E5 edge-case follow-up at upstream commit (26 Dec 2026)

Character-format tools preflight property availability across all targets and
report setter/reset failures explicitly; `/api/config` routes marshal registry
access to the LibreOffice main thread. The upstream commit added an early
range guard for unmapped spans; subsequent live verification and the unified
`offset_mapping_failed` contract are recorded below. At that commit, focused
tests passed **54** and full pytest passed **689**. Its B4 smoke had not yet
run. The debug API's raw eval/exec route remains disabled by default and out of
scope.

The subsequent B4 fix was verified on LibreOffice 24.2.7.2: fail-closed range
reads/writes cover nested tables and their parent table, and table-only,
repeated, multi-paragraph, consecutive, and merged-empty cases are checked by
an independent UNO oracle. Current full pytest: **700 passed**; targeted live
smoke: **3/3 passed**.
