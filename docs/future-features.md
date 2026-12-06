# Catatan pengembangan fork Tekno125/nelson-mcp

Dokumen ini mencatat dua hal: ringkasan pekerjaan yang sudah dilakukan pada
dokumen contoh, dan daftar fitur yang belum tersedia di Nelson beserta rencana
implementasinya. Semua perubahan harus dilakukan memakai tool MCP/UNO.
**Dilarang menyunting berkas `.docx`/`.odt` secara langsung.**

Catatan bug dan keterbatasan ada di `dev/bugs/README.md` — tidak dicampurkan
dengan daftar fitur di bawah.

## 1. Ringkasan pekerjaan yang sudah dilakukan

- Nomor soal pilihan ganda dan esai disatukan menjadi **1–30** tanpa mengubah
  urutan soal. Soal 1–25 adalah pilihan ganda, soal 26–30 adalah esai.
- Semua nomor soal diubah menjadi **numbering otomatis** Writer
  (`Numbering 123`/`WWNum1`), bukan teks ketikan.
- Pilihan jawaban A–E diubah menjadi **numbering huruf otomatis**
  (`Numbering ABC`), menggantikan teks "A. ", "B. ", dan seterusnya.
- Indentasi dijadikan acuan dari soal nomor 1: batas teks 7,51 mm dan first line
  −7,51 mm. Label nomor soal berada di 0 mm, teks soal mulai di 7,51 mm;
  label pilihan jawaban disejajarkan dengan teks soal, teks pilihan lebih
  masuk ke dalam.
- Spasi sebelum dan sesudah butir daftar dihapus (0 mm), lalu spasi sebelum
  setiap soal pilihan ganda dikembalikan menjadi **0,49 cm**.
- Tool baru di fork: `text_numbering` dan `text_paragraph` (menggantikan
  `text_indent`). Helper UNO bersama ada di `paragraph_support.py`.

## 2. Fitur yang belum ada dan akan dibuat

### 2.1 `table_border` — garis tepi dan bantalan sel tabel

**Status: sudah diimplementasikan** di
`plugin/modules/writer/tools/table_border.py`. `table_set` sebelumnya hanya
mengatur lebar tabel, perataan, lebar kolom, pengulangan baris judul, dan warna
latar; `style_set` juga belum memiliki properti garis tepi atau bantalan untuk
`CellStyles`.

Bentuk tool:

```
table_border
├─ table_name / locator
├─ sisi: [atas, bawah, kiri, kanan, dalam_horizontal, dalam_vertikal]
├─ lebar_mm, warna (#RRGGBB), gaya_garis
└─ bantalan_mm: {atas, bawah, kiri, kanan}   // target 0,2 cm
```

Implementasi UNO: properti tabel `TableBorder2` (struktur `BorderLine2`) serta
`TopBorderDistance`, `BottomBorderDistance`, `LeftBorderDistance`, dan
`RightBorderDistance` pada tabel/sel. Pengujian memakai `make smoke`, bukan
dengan mengubah `word/document.xml`.

### 2.2 Position pada numbering — pengaturan posisi label dan teks daftar

**Status: sudah diimplementasikan** di
`plugin/modules/writer/tools/numbering_position.py` sebagai tool terpisah
`text_numbering_position` (bukan grup di `text_numbering`), menyasar `style` +
`level` dengan `action: apply | get`. Perubahan ditulis ke `NumberingRules`
level lewat `uno.Any("[]com.sun.star.beans.PropertyValue", ...)`; konstanta
UNO diambil lewat `uno.getConstantByName`. `indent_at_mm` saja mempertahankan
posisi label absolut. Smoke check `check_numbering_position` membaca balik
properti level langsung dari dokumen hidup lewat soket UNO.

Menggantikan rencana `label_gap` yang lebih sempit. Sasaran adalah seluruh
halaman **Bullets and Numbering → Position** pada Writer:

