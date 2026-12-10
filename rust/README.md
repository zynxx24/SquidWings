# rust/

Kerja berat SquidWings dalam Rust. Python (machine learning) dan Go (web) ada di tempatnya masing-masing; pembagian, fase, dan hasil ukurnya di `docs/RUST_MIGRATION.md`.

| File | Isi |
|---|---|
| `core/` | Crate `squidwings-core`: logika harness yang dipindah dari `brain/` satu modul demi satu modul (fase 11 dan 12), Rust biasa dan, dengan fitur `python`, modul Python `squidwings_core` yang dimuat `brain/utils/rust_core.py` di proses yang sama (`src/python/` berisi pengikatnya). Aturan Python yang dipakai bersama: `pyre.rs` (`re`), `pytext.rs` (`str`, `float`), `pydt.rs` + `dateutil.rs` (tanggal dan zona waktu), `pyurl.rs` (`urllib.parse`), `pyrandom.rs` (`random`). Modul: `markdown/` (parser markdown-it-py, halaman HTML, pemadat Markdown), `input/`, `relevance.rs`, `classifier.rs`, `command_risk.rs`, `policy.rs`, `taint.rs`, `redactor.rs`, `prompt_shield.rs`, `recovery.rs`, `tiers.rs`, `design_check.rs`, `divergence.rs`, `style_history.rs`, `telegram.rs`, `json.rs` (nilai JSON seperti modul `json` Python, dipakai bersama), `repair.rs` (argumen tool dan JSON yang ditulis model, dibaca walau rusak), `toolcall.rs` (tool call di teks balasan, 15 format), `terminal.rs` (panel Terminal: pseudo-terminal lewat portable-pty, openpty di Linux dan macOS, ConPTY di Windows; pembersih ANSI, penanda selesai, cek sudo asli lewat /proc), `webapp.rs` (cek tanda tangan data Telegram Mini App), `db/` (database harness di atas SQLite lewat rusqlite: database, tabel, kolom, relasi, indeks, baris, SQL, impor dan ekspor; perubahan yang tidak bisa dilakukan SQLite langsung memakai pembangunan ulang tabel 12 langkah), `skills/`, `tools/` |
| `src/main.rs` | `squidwings worker`, `squidwings office <file>`, `squidwings pdf <file>`, `squidwings studio ...`, `squidwings candle fit\|predict ...` |
| `src/worker.rs` | Worker untuk Python lewat stdin/stdout (JSON per baris), dinyalakan `brain/utils/rust_worker.py` |
| `src/fsearch.rs` | `file_search`: teks atau regex di file workspace, dibaca paralel |
| `src/doc.rs` | Dokumen besar (sampai 500 MB): kerangka, pencarian berperingkat, baca baris atau satu bagian, ambil email/telepon/tanggal/nominal/NIK, dan saring, kelompokkan, jumlahkan tabel CSV, sheet Excel, atau tabel Markdown di teks PDF/Word (tabel yang terpotong per halaman dibaca sebagai satu, sel gabungan bisa diisi ke bawah). Dokumen disimpan di memori worker; 70 MB dijawab di bawah setengah detik. Dipakai tool `doc_*` (`tools/toolbox/document_tools.py`) |
| `src/candle/` | Model candle cepat untuk add-on trading (`addons/trading/quant/candle_boost.py`, op worker `candle_predict`): `features.rs` (19 fitur GPT + 12 fitur volatilitas + 16 fitur model besar, tanpa melihat ke depan), `gbdt.rs` (pohon kuantil histogram, berhenti dini di data tahanan), `exam.rs` (ujian yang sama dengan `candle_lm.evaluate`, plus pita 10-90% dan error total), `mod.rs` (profil `cepat` dan `besar`, latih 108 model paralel dengan rayon, beberapa fit dirata-rata, walk-forward, `score` untuk membandingkan model lama dan baru secara adil, `oof` untuk tebakan out-of-fold yang dipakai GPT, simpan dan muat). Latihan `cepat` sekitar 1 menit, `besar` sekitar 12 menit |
| `src/webextract.rs` | Halaman HTML jadi Markdown ringkas, aturan sama dengan `web_reader.extract_page` |
| `src/pdfread/` | PDF dari byte sampai blok Markdown per halaman, persis seperti pdfminer + pdfplumber + `extract.py`: `lex.rs` (tokenizer), `doc.rs` (objek dan halaman), `font.rs` (+ tabel `data/` dari `scripts/gen_pdf_tables.py`), `interp.rs` (operator isi halaman), `plumber.rs` (kata, teks, tabel, potongan), `page.rs` (blok halaman) |
| `src/ocr/` | OCR RapidOCR (PP-OCRv6) lewat ONNX Runtime atau OpenVINO, langkah demi langkah seperti `brain/utils/local_ocr.py` (op worker `ocr`) |
| `src/look/` | Gambar jadi kata dan angka untuk model yang tidak bisa melihat (op worker `look`, `brain/utils/image_look.py`, tool `image_look`): palet dengan hex, nama warna Indonesia, dan bagian bidang yang ditutupnya; sembilan bagian bidang (warna utama, terang, polos atau ramai); titik perhatian; ruang kosong; setiap baris teks dengan kotak px dan %, warna tinta dan latar, kontras WCAG, terlalu dekat tepi; dan sketsa huruf. Mengukur piksel, tidak mengenali benda |
| `src/reading_order.rs`, `src/pytext.rs` | Urutan baca kolom (OCR dan PDF) dan aturan teks Python (`isalpha`, `split`, `round`, `sum`) supaya hasil port sama persis |
| `src/office/` | `.xlsx`, `.xlsm`, `.xls`, `.ods` (`sheet.rs`), `.docx` (`docx.rs`), `.pptx` (`pptx.rs`) jadi Markdown |
| `src/studio/` | Mesin render Studio, port `addons/studio/engine/sqengine.c` dengan piksel yang sama: `scene.rs` (file adegan), `anim.rs` (easing, track, wiggle), `geom.rs` (path SVG, stroke), `raster.rs` (coverage anti-alias), `ttf.rs` + `text.rs` (outline huruf seperti stb_truetype, tata letak teks), `frame.rs` (lapisan, efek, blur, bayangan, 3D, grade), `video.rs` (decoder ffmpeg per klip di thread sendiri), `blocks.rs` (blok editor video kode), `yuv.rs` (frame YUV 4:2:0 untuk encoder, `video --pix yuv420p|nv12`), `mod.rs` (mode `video`, `still`, `audio`, `blocks`, `patch`, `info`) |

