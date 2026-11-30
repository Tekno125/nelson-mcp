# Bug-probe results — fork validation gaps

Ditemukan 28 Nov 2026 oleh `tests/test_fork_bug_probes.py`. Probe dijalankan
sekali tanpa penanda: 3 regression test lolos, 5 probe gagal. Kelima probe
sudah diperbaiki dan kini menjadi regression test; `pytest` saat ini
**428 passed**. Riwayat bug tetap dicatat di bawah.

## Status perbaikan (28 Nov 2026)

- **Fixed #1–#5 (test):** `mm_to_hmm` menolak nilai negatif; `border_color()`
  menolak warna asing; `target_indices()` menolak indeks negatif; dan
  `table_border` tidak menyentuh border bila hanya padding yang dikirim.
- **Fixed (live):** `get_page_for_paragraph()` memakai sel pertama tabel;
  `text_numbering` menolak `start` + `continue_previous`; locator ke objek
  bukan paragraf kini menghasilkan error bersih (juga di `text_paragraph`);
  `line_spacing_change()` menolak nilai negatif; pembulatan dibuat 1 desimal.
- **Masih terbuka:** jebakan cache `batch_execute` (sudah didokumentasikan di
  `AGENTS.md`) dan fallback garis dalam di LibreOffice lama (tidak bisa diuji
  dengan LibreOffice terpasang).

## Putaran review kedua (28 Nov 2026)

Test baru: `tests/test_fork_suspected_bugs.py`.

**Terkonfirmasi bug — sekarang FIXED:**

- **#6 Preset `line_spacing` + `value` salah arti.**
  Dulu `line_spacing_change(None, {"mode":"double","value":5})` menghasilkan
  `Height=500` (proportional 500%). Sekarang kombinasi itu **ditolak** dengan
  error `value is not used with preset line spacing mode 'double'`, dan
  deskripsi `text_paragraph` menyatakan aturan tersebut. Update `value`-saja
  tanpa `mode` tetap memakai perilaku lama. Lihat
  `test_preset_line_spacing_with_value_is_rejected`.
- **#7 `level`/`start` non-numerik menimbulkan ValueError mentah.**
  Sekarang `TextNumbering.execute(..., level="abc")` / `start="abc"`
  mengembalikan `status: error`, `retryable: false`. Lihat
  `test_numbering_rejects_non_numeric_level_cleanly` dan
  `test_numbering_rejects_non_numeric_start_cleanly`.

Penanda `xfail(strict=True)` sudah dihapus dari ketiga test tersebut.

**Ternyata bukan bug:**

- Proportional 100% dan `single` memiliki representasi UNO yang sama
  (`Mode=0, Height=100`). `describe_line_spacing()` mengembalikan `single`,
  tetapi tidak ada informasi yang hilang. Lihat
  `test_proportional_100_and_single_share_the_same_uno_representation`.

**Keterbatasan / belum terkonfirmasi (test lulus, mendokumentasikan perilaku):**

- `table_border(action:"get")` hanya membaca sel pertama.
- Tabel di frame/header tidak ditemukan `find_table_paragraph_index()`.
- `get_page_for_paragraph()` mengembalikan `1` untuk indeks invalid.
- Risiko cursor tertinggal di sel tabel **tidak berhasil direproduksi** lewat
  tool yang tersedia; alur normal `nav_resolve` → `nav_page_objects` tetap
  berhasil dan cursor kembali ke paragraf tubuh.

## Terkonfirmasi oleh test

### 1. `width_mm` negatif diterima

- Probe: `test_probe_negative_border_width_rejected`
- Aktual: `table_border.build_line(-1, ...)` menghasilkan `LineWidth = -100`.
- Dampak: nilai negatif dikirim ke UNO; perilaku tergantung LibreOffice.
- Perbaikan usulan: tolak `width_mm < 0` di `build_line`/`execute`.

### 2. `padding_mm` negatif diterima

- Probe: `test_probe_negative_padding_rejected`
- Aktual: `table_border.padding_values(-2, None)` menghasilkan `-200`.
- Dampak: jarak tepi sel negatif.
- Perbaikan usulan: tolak nilai negatif di `padding_values`, termasuk tiap sisi
  pada objek `padding`.

### 3. Warna yang tidak dikenal diam-diam jadi hitam

- Probe: `test_probe_unknown_color_rejected`
- Aktual: `_parse_color("rebeccapurple")` mengembalikan `None`, lalu
  `build_line` memakai `0` (hitam).
- Dampak: salah ketik warna tidak dilaporkan; hasilnya hitam.
- Perbaikan usulan: kembalikan error bila string bukan `#RRGGBB` dan bukan
  nama yang dikenal.

### 4. `paragraph_index` negatif diterima