```
Level              1–10        → level UNO 0–9 (dialog dikurangi 1)
Aligned at         0,64 cm     → aligned_at_mm
Alignment          Start       → alignment: start | center | end
Followed by        Tab stop    → followed_by: tab | space | nothing | newline
Tab stop at        1,27 cm     → tab_stop_at_mm
Indent at          1,27 cm     → indent_at_mm
```

Keputusan: tool terpisah `text_numbering_position` yang mengubah level
`NumberingRules` tanpa mengganti gaya numbering. Ini dipilih karena
`text_numbering` menyasar paragraf, sedangkan posisi adalah milik style.

Implementasi UNO: `PositionAndSpaceMode = LABEL_ALIGNMENT (1)`,
`FirstLineIndent` (selisih label terhadap teks), `IndentAt`,
`ListtabStopPosition`, `LabelFollowedBy` (LISTTAB=0, SPACE=1, NOTHING=2,
NEWLINE=3), dan `Adjust` dari `HoriOrientation`. Jangan memakai suntingan XML
sebagai jalan pintas.

**Catatan:** mengubah level numbering **sudah tersedia** lewat parameter
`level` pada `text_numbering` (0–9, sesuai level 1–10 di dialog). Tidak perlu
tool baru untuk itu.

### 2.3 Titik tab (tab stop) — perataan tanpa tabel tak terlihat

**Status: sudah diimplementasikan** di
`plugin/modules/writer/tools/tab_stops.py`. Satu panggilan menyasar satu
paragraf (`paragraph_index` atau `locator`); `action: set | add | remove | get`,
`remove` memakai indeks tab stop 0-based menurut urutan posisi. `set` dengan
`tabs: []` menghapus semua tab stop. Menyisipkan karakter `\t` tetap lewat tool
teks. Properti UNO `ParaTabStops` harus ditulis lewat
`uno.Any("[]com.sun.star.style.TabStop", ...)`; tuple biasa ditolak UNO.
Catatan: smoke check `check_tab_stops` di `scripts/smoke_test.py` memverifikasi
nilai langsung dari dokumen hidup lewat soket UNO.

Saat pengguna mengetik karakter Tab, kursor harus melompat ke titik tab sehingga
beberapa baris bisa ditulis sejajar tanpa membuat tabel tak terlihat.

Bentuk tool:

```
text_tab_stops
├─ action: set | add | remove | get
├─ paragraph_index / paragraph_indices / locator
└─ tabs: [
     {
       position_mm,
       align: left | center | right | decimal,
       fill_char: "." | "-" | "_" | <karakter kustom>,
       decimal_char: "," | "." | <karakter kustom>
     }
   ]
```

Empat jenis tab sesuai Writer: **kiri, tengah, kanan, desimal**. Karakter
pengisi bisa titik, garis, garis bawah, atau karakter kustom.

Implementasi UNO: properti paragraf `ParaTabStops`, berisi seq struct
`com.sun.star.style.TabStop` dengan field `Position` (1/100 mm), `Alignment`
(dari enum `TabAlign`: LEFT, CENTER, RIGHT, DECIMAL), `DecimalChar`, dan
`FillChar`. Menyisipkan karakter Tab itu sendiri sudah bisa lewat tool teks
dengan `\t`, jadi tidak perlu tool terpisah untuk penyisipan.

### 2.4 Konversi angka ketikan ke numbering otomatis dalam satu langkah

**Status: sudah diimplementasikan** di
`plugin/modules/writer/tools/numbering_convert.py` sebagai tool
`text_numbering_convert` (nama Inggris, tanpa alias Indonesia). Tool ini
menghapus prefix yang cocok dengan cursor UNO pada satu paragraf, lalu memasang
numbering; satu panggilan = satu undo context dari framework. Pola regex default
`^[0-9]+\.\s+` dan wajib diawali `^` serta tidak boleh mencocokkan string kosong.
Paragraf yang tidak cocok masuk `skipped` dan tidak diubah. Smoke check
`check_numbering_convert` membaca teks dan properti numbering dari dokumen hidup
lewat soket UNO, lalu membuktikan satu `doc_undo` memulihkan keduanya.