## Bangun dan tes

```bash
cd rust
cargo build --release --locked            # untuk pengembangan: target/release/squidwings
# Aplikasi membangunnya sendiri ke folder sementara lalu menyimpan rust/bin/squidwings (sekitar 5 MB).
cargo test --release                      # tes Rust (juga dijalankan scripts/check_all.sh)
./target/release/squidwings office laporan.xlsx   # lihat hasil satu file
./target/release/squidwings pdf laporan.pdf       # PDF sebagai Markdown per halaman
./target/release/squidwings studio still scene.txt out.png --times 0,1.5   # frame Studio dari file adegan
```

Inti harness (`core/`): `cargo test -p squidwings-core`; pembanding dengan kode Python-nya: `.venv/bin/python -m pytest tests/test_rust_core.py` (membangun `rust/bin/squidwings_core.so` bila perlu).

Tes yang membandingkan hasilnya dengan MarkItDown dan pdfplumber: `.venv/bin/python -m pytest tests/test_rust_worker.py`.
Mesin Studio lawan mesin C (piksel, frame video, blok editor): `.venv/bin/python -m pytest tests/test_studio_rust_engine.py`.
Pembanding PDF pada folder PDF sungguhan: `.venv/bin/python scripts/pdf_compare.py <folder>` (keluar dengan kode 1 bila ada halaman yang beda).
