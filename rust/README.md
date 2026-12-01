# rust/

Kerja berat SquidWings dalam Rust. Python (machine learning) dan Go (web) ada di tempatnya masing-masing; pembagian, fase, dan hasil ukurnya di `docs/RUST_MIGRATION.md`.

| File | Isi |
|---|---|
| `src/main.rs` | `squidwings worker` dan `squidwings office <file>` |
| `src/worker.rs` | Worker untuk Python lewat stdin/stdout (JSON per baris), dinyalakan `brain/utils/rust_worker.py` |
| `src/fsearch.rs` | `file_search`: teks atau regex di file workspace, dibaca paralel |
| `src/webextract.rs` | Halaman HTML jadi Markdown ringkas, aturan sama dengan `web_reader.extract_page` |
| `src/pdf.rs` | Huruf, kotak, dan garis tiap halaman PDF lewat pdfium, untuk pdfplumber (`brain/utils/pdf_native.py`) |
| `src/office/` | `.xlsx`, `.xlsm`, `.xls`, `.ods` (`sheet.rs`), `.docx` (`docx.rs`), `.pptx` (`pptx.rs`) jadi Markdown |

## Bangun dan tes

```bash
cd rust
cargo build --release --locked            # untuk pengembangan: target/release/squidwings
# Aplikasi membangunnya sendiri ke folder sementara lalu menyimpan rust/bin/squidwings (sekitar 5 MB).
cargo test --release                      # tes Rust (juga dijalankan scripts/check_all.sh)
./target/release/squidwings office laporan.xlsx   # lihat hasil satu file
```

Tes yang membandingkan hasilnya dengan MarkItDown: `.venv/bin/python -m pytest tests/test_rust_worker.py`.
