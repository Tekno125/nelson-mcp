# Analisis `text_find` / `text_apply_range`

Tanggal analisis: 2026-12-10  
Branch: `main`  
Commit yang diperiksa: `b16dd9ef53ed3f37ababa098bf0b14f5f7795d1d`

## Ringkasan

Bug koordinat utama tampaknya sudah ditangani untuk teks body dan teks dalam tabel. Implementasi sekarang memiliki pemetaan offset dua arah yang membedakan teks body, sel tabel, tabel bertingkat, equation, dan tracked deletion.

Risiko utama yang belum cukup dipastikan adalah **penggantian berulang dengan `all_matches=true` saat `record_changes=true`**. Kode juga belum memiliki pemeriksaan `expect` sebelum penggantian range.

## Temuan kode saat ini

### 1. Offset pencarian sudah didukung

`find_text_ranges()` sekarang menghitung offset match melalui `ops.body_offset()` yang menjadi peta document-wide. Untuk match di tabel, fungsi juga mengembalikan metadata:

- `in_table`
- `table`
- `cell`
- `cell_start`
- `cell_end`

Implementasi: `plugin/modules/writer/format_support.py`, fungsi `find_text_ranges()`.

### 2. Offset range sekarang memakai pemetaan yang sama

`get_text_cursor_at_range()` memakai `body_offsets()` dan `position_at()` untuk mengubah `start/end` document-wide menjadi posisi UNO.

Untuk offset yang terletak di sel tabel, pemetaan dapat turun ke teks sel atau tabel bertingkat; jika kedua ujung berada pada XText yang berbeda, implementasi memakai fallback menjaga tabel utuh.

Implementasi: `plugin/modules/writer/ops.py`, khususnya:

- `get_text_cursor_at_range()`
- `body_offsets()`
- `_break_width()`
- `body_offset()`
- `position_at()`
- `_point_in_cell()`

### 3. Lebar pemisah paragraf diukur dari dokumen

Kode tidak lagi mengandalkan asumsi bahwa setiap pemisah paragraf selalu terdiri atas dua karakter. Lebar pemisah diukur melalui posisi cursor untuk mengakomodasi perbedaan antara build LibreOffice yang melaporkan `\r\n` dan `\n`.

Fungsi terkait: `_break_width()` di `plugin/modules/writer/ops.py`.

### 4. Tracked change diperlakukan sebagai bagian koordinat

Offset pencarian mencakup teks yang masih tersimpan sebagai tracked deletion. Match semacam itu diberi `in_deletion: true` agar pemanggil tahu teks tersebut bukan teks final yang dilihat pengguna.

Implementasi: `find_text_ranges()` dan `tracked_text.in_deletion()`.

### 5. Penggantian karakter saat tracking aktif sudah memiliki jalur aman

`replace_preserving_format()` mendeteksi `RecordChanges` dan mengganti seluruh target dalam satu operasi UNO, bukan karakter-per-karakter. Ini dimaksudkan untuk mencegah deleted text berubah posisi atau menghasilkan teks seperti `Deltandses`.

Implementasi: `plugin/modules/writer/format_support.py`, fungsi `replace_preserving_format()`.

### 6. Range hasil pencarian tabel sudah memiliki regression smoke test

Smoke test terbaru mencakup:

- find range di sel tabel;
- range read dari offset tersebut;
- range write ke sel yang tepat;
- character formatting pada teks di sel;
- sel yang digabung;
- tracked deletion dalam sel;
- offset setelah tabel, equation, dan tracked change;
- offset multi-paragraf dengan 
- `text_find(start=...)`.

Test: `scripts/smoke_test.py`, fungsi `check_cell_range_offsets()`, `check_cell_range_offsets_edge_cases()`, `check_ranges_follow_text_find()`, dan `check_range_offsets_plain()`.

## Apa yang perlu masih diperiksa

### A. Replace-all saat change tracking aktif

`target="search"` dengan `all_matches=true` mencari hasil lalu menggantikannya berulang dengan `_preserving_search_replace()` atau `apply_content_at_search()`.

