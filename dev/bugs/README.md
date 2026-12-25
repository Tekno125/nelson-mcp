# Indeks catatan bug

File ini hanya **daftar isi**. Detail ada di file masing-masing.

Jangan mencampurkan catatan ini dengan `docs/future-features.md` — file itu
hanya untuk fitur yang belum dibuat.

## Catatan aktif

| File | Topik | Status | Test / catatan |
|---|---|---|---|
| [`fork-validation-gaps.md`](fork-validation-gaps.md) | Bug hasil review fork Nelson | Sebagian besar **fixed**; 2 lama masih terbuka, 3 baru 12 Des 2026 fixed di working tree (belum di-deploy) | `tests/test_fork_bug_probes.py`, `tests/test_fork_suspected_bugs.py`, `tests/test_paragraph_target_guards.py`, uji langsung di Writer |
| [`audit-2026-12-22.md`](audit-2026-12-22.md) | Audit statis 22 Des 2026: kandidat bug di luar test/smoke | A4/B4-sebagian (clamp offset + range lintas sel) **fixed 24 Des 2026** (Fase 1); B5 (cache batch) **fixed 24 Des 2026** (Fase 2); A7/A8 + validasi tabel/numbering **fixed 25 Des 2026** (Fase 4); A2/A3/A5/A10 **fixed 25 Des 2026** (Fase 5). Evaluasi kandidat tertunda E1 selesai 25 Des 2026 (B7/B8 terkonfirmasi terbatas, B9 dari kode, B11 bukan bug); E2 selesai 25 Des 2026 (B1 race terbukti deterministik); E3 selesai 25 Des 2026 (B4 selection di sel terkonfirmasi live — hapus terpilih + sisip di akhir dokumen; B10 indexer dari kode, modal bukan bug). Fix kandidat terkonfirmasi (B1, B4-selection, B7, B8 body, B9 health, B10 indexer) selesai 25 Des 2026. Bagian A lain terkonfirmasi dari kode; bagian B **kandidat, bukan bug** sampai direproduksi; bagian C terverifikasi sehat. Verifikasi live 24 Des 2026 menaikkan B2, B4-sebagian, B5, B6, B12 ke bug teramati (lihat seksi hasil live di file) | Audit statis + uji live Writer 24 Des 2026; Fase 1: `pytest` 616 passed, smoke 69/69 |

Masih terbuka di `fork-validation-gaps.md`:

- jebakan cache `batch_execute` — `nav_*` dalam batch yang sama dengan edit
  melihat paragraph range lama (sudah dicatat di `AGENTS.md`),
- fallback garis dalam tabel di LibreOffice lama — tidak bisa diverifikasi
  dengan LibreOffice versi sekarang.

## Catatan bawaan upstream

| File | Topik | Status |
|---|---|---|
| [`http-server-duplicate-start.md`](http-server-duplicate-start.md) | HTTP server gagal bind saat restart | partially fixed, masih intermiten |
| [`startup-deadlock.md`](startup-deadlock.md) | deadlock cold start dengan dokumen (#35/#37, tdf#173208) | root-caused, fix dalam #2625 |
| [`writer-crash-after-external-close.md`](writer-crash-after-external-close.md) | Writer abort saat dokumen ditutup lewat UNO | teramati 2×, bukan kode Nelson, tidak reproducible |

## Raw trace (lampiran)

`deadlock-2026-09-16-*.bt.txt` dan `crash-2026-09-16-ispasteallowed.bt.txt`
adalah dumps thread dari kejadian di atas. Bukan catatan ringkas.

Evaluasi dan perbaikan E4: B8a, B8b, B8c, EventBus subscribe/unsubscribe, B10, dan jendela 404 route registry sudah diperbaiki; 679 pytest lulus, build lokal terverifikasi, targeted headless smoke 3/3 lulus. B4 unmapped spans tetap belum terbukti. Detail di [`audit-2026-12-22.md`](audit-2026-12-22.md).