**Perhatian:** seluruh bagian yang cocok dengan `pattern` dihapus, jadi pola
kustom yang terlalu luas (mis. `^.+`) dapat menghapus seluruh teks paragraf.
Gunakan default yang sempit, periksa `converted`/`skipped` dengan `text_read`,
dan panggil `doc_undo` sebelum menyimpan bila hasilnya salah.

Rencana awal: dua langkah `text_replace` dengan regex `^\d+\. ` → `""`,
kemudian `text_numbering` dengan gaya dan nomor awal. Usulkan satu tool:

```
text_numbering_convert
├─ paragraph_index / paragraph_indices / locator
├─ pattern: "^[0-9]+\\.\\s+"
├─ style, start, level, continue_previous
└─ menghapus angka ketikan dan memasang numbering dalam satu transaksi undo
```

### 2.5 `text_paragraph` untuk sel tabel

**Status: sudah diimplementasikan** di `paragraph_support.py` dan
`tools/paragraph.py`. `text_paragraph` kini menerima `table` + `cell` (alias
`table_name`) dan `cell_paragraph` (0-based, default 0), atau locator
`table_cell:Table2.A2`. Logika `read_paragraph` dan properti UNO tidak berubah;
yang ditambahkan hanya resolusi target ke paragraf di dalam `XText` sel.
Target sel tidak bisa digabung dengan `paragraph_index`/`paragraph_indices`.
Smoke check `check_paragraph_cell` membaca properti paragraf sel langsung dari
dokumen hidup lewat soket UNO.

**Belum tercakup:** dukungan sel tabel ini **hanya untuk `text_paragraph`**.
`text_numbering`, `text_numbering_convert`, dan `text_tab_stops` masih menyasar
paragraf tubuh dokumen saja.

Rencana awal: `text_paragraph` hanya menerima indeks paragraf tubuh dokumen,
sehingga paragraf di dalam sel tabel belum bisa diakses lewat
`paragraph_index`.

### 2.6 Properti gaya tambahan

**Status: sudah diimplementasikan.** `style_props.py` kini mendukung:

- `ParagraphStyles`: `indent_before_text`, `indent_first_line` (mm, boleh
  negatif), `same_style_no_space`, `activate_page`;
- `CellStyles`: `border` (objek per sisi berisi `width_mm`, `color`,
  `line_style`), `padding` (objek per sisi dalam mm), dan `cell_background`
  (`#RRGGBB`, properti UNO `BackColor`).

`style_props` sekarang bisa memetakan satu nama ke beberapa properti UNO
(`MULTI`); `style_set` mengelompokkan lagi untuk `before`/`after`. `style_list`
menyentuh semua family sekali karena Writer membuat `CellStyles` secara lazy.
Probe UNO langsung membuktikan CellStyle memakai `TopBorder`/`BottomBorder`/
`LeftBorder`/`RightBorder` (menerima `BorderLine2`, termasuk `LineStyle`),
`TopBorderDistance` dll., dan `BackColor`. Smoke check
`check_style_set_extras` membaca balik gaya langsung dari dokumen hidup.

Rencana awal: perluas `style_props.py` dan skema `style_set` untuk garis tepi
dan bantalan sel (`CellStyles`), indentasi paragraf pada tingkat gaya
(`ParaLeftMargin`, `ParaFirstLineIndent`), `ParaContextMargin` dan
`ParaRegisterModeActive`.

### 2.7 Optimize Size pada tabel

**Status: sudah diimplementasikan** di
`plugin/modules/writer/tools/table_size.py` (header Apache-2.0 Tekno125).
Toolbar **Optimize Size** di Writer berisi **enam** perintah — bukan empat
(catatan awal yang hanya empat melupakan dua perintah `SetMinimal*`):