Risiko:

- match lama dapat masih ada sebagai tracked deletion;
- hasil pencarian berikutnya dapat berubah setelah penggantian sebelumnya;
- offset atau live-text tidak selalu mengikuti state accepted/original/marked;
- replacement yang sama dapat ditemukan/diedit ulang;
- loop dapat berhenti pada batas 200 hit, tetapi bukan pada stabilitas posisi atau teks.

File:

- `plugin/modules/writer/tools/content.py`, `_preserving_search_replace()`;
- `plugin/modules/writer/format_support.py`, `apply_content_at_search()`.

Cek yang harus dilakukan:

1. Gunakan dokumen multi-paragraf dengan empat occurrence yang sama.
2. Aktifkan `record_changes: true`.
3. Panggil `text_apply_range(target="search", search="X", content="Y", all_matches=true)`.
4. Pastikan jumlah hasil persis 4.
5. Pastikan tidak ada occurrence `X` tersisa pada accepted view.
6. Pastikan tepat 4 pasangan deleted/inserted, bukan ratusan change records.
7. Ulangi dengan replacement lebih panjang dan lebih pendek.
8. Ulangi untuk teks di dua sel tabel yang berbeda.
9. Ulangi dengan mixed plain text dan word yang memuat formatting berbeda.

Harapan: loop berhenti setelah semua occurrence final diganti dan tidak ada `X` lama yang diproses ulang.

### B. Offset stale setelah beberapa edit

Test satu kali dari satu range yang baru ditemukan belum membuktikan bahwa sederetan range lama aman setelah edit sebelumnya.

Cek:

1. Cari semua match dan simpan offset dari respons `text_find`.
2. Terapkan penggantian pada offset pertama dari kiri ke kanan.
3. Terapkan offset kedua dari snapshot lama.
4. Ulangi dengan replacement yang lebih pendek dan lebih panjang.
5. Ulangi dengan change tracking aktif.
6. Bandingkan posisi akhir lewat `text_find(search="...")` dan `text_get_range()`.

Harapan: edit kedua tidak mengenai teks lain atau menghasilkan perubahan pada offset yang salah.

Bila workflow memerlukan beberapa edit sekaligus, sebaiknya default aman adalah **cari lagi setelah setiap edit** atau terapkan edit dari offset terbesar ke terkecil lalu cari ulang.

### C. Fallback lintas XText

Ada dua area yang masih perlu diuji lebih luas:

- tabel dalam tabel;
- range yang ujungnya berada pada dua tabel atau sel yang berbeda;
- equation atau embedded object yang ada di dalam/di dekat range;
- merge/split yang membuat nama dan jumlah sel berubah.

Harapan: range lintas konteks harus jelas—menerapkan edit pada satu sel atau menolak range lintas XText—bukan diam-diam mengedit teks lain.

### D. Kondisi end boundary dan range kosong

Cek batas setengah terbuka `[start, end)`:

- `start=end`;
- start pada akhir paragraf;
- end pada awal paragraf;
- range yang hanya berisi pemisah paragraf;
- range pada awal atau akhir tabel;
- range pada posisi yang tepat sebelum/sesudah equation;
- range pada akhir dokumen.

Harapan: tidak ada satu karakter atau object yang salah ikut terambil/dihapus.

### E. Parameter yang berbeda dengan laporan

Laporan lama menyebut `all=true`, sedangkan API saat ini menggunakan `all_matches=true` pada `text_apply_range`. Periksa juga apakah klien lama mengirim nama lama atau parameter yang diabaikan.

Validasi parameter seharusnya:

- menolak `all=true` sebagai parameter asing;
- menggunakan `all_matches` sebagai nama resmi;
- tidak menganggap penggantian berhasil berdasarkan count saja;
- mengembalikan count dan hint yang akurat.

## Gap implementasi yang disarankan

### 1. Safety check `expect`

Tambahkan parameter opsional pada `target="range"`, misalnya:

