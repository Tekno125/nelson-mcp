# Indeks catatan bug

File ini hanya **daftar isi**. Detail ada di file masing-masing.

Jangan mencampurkan catatan ini dengan `docs/future-features.md` — file itu
hanya untuk fitur yang belum dibuat.

## Catatan aktif

| File | Topik | Status | Test / catatan |
|---|---|---|---|
| [`fork-validation-gaps.md`](fork-validation-gaps.md) | Bug hasil review fork Nelson | Sebagian besar **fixed**; fallback garis pada LibreOffice lama masih belum bisa diuji | `tests/test_fork_bug_probes.py`, `tests/test_fork_suspected_bugs.py`, `tests/test_paragraph_target_guards.py`, uji langsung di Writer |
| [`audit-2026-12-22.md`](audit-2026-12-22.md) | Audit statis 22 Des 2026 dan status verifikasi 24-26 Des 2026 | B5 cache batch dan tracked deletion telah diverifikasi live; B3 masih parsial. B6 `table_size` diverifikasi live, sementara sebagian jalur char-format/B10 dan kompatibilitas lama belum diuji. Restart HTTP intermiten tetap kandidat. | Unit: **712 passed**; smoke terarah: **8/8**, config endpoint: **2/2**; LibreOffice 24.2.7.2 |

Masih terbuka di `fork-validation-gaps.md`:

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

Evaluasi dan perbaikan E4: B8a, B8b, B8c, EventBus subscribe/unsubscribe, indexer, dan jendela 404 route registry sudah diperbaiki; 679 pytest lulus, build lokal terverifikasi, targeted headless smoke 3/3 lulus. Verifikasi lanjutan E5 membuktikan dan memperbaiki B4 unmapped spans; unit suite mencapai 700 passed. Detail di [`audit-2026-12-22.md`](audit-2026-12-22.md).
