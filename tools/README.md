# tools/

Semua tool yang bisa dipanggil AI, satu folder per segmen. `register_tools.py` mendaftarkan tool inti (selalu tersedia; termasuk `security_scan`, pemindai pola berbahaya di `rust/core/src/security.rs` yang juga dipakai gate penyelesaian); `toolbox/` berisi 100+ tool tersembunyi yang baru dibuka lewat `find_tools` atau saat skill membutuhkannya.

| Folder | Tool |
|---|---|
| `registry/` | Skema tool dan registry-nya |
| `command_prompt/` | `execute_command` (di sandbox), `terminal_run` (panel Terminal per chat) |
| `edit_change_file/`, `discard_change_file/` | Menulis, menambal, dan membatalkan perubahan file, dengan backup |
| `upload_file/` | Membaca file dan unggahan (PDF, Office, gambar dengan OCR) |
| `local_ops/` | Operasi file di folder kerja: cari, pindah, salin, backup |
| `local_memory/` | Vault memori (format Obsidian), memori proyek, profil pengguna, ringkasan sesi |
| `code_intel/` | `code_graph` (graphify), cek kualitas, `aislop_scan`, pembaruan alat lokal |
| `web_search/` | `web_search` (SearXNG, Brave, dll.), `web_read`, dan `scholar.py` (indeks karya ilmiah untuk `reference_search`, `reference_check`, dan gerbang referensi) |
| `share_file/` | Mengirim file ke pengguna |
| `skills/` | `load_skill`: membuka panduan skill, termasuk panduan resmi lewat `file="SKILL.md"` |
| `knowledge/` | Impor hasil scrape Google Maps ke dataset tempat |
| `auto_generate/` | Pembuatan otomatis berbasis model |
| `toolbox/` | Tool tersembunyi per kelompok: data (termasuk `json_repair`, perbaikan JSON rusak di `rust/core/src/repair.rs`), matematika, media, Office, peta (tempat terdekat dan rute muncul sebagai kartu di chat, logikanya di `rust/core/src/tools/maps.rs`), gaya desain, suara, keuangan, asisten digital di Chrome (`browser_tools.py`), melihat gambar dan frame video (`look_tools.py`: `image_look`, warna dan teks beserta letaknya, lewat worker Rust; model yang bisa melihat gambar juga menerima gambarnya), dokumen besar (`document_tools.py`: cari, baca bagian, ambil data, rekap tabel di file sampai 500 MB lewat worker Rust), program (`program_tools.py`: `programs_status`, `program_install` tanpa sudo), linimasa perubahan AI di chat ini (`history_tools.py`: `ai_changes`, `ai_change_diff`, `ai_change_restore`), database harness (`harness_db_tools.py`: `hdb_list`, `hdb_create_db`, `hdb_schema`, `hdb_create_table`, `hdb_rows`, `hdb_insert`, `hdb_sql`, `hdb_import`, `hdb_export`) |

Tool milik add-on (trading, Studio) tidak ada di sini: tool itu ada di `addons/<nama>/tools/` dan hanya didaftarkan saat add-on aktif.

## Menambah tool

1. Tool inti: tulis fungsinya di folder segmen yang cocok, lalu daftarkan `ToolSchema` di `register_tools.py`.
2. Tool tersembunyi: tambah ke modul di `toolbox/` dengan `spec(...)` dari `toolbox/catalog.py`. Tool itu otomatis bisa ditemukan lewat `find_tools`.
3. Tulis test di `tests/`.