- Probe: `test_probe_negative_paragraph_index_rejected`
- Aktual: `paragraph_support.target_indices({"paragraph_index": -1})`
  mengembalikan `[-1]`; `find_paragraph_element` lalu mengambil elemen dari
  belakang daftar.
- Dampak: `paragraph_index:-1` diam-diam menyasar paragraf terakhir.
- Perbaikan usulan: tolak indeks negatif di `target_indices`.

### 5. `padding_mm` saja tetap mengapply border

- Probe: `test_probe_padding_only_does_not_apply_border`
- Aktual: `table_border(table_name=..., padding_mm=2)` memanggil
  `setPropertyValue("TableBorder2", ...)` dengan border default 0,5 mm hitam.
- Dampak: pengguna yang hanya ingin bantalan sel tanpa sadar mendapat garis.
- Catatan: ini bisa juga dianggap desain yang disengaja, bukan bug murni.
  Perlu keputusan: apakah `action: apply` tanpa argumen border boleh
  menyentuh border, atau harus ada `sides: []` / `apply_border: false`.

## Terkonfirmasi langsung di Writer (28 Nov 2026)

- **Tabel di halaman 2 dilaporkan halaman 1.** Dokumen 72 paragraf: paragraf 60
  resolve ke `page: 2`, tabel di indeks 71 resolve ke `page: 1`, dan
  `nav_page_objects(page:1)` mengembalikan tabel itu sedangkan `page:2`
  mengembalikan `tables: []`. Penyebabnya `get_page_for_paragraph()` memanggil
  `getStart()` pada elemen tabel yang bukan text range, lalu `except` fallback
  ke halaman 1.
- **`start` + `continue_previous: true` diam-diam mengabaikan `start`.**
  Apply `start:10`, lalu apply ulang `start:3, continue_previous:true`:
  `NumberingStartValue` menjadi `-1` dan `ParaIsNumberingRestart=false`.
  Tidak ada error/peringatan bahwa `start` diabaikan. (Nilai lama tidak
  tertinggal, jadi hanya masalah komunikasi, bukan nomor bocor.)
- **Locator ke objek bukan paragraf menghasilkan error mentah.**
  `text_numbering(locator:"paragraph:71", action:"apply")` pada indeks yang
  berisi tabel melempar `execution_error` dengan pesan
  `Couldn't convert <traceback object ...> to a UNO type; ... 'traceback'
  object has no attribute 'getTypes'`. `action:"get"` pada indeks yang sama
  justru mengembalikan `status: ok` dengan semua properti `null` — menyesatkan.
- **`line_spacing` negatif diterima.**
  `text_paragraph(paragraph_index:2, line_spacing:{mode:"at_least",
  value:-5})` mengembalikan `status: ok` dengan `value: -5`. Tidak ada
  validasi.

## Regression test (lolos, bukan bug)

- `test_table_delete_falls_back_to_body_text` — fallback `getText()` sudah benar.
- `test_find_table_paragraph_index_uses_body_enumeration` — deteksi tabel lewat
  enumerasi body sudah benar.
- `test_table_border_get_reads_table_border2` — `get` sudah membaca
  `TableBorder2` tingkat tabel.

## Masih belum teruji

- Garis dalam (`horizontal`/`vertical`) pada fallback per-sel di LibreOffice
  lama, karena sel tidak punya properti `HorizontalBorder`. LibreOffice yang
  terpasang sekarang mendukung `TableBorder2`, jadi fallback tidak pernah
  dipakai.
- Jebakan cache: `nav_*` di dalam satu `batch_execute` melihat paragraph range
  sebelum batch. Sudah diamati dalam uji sebelumnya dan dicatat di
  `AGENTS.md`, tapi belum dibuat test otomatis.

Pembulatan `0,49 mm` / `1,99 mm` sudah diperbaiki dengan pembulatan 1 desimal.

## Deskripsi tool kurang jelas (bukan bug runtime)

AI memanggil `text_insert_batch` hanya dengan `paragraphs`, tanpa target, dan
mendapat `Provide locator or paragraph_index`. Tool bekerja sesuai kode,
tetapi deskripsi/schema tidak menyatakan bahwa target wajib. Sudah diperbaiki
**teks deskripsi saja** (tanpa mengubah `required`, pesan error, atau logika)
untuk semua tool yang memakai `_resolve_para_index()`:

`text_insert`, `text_set`, `text_set_style`, `text_delete`, `text_duplicate`,
`nav_heading_clone`, `text_insert_batch`, dan `equation_insert` (yang juga
menerima `table_name` + `cell`).

Untuk dokumen baru, contoh pemakaian yang benar:

```
text_insert_batch(paragraphs: [...], paragraph_index: 0, position: "before")
```

Atau untuk mengganti seluruh dokumen:

```
text_apply_range(target: "full", content: "...")
```