| Perintah toolbar | `action` | Perintah `.uno:` |
|---|---|---|
| Set Minimal Row Height | `minimal_row_height` | `.uno:SetMinimalRowHeight` |
| Set Minimal Column Width | `minimal_column_width` | `.uno:SetMinimalColumnWidth` |
| Set Optimal Row Height | `optimal_row_height` | `.uno:SetOptimalRowHeight` |
| Set Optimal Column Width | `optimal_column_width` | `.uno:SetOptimalColumnWidth` |
| Distribute Rows Evenly | `distribute_rows` | `.uno:DistributeRows` |
| Distribute Columns Evenly | `distribute_columns` | `.uno:DistributeColumns` |

```
table_size
├─ table_name
└─ action: minimal_row_height | minimal_column_width |
           optimal_row_height | optimal_column_width |
           distribute_rows | distribute_columns
```

`table_set(equal_columns=true)` tetap berfungsi seperti sebelumnya; keenam
perintah juga tersedia lewat satu `table_size` agar perilakunya identik dengan
toolbar.

Implementasi: **bukan properti UNO**. Introspeksi langsung membuktikan objek
baris Writer (`com.sun.star.text.TextTableRow`) hanya punya `Height`,
`IsAutoHeight`, `TableColumnSeparators`, dan `WidthType`; objek kolom Writer
tidak tersedia (`getColumns().getByIndex(0)` mengembalikan `None`). Properti
`OptimalWidth`/`OptimalHeight` memang ada di UNO, tetapi milik service
`com.sun.star.table.TableColumn`/`TableRow` (Calc), dan pemakaiannya pada Writer
menimbulkan `UnknownPropertyException`. `IsAutoHeight` juga bukan pengganti
perintah sekali jalan "Optimal Row Height".

Karena itu `table_size` memakai `DispatchHelper.executeDispatch()` pada frame
dokumen, seperti tombol toolbar. Selection harus berupa `XTextTableCursor`
yang dicakupkan ke seluruh tabel (`A1:<sel_terakhir>`):
`controller.select(table)` menghasilkan `SwXTextRanges` dan dispatch tidak
berubah apa pun. Selection lama disimpan dan dipulihkan setelah dispatch.
Perintah ini juga bekerja pada tabel irregular — sel terakhir dipilih dari
`table.getCellNames()` (baris/kolom maksimum, nama bertitik dari split tetap
bisa dipakai).

Respons memuat `geometry_before`/`geometry_after` (tinggi baris dalam mm,
flag auto-height, separator kolom) dan `changed`. Unit test:
`tests/test_table_size_tools.py`. Smoke check `check_table_size` membaca
tinggi/separator dari dokumen hidup lewat soket UNO: `distribute_rows` harus
merata, `optimal_*`/`minimal_*` harus mengubah geometry,
`distribute_columns` harus meratakan separator, dan aksi tidak valid ditolak.
Jangan menyunting XML tabel secara langsung.

### 2.8 Alignment vertikal sel tabel

**Status: sudah diimplementasikan.** `table_set` menerima parameter
`vertical: top | center | bottom` dan menulis properti `VertOrient` ke semua
sel. Konstanta diambil lewat `uno.getConstantByName` dari
`com.sun.star.text.VertOrientation` (`TOP=1`, `CENTER=2`, `BOTTOM=3`), dengan
angka yang terdokumentasi sebagai fallback. Nilai di luar enum ditolak oleh
skema tool.

Tool baru `table_get` (`tools/table_get.py`, header Apache-2.0 Tekno125)
membaca balik bentuk dan layout tabel: jumlah baris/kolom, `cell_names` untuk
tabel irregular, `width_mm`, alignment horizontal, `repeat_header`,
`header_rows`, `bg_color`, serta ringkasan alignment vertikal
(`top | center | bottom | mixed`). `include_cells=true` menambahkan daftar
`{cell, vertical}` per sel. Tool ini **tidak** menggabungkan garis tepi dan
bantalan — untuk itu tetap pakai `table_border(action="get")`.

