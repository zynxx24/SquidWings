# brain/

Otak dan harness SquidWings dalam satu folder: memahami permintaan, memilih model, menyusun prompt, memanggil tool, memeriksa hasil, mengingat, dan fondasi yang dipakai semuanya.

| Folder | Isi |
|---|---|
| `agent/` | Menjalankan percakapan: `orchestrator.py` (satu giliran dari awal sampai akhir), `agent_loop.py` (model → tool → hasil), sesi per chat, tim agent (`team_flow.py` aturan node dan alur, `team_orchestrator.py` menjalankan alur persis mengikuti sambungannya), Grup AI (`group_chat.py` siapa yang menjawab dan pembagian tugas, `group_presets.py` daftar kerjaan dan grup contoh), `telegram_quick.py` (Menu cepat di Telegram: /menu, kartu untuk link dan file, tombol khusus pemilik), `telegram_widgets.py` (keyboard pemilik yang bisa diatur, /start, /baru, /status, /tombol) |
| `harness/` | Kecerdasan di sekitar model: autopilot Auto, pesan error model, pemilihan skill dan tool, ranking relevansi, tier, verifier, guard. Lihat [harness/README.md](harness/README.md) |
| `classifier/` | Jenis tugas dan tingkat kesulitan. Hasil LLM classifier di-cache, jadi pesan yang sama tidak memanggil model dua kali |
| `memory/` | Riwayat chat, memori proyek, ringkasan, recall antar chat (data di `memory/chat_store/`, `memory/store/`, tidak ikut Git) |
| `model/` | Koneksi provider: API client, registry model, router (rotasi akun, harga, log token), streaming |
| `system_prompt/` | Prompt sistem per jenis tugas dan per tier, cadangan Ponytail |
| `config/` | `settings.py` (`.env`), `paths.py` (lokasi `data/`), `edition.py` (saklar add-on), kredensial, `models_config.yaml`, `providers.yaml` |
| `utils/` | `cache.py` (semua cache), `client_menu.py` dan `pln_bill.py` (tombol klien: foto tagihan jadi CSV), `platform_compat.py` (Windows/macOS/Linux), workspace per chat, logger, CLI, terminal web (`web_terminal.py`, shell-nya pseudo-terminal dari inti Rust `rust/core/src/terminal.rs`), OCR, suara, `toolkit.py` (program pendukung tools dan skill, dipasang tanpa sudo), `release_fetch.py` (program dari rilis GitHub, dicek SHA-256: cloudflared), `telegram_webview.py` (halaman web di dalam Telegram: tombol, menu, Terminal), `datastore/` (sumber data, Tabel data bawaan, relasi antar tabel, operasi node Tabel data), `file_history.py` (file yang diubah AI per giliran: diff dan kembalikan), `agent_reach.py` (Agent Reach: YouTube, Reddit, X, GitHub dan lainnya; dipasang, diperbarui, dan diatur dari harness), `gemini_tts.py` dan `voice_script.py` (voice-over: Gemini TTS, naskah bertimestamp jadi trek suara yang pas dengan adegan), `rtk.py` (rtk: keluaran perintah dipadatkan untuk model; pasang dengan cek SHA-256, sambung ke Claude Code, Codex, Antigravity, dan dipakai `execute_command`), `video_probe.py` (probe tata letak video HyperFrames di Chrome: teks keluar dari kotaknya, frame kosong, tata letak yang sama di semua adegan), `harness_db.py` (database harness: SQLite milik pemilik di `<data>/databases/`, plus simpanan harness yang hanya bisa dibaca; semua kerjanya di `rust/core/src/db/`), `quick_actions.py` (Menu cepat: daftar aksi, menu otomatis dari link dan file, download langsung tanpa model, instruksi untuk aksi AI, token tombol) |
| `browser/` | Asisten digital: tugas di Chrome dengan akun pengguna (profil, history, cari file, login terenkripsi, unggah, serah-terima saat situs meminta manusia). Lihat [browser/README.md](browser/README.md) |
| `security/` | Sandbox perintah, aturan tool (`policy_engine`, aturannya di Rust), penanda konten luar, audit chain, prompt shield, akses web, `telegram_webapp.py` (bukti pemilik dari Telegram Mini App, cek tanda tangan di Rust) |

## Dua mode model

| Mode | Perilaku |
|---|---|
| **Pilih sendiri** | Model yang dipilih di UI (`/model` di terminal) selalu dipakai, dioptimalkan sesuai tier-nya. Kalau gagal, chat menjelaskan sebabnya (key ditolak, saldo habis, rate limit, model tidak ada, konteks kepanjangan, timeout, server error) dan **tidak** pindah ke model lain |
| **Auto** | `harness/autopilot.py` memilih model termurah yang andal untuk tier yang dibutuhkan, naik satu tier setelah giliran yang gagal, dan alasannya tampil di chat |

## Cache

Semua cache lewat `utils/cache.py`: punya nama, ukuran maksimal, waktu kedaluwarsa, statistik hit/miss (`GET /api/cache`), dan dibersihkan per chat saat chat dihapus. Cache yang dibangun dari file (skill, adapter, katalog) memakai `FileWatch`, jadi mengedit file skill langsung berlaku tanpa restart.

| Cache | Isi |
|---|---|
| `classifier.llm` | Klasifikasi LLM per teks permintaan (1 jam) |
| `auto.escalation` | Tier tambahan per chat setelah giliran Auto yang gagal |
| `web.pages` | Halaman web yang sudah dibaca, per chat (30 menit) |
| `toolbox.index` | Indeks BM25 katalog tool |
