# Fitur mendatang (fork Tekno125/nelson-mcp)

Catatan fitur yang belum ada di Nelson saat ini. Semua harus diimplementasikan
melalui UNO/tool MCP — **jangan menyunting XML `.docx`/`.odt` langsung**.

## 1. `table_border` — garis dan padding sel tabel

**STATUS: tidak ada tool.** `table_set` hanya mengatur lebar, alignment, lebar
kolom, header berulang, dan `bg_color`. `style_set` juga tidak memiliki properti
border/padding untuk `CellStyles`.

Usulan:
```
table_border
├─ table_name / locator
├─ sides: [top, bottom, left, right, inner_horizontal, inner_vertical]
├─ width_mm, color (#RRGGBB), line_style
└─ padding_mm: {top, bottom, left, right}   // target 0,2 cm dari permintaan
```
Implementasi UNO: properti tabel `TableBorder2` (strukt `BorderLine2`) dan
`TopBorderDistance`, `BottomBorderDistance`, `LeftBorderDistance`,
`RightBorderDistance` pada sel/table. Perlu diuji lewat `make smoke`, bukan
dengan memodifikasi `word/document.xml`.

## 2. `text_numbering.label_gap` — jarak nomor ke teks list

Saat ini jarak label–teks hanya bisa didekati dengan mengatur `indent.before_text`
dan `indent.first_line` lewat `text_paragraph` (contoh: teks 12 mm, first line
−4,49 mm → label di 7,51 mm).

Usulan parameter baru pada `text_numbering`:
```
label_gap_mm       // jarak label ke teks
aligned_at_mm      // posisi label dari margin
indent_at_mm       // posisi teks
label_followed_by: tab | space | nothing
```
Implementasi UNO: level `NumberingRules` → `LabelFollowedBy`,
`ListtabStopPosition`, `FirstLineIndent`, `IndentAt`, `SymbolTextDistance`,
`PositionAndSpaceMode`. Hindari fallback ke edit XML.

## 3. Konversi angka manual → numbering otomatis (satu langkah)

Saat ini butuh dua langkah: `text_replace` regex `^\d+\. ` → `""`,
lalu `text_numbering` dengan style/start. Usulkan tool:
```
text_numbering_convert
├─ paragraphs / locator
├─ pattern: "^[0-9]+\\.\\s"
├─ style, start, level
└─ hapus literal angka + pasang numbering dalam satu transaksi/undo
```

## 4. `text_paragraph` untuk sel tabel

`text_paragraph` saat ini hanya menerima indeks paragraf body; paragraf di dalam
sel tabel tidak bisa diakses lewat `paragraph_index`. Usulan dukungan locator
`table_cell:Table2.A2` atau parameter `table` + `cell`.

## 5. Bridge npx / stdio untuk Nelson

Nelson adalah server HTTP/SSE di dalam LibreOffice (`/mcp`, `/sse`, port 8766),
bukan server stdio, sehingga tidak bisa dijalankan dengan `npx nelson-mcp`.
Workaround sementara: `npx -y mcp-remote http://localhost:8766/sse`.
Usulan: paket npm resmi yang membungkus bridge stdio→HTTP atau mode
`--stdio` pada launcher, tanpa mengubah arsitektur UNO di dalam LO.

## 6. Eksposur style properti tambahan

Perluas `style_props.py` (dan schema `style_set`) untuk:
- border/padding sel (`CellStyles`),
- indent paragraf tingkat style (`ParaLeftMargin`, `ParaFirstLineIndent`),
- `ParaContextMargin` dan `ParaRegisterModeActive`.

Semua perubahan di atas harus mengikuti alur: tool baru di `tools/` → tes
pure-Python di `tests/` → `python scripts/generate_manifest.py` →
`python scripts/build_oxt.py` → deploy `.oxt` → restart LibreOffice.