Smoke check `check_table_get_vertical` menulis lewat `table_set`, membaca
lewat `table_get`, dan memverifikasi `VertOrient` tiap sel langsung dari
dokumen hidup lewat soket UNO (2 untuk `center`, 3 untuk `bottom`).
Rencana awal: tambahkan `table_align` atau perluas `table_set` dengan
parameter `vertical`, diterapkan ke semua sel.

### 2.9 Merge dan split sel tabel

**Status: sudah diimplementasikan.** Tool baru `table_cells`
(`tools/table_cells.py`, header Apache-2.0 Tekno125) menangani merge dan split;
`table_structure` tetap hanya menambah/menghapus baris atau kolom.

```
table_cells
├─ table_name
├─ action: merge | split
├─ cells: ["A1", "B1"] atau range: "A1:B2" (persis satu, tidak boleh keduanya)
├─ count: jumlah pecahan untuk split (default: 2, 2..20; hanya untuk split)
└─ direction: horizontal | vertical (wajib untuk split)
```

Pembagian tanggung jawab: Writer/UNO menangani perubahan struktur dan nama sel
turunan lewat `XTextTableCursor.mergeRange()` dan `splitRange(nCount,
bHorizontal)`. Kode kita memilih dan memvalidasi rentang, lalu mengembalikan
`cells_before`, `cells_after`, `added`, dan `removed` dari `getCellNames()`
(nama hasil split tidak di-hardcode).

Validasi ketat: semua sel harus ada di tabel dan himpunannya tepat membentuk
kotak; celah, bentuk L, dan nama sel hasil split/merge yang bertitik
(mis. `B2.1.1`) ditolak dengan kode `cell_not_found` atau `non_rectangular`.
`count`/`direction` ditolak untuk `merge`; `range` dan `cells` tidak boleh
digabung. Sebelum mutasi, `cursor.getRangeName()` harus sama dengan
`<kiri-atas>:<kanan-bawah>`, supaya `mergeRange()` tidak salah sasaran.

Arah `direction` mengikuti dialog **Split Cells** di Writer: `horizontal`
memotong melintang sehingga menambah **baris**, `vertical` menambah **kolom**.
Ini juga sesuai implementasi LibreOffice: `SwXTextTableCursor::splitRange()`
melempar `!Horizontal` sebagai `bVert` ke `SwDoc::SplitTable()`; `bVert=true`
memanggil `SplitCol`, `!bVert` memanggil `SplitRow`. Perlu dicatat bahwa prosa
di `XTextTableCursor.idl` menyatakan sebaliknya — help dialog dan source C++
yang dipakai, lalu dibuktikan oleh smoke check terhadap dokumen hidup.

Opsi **Into equal proportions** pada dialog tidak tersedia lewat
`splitRange()` (flag `bSameHeight` tidak diekspos; `TableColumnSeparators`
juga hanya valid bila semua baris berstruktur sama), jadi **sengaja tidak
diimplementasikan di v1**. Respons split memuat `note` yang menjelaskan hal ini.

Unit test: `tests/test_table_cells_tools.py`. Smoke check
`check_table_cells_merge_split` memverifikasi dari soket UNO bahwa merge
mengurangi jumlah nama sel dan mempertahankan kedua teks, split horizontal
menambah baris, split vertikal menambah sel di baris yang ditarget, tabel
irregular masih bisa ditarget `table_structure`, dan rentang tidak valid
ditolak. `count` berarti **jumlah total pecahan** seperti di dialog Writer:
`count=2` menghasilkan dua sel, karena UNO menerima `count-1`
(`splitRange` menghitung sel baru yang ditambahkan, bukan total). `getColumns()`
pada tabel irregular tetap menghitung baris pertama, jadi check membandingkan
nama sel, bukan `getColumns()`.

Rencana awal (dipertahankan sebagai catatan): `mengulang per tabel bila beberapa
tabel terlibat` belum didukung — satu panggilan `table_cells` menarget satu
tabel.

