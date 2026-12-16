<div align="center">

# 🦑 SquidWings

**Asisten AI yang jalan di komputermu sendiri, lewat terminal atau browser: mengerjakan kode, meriset, membuat dokumen dan video, dengan model pilihanmu, termasuk yang murah atau lokal.**

A self-hosted AI agent for the terminal and browser. Bring any OpenAI-compatible model (Claude, GPT, Gemini, DeepSeek, Qwen, Llama, or a local one in Ollama). It checks its own work, runs commands in a sandbox, and keeps your chats and files on your machine. The interface is in Indonesian.

[![Tes](https://github.com/zynxx24/SquidWings/actions/workflows/tests.yml/badge.svg)](https://github.com/zynxx24/SquidWings/actions/workflows/tests.yml)
![License](https://img.shields.io/badge/license-AGPL--3.0-blue)
![Python](https://img.shields.io/badge/python-3.12%20%7C%203.14-3776AB?logo=python&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-555)

**[squidwings.pages.dev](https://squidwings.pages.dev)** · [Mulai cepat](#-mulai-cepat) · [Fitur](#-fitur) · [Dokumentasi](#-dokumentasi) · [Kontribusi](CONTRIBUTING.md) · [English](https://squidwings.pages.dev/en/)

<img src="site/public/shots/gelap-chat-desktop.webp" width="860" alt="Chat SquidWings dalam mode gelap: permintaan membuat database toko kopi, jawaban berupa tabel tiga tabel dan relasinya, serta query SQL omzet per produk">

</div>

<table>
  <tr>
    <td width="40%"><img src="site/public/shots/gelap-database-desktop.webp" alt="Halaman Database, tab Desain: kartu tabel pelanggan, pesanan, dan produk dengan garis relasi"><br><sub><b>Database</b>: seret kartu tabel, tarik garis antarkolom untuk membuat relasi.</sub></td>
    <td width="40%"><img src="site/public/shots/gelap-tim-desktop.webp" alt="Peta alur Tim agent: enam langkah AI, dua di antaranya berjalan bersamaan"><br><sub><b>Tim agent</b>: hanya garis yang digambar yang dijalankan.</sub></td>
    <td width="20%"><img src="site/public/shots/gelap-grup-hp.webp" alt="Grup AI di layar HP: manajer toko membagi tugas, anggota menjawab, lalu manajer merangkum"><br><sub><b>Grup AI</b> di HP.</sub></td>
  </tr>
</table>

<sub>Tangkapan layar asli Web UI dengan isi contoh. Tema gelap atau terang dan tujuh palet warna dipilih dari menu samping.</sub>

## Kenapa SquidWings

- **Model murah terasa pintar.** Hasil diperiksa, loop diputus, argumen tool diperbaiki, dan naik ke model yang lebih kuat hanya saat perlu.
- **Provider bebas.** Cukup URL dan API key: OpenRouter, OpenAI, Groq, 9Router, Ollama, LM Studio, atau endpoint lain yang kompatibel dengan OpenAI.
- **Perintah terisolasi.** Perintah agent berjalan di sandbox bubblewrap atau Docker, dengan policy engine, audit log, dan prompt shield.
- **Satu aplikasi.** Chat, tim agent seperti n8n, grup AI, database, 200+ tool, router model, terminal web, suara, trading, dan editor video. Semua gratis (AGPL-3.0).

## 🚀 Mulai cepat

Yang perlu terpasang: Python 3.12+, **Rust 1.92+** dengan linker C (dari https://rustup.rs; Linux `build-essential`, macOS `xcode-select --install`, Windows Visual C++ Build Tools), dan git. Go 1.27+ opsional, tapi membuat web lebih cepat.

```bash
git clone https://github.com/zynxx24/SquidWings.git
cd SquidWings
./linux.sh setup        # Windows: windows.bat setup
./linux.sh              # Web UI di http://127.0.0.1:8080 (Windows: windows.bat)
```

Setup memeriksa alat, membuat `.venv`, memasang requirements, dan membangun bagian Rust serta Go. Kalau ada yang kurang, ia menyebut perintah pemasangannya. Provider dan API key diisi di halaman **Router**, atau salin `.env.example` ke `.env`.

> [!NOTE]
> **SquidWings memperbarui dirinya sendiri.** Setiap dinyalakan, ia mengambil versi terbaru dari GitHub (hanya fast-forward; file yang kamu ubah tetap) dan skill dari GitHub ikut diperbarui tiap hari. Matikan dengan `AUTO_UPDATE=false`; `SKILL_SOURCES_AUTO_APPROVE=0` menahan pembaruan skill sampai kamu setujui.

| | Linux, macOS | Windows |
|---|---|---|
| Web | `./linux.sh` | `windows.bat` |
| Web + link untuk HP | `./linux.sh --tunnel` | `windows.bat --tunnel` |
| Chat di terminal | `./linux.sh chat` | `windows.bat chat` |
| Periksa alat | `./linux.sh check` | `windows.bat check` |

Semua perintah, suara, video, dan unggah dokumen: [docs/menjalankan.md](docs/menjalankan.md).

## 📱 Link tetap untuk HP

`./linux.sh --tunnel` membuka link Cloudflare untuk HP. Supaya link tidak berganti setiap restart, jalankan penjaganya sebagai proses sendiri dengan `python main.py tunnel --port 8080` (atau sebagai layanan systemd, [caranya](docs/menjalankan.md#link-tetap-untuk-hp)). Jawaban tetap dikerjakan di server walau layar HP mati.

> [!IMPORTANT]
> Browser di komputer ini masuk tanpa login. Perangkat lain perlu PIN akses dari `/access`, kecuali `REMOTE_PIN=off`. Dengan PIN mati, siapa pun yang punya URL tunnel bisa memakai agent dan membaca semua chat.

## ✨ Fitur

| Fitur | Keterangan |
|---|---|
| 💬 Terminal dan Web UI | Satu orchestrator yang sama untuk CLI dan browser |
| 🧑‍💻 Coding agent | Membaca dan mengubah file, menjalankan perintah dan tes di sandbox, lalu memeriksa hasilnya |
| 👥 Tim agent | Alur sebagai langkah bernomor atau kanvas seperti n8n: input, beberapa AI bersamaan, syarat, jadwal, bot Telegram, database |
| 💬 Grup AI | Grup chat berisi AI dengan kerjaan masing-masing; admin membagi tugas |
| 📄 Dokumen | Baca PDF, Word, PowerPoint, Excel, EPUB, ZIP, dan scan (OCR lokal); buat Word, PowerPoint, Excel, CSV, PDF |
| 🔎 Riset web | Mencari (SearXNG, Brave), membuka halaman, membaca isinya, dan mencantumkan sumber |
| 🎬 Video dan audio | Unduh dari YouTube dan situs lain (yt-dlp), transkripsi lokal (Whisper), video dari kode (HyperFrames, Remotion) |
| 🧰 Toolbox | 200+ tool (hitung, tanggal, tabel, uang, peta, cuaca, kurs, Office, PDF, voice-over, video) yang tersembunyi sampai dibutuhkan |
| 🔀 Router model | Provider, URL, dan API key dari web; rotasi, model default, dan pemakaian token |
| 📚 Skill dari GitHub | Panduan kerja dari repo skill (superpowers, anthropics/skills, GSAP, Remotion, dan lainnya), ikut tersedia di Claude Code |
| 🗂️ Satu chat, satu set | Folder, memori, vault Obsidian, graph kode, dan skor kualitas kode per chat |
| 🎙️ Suara dan brief | Bicara ke agent, jawaban dibacakan, dan ringkasan harian |
| 🖥️ Terminal web | Terminal per chat di browser |
| 🛡️ Keamanan | Sandbox, policy engine, path jail, audit log, prompt shield, penyamaran rahasia |

## 🧠 Dua mode model

| Mode | Perilaku |
|---|---|
| **Pilih sendiri** | Model pilihanmu selalu dipakai. Kalau gagal, chat menjelaskan sebabnya dan **tidak** diam-diam pindah ke model lain |
| **Auto** | Memilih model termurah yang andal untuk tingkat kesulitannya; setelah giliran yang gagal, naik satu tingkat. Alasannya tampil di chat |

## 🧩 Add-on

Mati bawaan, ada di `addons/`, nyalakan dengan `python main.py addon install <nama>` (matikan: `addon remove`).

- **trading:** panel `/trading`, satu tombol Start untuk model Rust dan dewan 12 analis LLM, trade uji dulu sebelum order, jembatan EA MT4 dan MT5 ([panduan](docs/trading.md)).
- **studio:** editor video motion di browser dengan keyframe, catatan, dan chat revisi.
- **wifi:** pantau dan atur router Wi-Fi rumah dari jauh. Baru ONT Huawei (diuji di EG8145V5) ([panduan](addons/wifi/README.md)).
- **ide, game, osint:** IDE untuk file buatan AI, game 3D untuk mabar, dan pencarian jejak digital. Semua add-on: [addons/README.md](addons/README.md).

> [!WARNING]
> Fitur trading tidak menjamin keuntungan. Uji di akun demo dulu; keputusan dan risiko trading ada pada pemakainya.

## 🛡️ Keamanan

`execute_command`, `run_checks`, dan tes verifikasi berjalan di bubblewrap atau Docker. Agent hanya bisa menulis ke folder kerjanya; folder home, `.env`, dan kunci tidak terlihat. Internet di dalam sandbox **menyala** secara bawaan supaya `pip install` dan `npm install` jalan; `SANDBOX_NETWORK=false` mematikannya. `SANDBOX_MODE=off` menjalankan perintah langsung di komputermu. `python main.py doctor` mencoba keluar dari sandbox dan melaporkan hasilnya.

Menemukan celah? Laporkan secara pribadi, lihat [SECURITY.md](SECURITY.md).

## 📁 Struktur

```text
SquidWings/
├── brain/     otak dan harness: agent, autopilot, klasifikasi, memori, model, keamanan
├── input/     apa yang dikirim ke model: konteks, batas token, gaya
├── skills/    panduan kerja: builtin/, skill GitHub, adapters/
├── tools/     tool AI per segmen, plus toolbox tersembunyi
├── web/       server FastAPI dan halaman chat
├── go/        gateway web (file halaman, gzip, WebSocket)
├── rust/      logika berat: worker (dokumen, PDF, cari file) dan core/ (harness)
├── addons/    fitur tambahan, mati bawaan
├── scripts/   setup, launcher, pemeriksaan
├── tests/     test suite offline
├── site/      situs publik (squidwings.pages.dev)
└── docs/      panduan
```

Setiap folder punya `README.md` sendiri. Rust untuk logika berat, Python untuk machine learning dan agent, Go untuk web ([pemindahan ke Rust](docs/RUST_MIGRATION.md), [gateway Go](docs/GO_MIGRATION.md)).

## 🩺 Masalah umum

| Gejala | Solusi |
|---|---|
| Perintah agent ditolak | Linux: pasang bubblewrap. macOS/Windows: jalankan Docker Desktop. Lalu `python main.py doctor` |
| Koneksi ditolak | Periksa `API_BASE_URL` dan `API_KEY`, lalu `python main.py health` |
| Panel Terminal tidak jalan di Windows | `windows.bat setup`, lalu `windows.bat check` |
| Gambar atau PDF scan tidak terbaca | Periksa `DOCUMENT_OCR=true`; `OCR_TIER=max` untuk scan sangat sulit |
| Menu Tim tidak muncul | `APP_ENV=development` mematikannya: atur `WEB_TEAMS_ENABLED=true` |
| Menu Trading atau Studio tidak ada | `python main.py addon install trading` (atau `studio`), lalu restart |
| "This host is not allowed" | Tambahkan domain tunnel sendiri ke `WEB_ALLOWED_HOSTS` |
| Link HP berganti setiap restart | Jalankan penjaga link, lihat [Link tetap untuk HP](#-link-tetap-untuk-hp) |
| Port 8080 sudah terpakai | `web` pindah sendiri ke port berikutnya; untuk SquidWings lama pakai `--replace` |

## 📚 Dokumentasi

| Panduan | Isi |
|---|---|
| [Menjalankan](docs/menjalankan.md) | Launcher, pembaruan, link HP, semua perintah, suara, video, unggah, data |
| [Pengaturan](docs/pengaturan.md) | `.env`, provider, mode Auto, riset web |
| [Cara kerja agent](docs/cara-kerja-agent.md) | Harness, tier model, dan skill |
| [Router model](docs/router.md) | Provider, rotasi, model default, pemakaian token |
| [Tim agent](docs/tim-agent.md) | Langkah, kanvas alur, jadwal, Telegram, database |
| [Grup AI](docs/grup-ai.md) | Grup chat berisi AI |
| [Trading](docs/trading.md) | AI trading, EA MT4, MT5, batas risiko |
| [Catatan perubahan](docs/CHANGELOG.md) | Apa yang berubah dan kapan |

## 🤝 Kontribusi

Laporan bug, ide, dan pull request diterima. Mulai dari [CONTRIBUTING.md](CONTRIBUTING.md); semua pemeriksaan dijalankan dengan `bash scripts/check_all.sh`. Kalau SquidWings berguna, **bintang** di GitHub membantu orang lain menemukannya.

## 📜 Lisensi

[AGPL-3.0-only](LICENSE), termasuk trading dan Studio. Bebas dipakai, diubah, dan dibagikan, termasuk komersial; kalau kamu membagikannya atau menjalankannya sebagai layanan untuk orang lain, kode sumber versimu harus tersedia dengan lisensi yang sama, dan atribusi dipertahankan. Tanpa jaminan apa pun. Komponen pihak ketiga memakai lisensinya sendiri ([NOTICE](NOTICE)). Dengan mengirim pull request, kontribusimu dilisensikan sama.