```json
{
  "target": "range",
  "start": 120,
  "end": 126,
  "content": "replacement",
  "expect": "original"
}
```

Implementasi harus:

1. Membaca teks live pada `[start, end)` sebelum edit.
2. Membandingkannya dengan `expect`.
3. Menolak edit bila tidak cocok.
4. Meminta pencarian ulang offset bila perubahan/dokumen lain terjadi.

Ini akan mencegah edit ke posisi yang salah akibat offset stale.

### 2. Batas dan guard replace-all

Tambahkan guard yang tidak hanya menghitung operation count:

- rekam signature offset/teks sebelum loop;
- hentikan bila posisi hasil pencarian tidak berubah;
- hentikan bila search string ditemukan tetapi masih memiliki state yang sama persis;
- atur batas konfigurasi, bukan hanya hardcoded 200;
- hentikan bila jumlah match berubah secara tidak wajar;
- jangan menghitung tracked deletion sebagai occurrence final.

### 3. Konvensi koordinat terdokumentasi

Dokumentasi tool sebaiknya menyatakan eksplisit:

- offset 0-based;
- range setengah terbuka `[start, end)`;
- dihitung dari live document cursor state;
- tracked deletion ikut dihitung pada offset pencarian;
- equation/anchor objek tidak menambah karakter;
- pemisah paragraf dihitung sesuai width yang diukur dari dokumen;
- offset range tidak otomatis valid setelah dokumen diedit;
- hasil dari tabel menyertakan document-wide dan cell-relative offset.

### 4. Response lebih aman untuk find-then-replace

Pertimbangkan menambahkan pada hasil `text_apply_range(target="range")`:

- `before` fragment;
- `after` fragment;
- `expected` fragment;
- `changed` boolean;
- `matched_expect` boolean;
- `document_revision` atau token snapshot;
- `table`, `cell`, dan lokasi yang diedit.

## Checklist regresi live yang direkomendasikan

### Checklist minimum

- [ ] Plain text, satu paragraf.
- [ ] Plain text, banyak paragraf.
- [ ] Teks sebelum dan sesudah table.
- [ ] Teks dalam tiap sel tabel.
- [ ] Tabel bertingkat.
- [ ] Sel merge.
- [ ] Equation sebelum range.
- [ ] Equation di dalam range.
- [ ] Tracked deletion sebelum range.
- [ ] Tracked deletion di dalam range.
- [ ] Tracked insertion sebelum range.
- [ ] Change tracking on/off.
- [ ] Replacement panjang dan pendek.
- [ ] Replace one dan replace all.
- [ ] Beberapa edit menggunakan hasil `text_find` lama.
- [ ] `text_find(start=...)` tepat pada match.
- [ ] Range lintas cell ditolak atau ditangani konsisten.
- [ ] Jumlah tracked change masuk akal.
- [ ] `text_find` tetap mengembalikan `ranges`, bukan `matches`.
- [ ] Dokumentasi key `ranges` eksplisit.

### Checklist smoke test baru

Tambahkan di `scripts/smoke_test.py`:

```python
def check_tracked_replace_all_stability(h):
    # Buat beberapa occurrence yang identik.
    # Aktifkan change tracking.
    # Jalankan target='search', all_matches=true.
    # Verifikasi count, accepted text, dan jumlah redlines.
```

Tambahkan juga:

```python
def check_stale_range_rejection(h):
    # Dapatkan range untuk teks lama.
    # Ubah dokumen sehingga fragment tersebut tidak ada lagi.
    # Pastikan range ditolak atau tidak menghantam fragment lain.
```

## Kesimpulan

Yang paling perlu diverifikasi sekarang bukan lagi implementasi dasar `text_find` → `text_apply_range`, karena kode sudah memiliki pemetaan dan smoke test khusus untuk kasus tersebut. Pemeriksaan paling penting adalah:

1. `all_matches=true` dengan change tracking aktif;
2. offset stale setelah banyak edit;
3. range lintas tabel/cell;
4. safety check untuk memastikan teks pada range memang sama dengan yang diharapkan.