### 2.10 Posisi sisipan baris dan kolom

**Status: sudah diimplementasikan.** `table_structure` menerima
`position: above | below | before | after` untuk `action="add"`, dipakai
bersama `at_index` **atau** nama sel (`cell`, mis. `"B1"`). `above/below`
hanya untuk baris, `before/after` hanya untuk kolom; `below/after` menjadi
`at_index + 1`. Tanpa `position`, `at_index` tetap berarti "sisip sebelum
indeks" dan tanpa `at_index` tetap menambah di akhir, jadi alias lama tidak
berubah. `position` ditolak untuk `delete`; penghapusan kini juga boleh
menarget `cell` sebagai pengganti `at_index`.

Target sel diresolusi dari enumerasi sel asli lewat `group_cell_names`, supaya
sel merge/split tidak menggeser indeks (kasus #45). Hasil menyertakan
`effective_index`. Smoke check `check_table_structure_position` menyisip baris
dan kolom, lalu memeriksa isi tabel dan jumlah baris/kolom dari dokumen hidup
lewat soket UNO.

Rencana awal: tambahkan parameter `position: above | below | before | after`
yang dipakai bersama `at_index` atau nama sel, lalu diterjemahkan ke indeks
sisipan UNO. `above/below` dipakai untuk baris, `before/after` untuk kolom.

### 2.11 Formatting karakter langsung: underline, strike, sub/sup, highlight, clone, clear

**Status: sudah diimplementasikan** di
`plugin/modules/writer/tools/char_format.py`; helper bersama di
`plugin/modules/writer/char_format_support.py`. Keputusan: **UNO langsung**,
bukan HTML. Menulis ulang HTML memang bisa memetakan `<u>`, `<s>`, `<sub>`,
`<sup>` dan `background-color`, tetapi itu menimpa teks pada range dan bisa
kehilangan komentar/field di dalamnya.

Bentuk tool:

```
text_char_format
├─ action: apply | remove | get
├─ locator / paragraph_index / paragraph_indices   (seluruh paragraf)
│  atau start + end                                 (offset karakter global)
└─ properties: {
     underline: "single" | "double" | ... | {style, color:"#RRGGBB"},
     strike:    "none" | "single" | "double" | "bold" | "slash" | "x",
     script:    "none" | "super" | "sub",
     highlight: "#RRGGBB" | "none"
   }

text_clone_format
├─ source: {locator/paragraph_index | start+end}
└─ targets: [ {locator/paragraph_index | start+end}, ... ]

text_clear_format
├─ locator / paragraph_index / paragraph_indices / start+end
└─ include_paragraph: true   // opsional, reset Para* juga
```

Implementasi UNO: `CharUnderline` (+`CharUnderlineHasColor`/`Color`),
`CharStrikeout`, `CharEscapement` + `CharEscapementHeight` (preset Writer:
33/−8 dengan tinggi 58), dan **`CharHighlight`** — bukan `CharBackColor`,
karena yang diinginkan tombol *Character Highlighting Color* di Writer dan
kompatibilitas Word. `remove`/`clear` memakai
`XPropertyState.setPropertyToDefault()`. `text_clone_format` hanya menyalin
properti yang berstatus `DIRECT`/`AMBIGUOUS`, supaya properti yang diwariskan
style tidak berubah menjadi hard attribute di target. Tes Python murni ada di
`tests/test_char_format_tools.py`; smoke check `check_char_format` membaca
langsung properti dari dokumen hidup lewat soket UNO, memeriksa format tidak
bocor ke luar range, dan membuktikan `action="get"` tidak menyalakan change
recording.

## 3. Alur kerja wajib

Setiap fitur baru: tool baru di `tools/` → tes Python murni di `tests/` →
`python scripts/generate_manifest.py` → `python scripts/build_oxt.py` →
pasang `.oxt` → restart LibreOffice → uji ulang lewat MCP.
