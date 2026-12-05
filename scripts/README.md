# scripts/

| Skrip | Untuk apa |
|---|---|
| `setup.py` | Setup satu perintah di Windows, macOS, Linux (`./linux.sh setup`, `windows.bat setup`): cek alat, `.venv` + requirements, GPU, lalu build inti Rust, worker Rust, dan gateway Go dengan semua core. `--check` hanya memeriksa, `--no-build`, `--programs` (semua program pendukung tools dan skill, tanpa sudo), `--addon trading` |
| `toolchain.py` | Cek alat untuk build dan jalan: Python 3.12+, Rust (minimal `rust-version` di `rust/Cargo.toml`), linker C atau Visual C++ Build Tools, Go (versi di `go/go.mod`), git, ruang folder sementara. Yang kurang diberi perintah pasang untuk apt, dnf, pacman, zypper, apk, Homebrew, atau winget. Hanya pustaka standar, jadi jalan sebelum `.venv` ada |
| `launch.py` | Dipanggil `linux.sh` dan `windows.bat`: `prepare` sebelum web atau chat (matikan sesi lama, ambil versi terbaru SquidWings dan skills kecuali di checkout developer, compile inti Rust lalu gateway Go dan worker Rust; berhenti dengan kode 4 kalau inti Rust tidak bisa dibangun), `check` (alat dan bagian yang sudah dibangun), `build` (semua bagian sekarang) |
| `check_all.sh` | Ruff, mypy, compile, pytest, dan import sekaligus |
| `tunnel.sh` | Tunnel Cloudflare per port: `scripts/tunnel.sh start` (chat) atau `scripts/tunnel.sh start 80` (trading); log di `data/logs/` |
| `upgrade_python.sh` | Pindah ke Python 3.14 lewat uv tanpa menyentuh Python sistem |
| `build_ui_palettes.py` | Menulis palet warna yang lolos WCAG ke `web/static/css/tokens.css` |
| `gen_pdf_tables.py` | Menulis tabel pdfminer (glyph, encoding, metrik font, nama CMap) yang dipakai pembaca PDF Rust ke `rust/src/pdfread/data/`; jalankan lagi setelah upgrade pdfminer.six |
| `pdf_compare.py` | Membandingkan blok halaman PDF dari Rust dengan Python per halaman: `.venv/bin/python scripts/pdf_compare.py <folder>` |
| `sync_agent_config.py` | Menyalin aturan dan skill `.claude/` ke `AGENTS.md` dan `.codex/` |
| `ocr_geometry_fixture.py` | Menulis jawaban pyclipper dan OpenCV untuk kotak teks acak ke `rust/tests/data/ocr_geometry.json`, pembanding tes OCR Rust |
