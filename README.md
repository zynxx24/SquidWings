<div align="center">

# 🦑 SquidWings

### Agent AI open-source untuk terminal dan web: coding, riset, dokumen, video, dan trading

**Open-source AI agent for the terminal and web browser. Works with any OpenAI-compatible model: Claude, GPT, Gemini, DeepSeek, Qwen, Llama, or a local model in Ollama.**

![Python](https://img.shields.io/badge/python-3.12%20%7C%203.14-3776AB?logo=python&logoColor=white)
![Rust](https://img.shields.io/badge/core-Rust-B7410E?logo=rust&logoColor=white)
![Go](https://img.shields.io/badge/gateway-Go-00ADD8?logo=go&logoColor=white)
![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20macOS%20%7C%20Windows-555)
![API](https://img.shields.io/badge/API-OpenAI--compatible-10a37f)
![Sandbox](https://img.shields.io/badge/sandbox-bubblewrap%20%7C%20Docker-orange)
![License](https://img.shields.io/badge/license-AGPL--3.0-blue)
![Stars](https://img.shields.io/github/stars/zynxx24/SquidWings?style=flat&logo=github)

**[squidwings.pages.dev](https://squidwings.pages.dev)** ([cara pasang](https://squidwings.pages.dev/cara-pasang/), [cara pakai](https://squidwings.pages.dev/cara-pakai/)) · [Mulai cepat](#-mulai-cepat) · [Fitur](#-fitur) · [Add-on](#-add-on-trading-studio-dan-wi-fi-rumah) · [Struktur file](#-struktur-file) · [Pengaturan](#%EF%B8%8F-pengaturan) · [Pengembangan](#-pengembangan) · [Lisensi](#-lisensi) · [English](#-in-english)

</div>

---

SquidWings adalah **AI agent open-source berbahasa Indonesia** yang berjalan di laptopmu sendiri, lewat terminal (CLI) atau Web UI. Agent ini bisa ngobrol, mengerjakan tugas, membaca PDF dan dokumen Office, meriset web dengan sumber, membuat video, dan mengerjakan kode sungguhan: mengubah file, menjalankan perintah di sandbox, lalu memeriksa hasilnya sendiri.

Semua fitur gratis di bawah lisensi AGPL-3.0, termasuk panel trading MT4/MT5 dan editor video. Cocok untuk siapa saja yang ingin asisten AI pribadi seperti Claude Code, Cursor, atau Open Interpreter, tapi dengan model pilihan sendiri. Bisa juga pakai model yang murah atau jalan lokal.

**Kenapa SquidWings?**

- **Model murah terasa pintar.** Execution harness memeriksa hasil, memutus loop, memperbaiki argumen tool, dan naik ke model yang lebih kuat hanya saat perlu.
- **Provider bebas.** Cukup URL dan API key dari OpenRouter, OpenAI, Groq, 9Router, Ollama, LM Studio, atau endpoint lain yang kompatibel dengan OpenAI.
- **Aman dipakai.** Perintah agent berjalan di sandbox bubblewrap atau Docker, dengan policy engine, audit log, dan prompt shield.
- **Lengkap dalam satu aplikasi.** Chat, tim agent seperti n8n, 144 tool, router model, terminal web, suara, trading, dan editor video.

### 🌙 Tampilan mode gelap

<p align="center">
  <img src="site/public/shots/gelap-chat-desktop.webp" width="860" alt="Chat SquidWings dalam mode gelap: permintaan membuat database toko kopi, jawaban berupa tabel tiga tabel dan relasinya, serta query SQL omzet per produk">
</p>

<table>
  <tr>
    <td width="50%"><img src="site/public/shots/gelap-database-desktop.webp" alt="Halaman Database, tab Desain: kartu tabel pelanggan, pesanan, dan produk dengan garis relasi"><br><sub><b>Database harness</b> (inti Rust): seret kartu tabel, tarik garis antarkolom untuk membuat relasi.</sub></td>
    <td width="50%"><img src="site/public/shots/gelap-tim-desktop.webp" alt="Peta alur Tim agent: enam langkah AI, dua di antaranya berjalan bersamaan"><br><sub><b>Tim agent</b>, tab Peta: hanya garis yang digambar yang dijalankan.</sub></td>
  </tr>
</table>

<p align="center">
  <img src="site/public/shots/gelap-grup-hp.webp" width="300" alt="Grup AI di layar HP: manajer toko membagi tugas, keuangan menghitung harga, pembuat konten memberi tiga ide, lalu manajer merangkum"><br>
  <sub><b>Grup AI</b> di HP: admin membagi tugas, anggota menjawab sesuai perannya.</sub>
</p>

<sub>Tangkapan layar asli dari Web UI (palet Laut, 10 Desember 2026). Isi chat, database, grup, dan alurnya adalah contoh. Tema gelap atau terang dan tujuh palet warna bisa dipilih dari menu samping.</sub>

## 🚀 Mulai cepat

Satu perintah, jalan di **Windows, macOS, dan Linux**. Yang perlu terpasang: Python 3.12+, **Rust 1.92+** (`cargo`, dari https://rustup.rs) dengan linker C-nya (Linux: `build-essential` atau `gcc`, macOS: `xcode-select --install`, Windows: Visual C++ Build Tools), dan git. Harness sedang dipindah ke Rust modul demi modul (`docs/RUST_MIGRATION.md`, fase 11), jadi intinya (`rust/core`) wajib. Go 1.27+ tidak wajib, tapi membuat web lebih cepat. `./linux.sh check` (Windows: `windows.bat check`) memeriksa semuanya dan menyebut perintah pemasangannya untuk sistem Anda (apt, dnf, pacman, zypper, apk, Homebrew, atau winget).

Pembagian bahasanya menurut tugas: **Rust** untuk logika berat (dokumen Office, teks PDF, pencarian file, halaman web, hitung token, peringkat relevansi, pembaca dan pemilih skill, alat keuangan dan format Indonesia), **Python** untuk machine learning dan agent, **Go** untuk web (gateway dan WebSocket). Setiap modul yang dipindah dibandingkan jawabannya dengan versi Python sampai sama persis, baru file Python-nya dihapus.

```bash
git clone https://github.com/zynxx24/SquidWings.git
cd SquidWings
./linux.sh setup            # Windows: windows.bat setup
```

Setup memeriksa alat, membuat `.venv` dan memasang requirements (pakai uv kalau ada), lalu langsung membangun inti Rust, worker Rust, dan gateway Go dengan semua core CPU (sekitar 3 menit pertama kali), jadi start pertama tidak menunggu. `--check` hanya memeriksa, `--no-build` menyerahkan build ke start pertama, `--addon trading` sekalian memasang add-on. Kalau ada yang kurang, setup menyebut yang perlu dipasang; setelah memasangnya, jalankan `setup` lagi.

Lalu jalankan, tanpa perlu mengaktifkan venv:

| OS | Web | Web + link untuk HP | Chat terminal | Perintah lain |
|---|---|---|---|---|
| Linux, macOS | `./linux.sh` | `./linux.sh --tunnel` | `./linux.sh chat` | `./linux.sh check`, `./linux.sh setup`, `./linux.sh tools`, `./linux.sh addon list`, `./linux.sh web` (Python saja) |
| Windows | `windows.bat` | `windows.bat --tunnel` | `windows.bat chat` | `windows.bat check`, `windows.bat setup`, `windows.bat tools`, `windows.bat addon list`, `windows.bat web` |

Web jalan lewat **gateway Go** (`docs/GO_MIGRATION.md`): Go menyajikan file halaman sendiri dengan gzip dan meneruskan sisanya ke Python. Halaman chat termuat sekitar 4 kali lebih cepat (diukur: 37 ms jadi 8 ms, 1.268 KB jadi 340 KB). Gateway dibangun otomatis bila Go terpasang; tanpa Go, server Python jalan sendiri dan launcher menyebutnya.

`linux.sh` dan `windows.bat` memakai `.venv` sendiri, dan kalau `.venv` belum ada mereka menjalankan `scripts/setup.py` dulu (jadi langkah setup di atas juga boleh dilewati). Setiap kali web atau chat dinyalakan, launcher (`scripts/launch.py`) mematikan sesi SquidWings lama di port yang sama (termasuk layanan systemd yang menjalankannya), mengambil versi terbaru SquidWings dan skills dari GitHub, meng-compile yang sumbernya berubah (inti Rust dulu, lalu gateway Go dan worker Rust, dengan keterangan waktu setiap 20 detik), baru menjalankannya. Kalau inti Rust tidak bisa dibangun (Rust belum terpasang, linker C tidak ada, build gagal), launcher berhenti dan menyebut penyebab serta perintah pemasangannya, bukan menyalakan aplikasi yang lalu error. Gagal membangun gateway atau worker hanya dilaporkan: web tetap jalan dengan versi yang ada. Di komputer developer, tandai checkout-nya dengan `git config squidwings.dev true` supaya tidak ditarik dari GitHub. Opsi saja (`--tunnel`, `--port 9000`) adalah opsi gateway; `./linux.sh -h` menampilkan semuanya. `--tunnel` membuka link Cloudflare untuk HP ke gateway dan mengirimnya ke Telegram, atau memakai link tetap dari layanan `squidwings-tunnel` kalau layanan itu jalan (lihat [Link tetap untuk HP](#-link-tetap-untuk-hp)); aturan PIN akses sama seperti tanpa gateway (`REMOTE_PIN`). Perintah lain diteruskan ke `main.py`, dan `web` menjalankan server Python tanpa gateway.

Buka http://127.0.0.1:8080. Provider dan API key bisa diatur di halaman **Router**, atau salin `.env.example` ke `.env`.

| Langkah opsional | Perintah |
|---|---|
| Sandbox perintah agent | Linux: `sudo apt install bubblewrap`. macOS dan Windows: Docker Desktop. `SANDBOX_MODE=off` menjalankan perintah agent langsung di komputermu, tanpa isolasi |
| Cek sandbox benar-benar mengisolasi | `python main.py doctor` |
| Program pendukung (ffmpeg, Node.js, cloudflared, Tesseract, Pandoc, ...) | `python main.py tools`, lalu `python main.py tools install all` (tanpa sudo) |
| Add-on trading, Studio, atau Wi-Fi rumah | `python main.py addon install trading` (lihat [Add-on](#-add-on-trading-studio-dan-wi-fi-rumah)) |

Di Windows, panel Terminal memakai PowerShell lewat ConPTY dari inti Rust (tanpa paket tambahan), dan perintah agent memakai Git Bash kalau ada (kalau tidak, PowerShell). Diuji di Python 3.14 (direkomendasikan) dan 3.12.

**Sudah terpasang dengan Python lama?** Hentikan SquidWings, lalu jalankan `bash scripts/upgrade_python.sh`. Skrip ini memasang Python 3.14 lewat uv tanpa mengubah python3 bawaan sistem, menyimpan venv lama sebagai `.venv-py3.12`, membuat venv baru, lalu memeriksanya. Kalau ada langkah yang gagal, venv lama dikembalikan otomatis.

### 🔄 Pembaruan otomatis

Tidak perlu mengunduh ulang. Setiap kali dijalankan, SquidWings mengambil versi terbaru dari GitHub lalu memulai ulang dengan kode baru. Selama `chat` atau `web` berjalan, pengecekan diulang tiap 30 menit, dan web UI memberi tahu bila server perlu dijalankan ulang.

- **Hasil `git clone`:** langsung berjalan.
- **Hasil *Download ZIP*:** pada start pertama folder itu otomatis disambungkan ke repo ini (perlu `git` terpasang). Setelah itu pembaruannya sama seperti clone.
- **Perubahan Anda aman.** Hanya fast-forward. File yang Anda ubah tetap, dan bila pembaruan menyentuh file yang sama, pembaruan ditunda. `.env`, `workspace/`, dan data lain yang di-ignore tidak pernah disentuh.
- Perbarui sekarang: `python main.py update`. Matikan: `AUTO_UPDATE=false` di `.env`, atau `python main.py --no-update web`.

**Dari HP:** jawaban tetap dikerjakan di server walau layar mati atau pindah aplikasi; buka lagi halamannya dan jawabannya menyusul sendiri. Hanya tombol stop yang menghentikan.

### 📱 Link tetap untuk HP

Quick tunnel Cloudflare memberi alamat baru setiap kali cloudflared dinyalakan. Supaya restart aplikasi (misalnya setelah update) tidak mengganti link, jalankan penjaga link sebagai proses tersendiri:

```bash
python main.py tunnel --port 8080       # menjaga satu cloudflared ke gateway, berhenti dengan Ctrl+C
```

Penjaga menyimpan alamatnya di folder data (`tunnel/link.json`) dan mengirimnya ke Telegram hanya kalau alamatnya berubah. `./linux.sh --tunnel` memakai alamat itu dan tidak membuka tunnel sendiri, jadi `systemctl --user restart squidwings-web` atau update membiarkan link tetap sama. Link baru hanya muncul kalau cloudflared sendiri berhenti (komputer mati, internet putus lama), dan link itu langsung dikirim ke Telegram.

Di Linux, pasang penjaganya sebagai layanan systemd pengguna, misalnya `~/.config/systemd/user/squidwings-tunnel.service`:

```ini
[Unit]
Description=SquidWings: satu link Cloudflare tetap ke gateway :8080
After=network-online.target

[Service]
WorkingDirectory=/path/ke/SquidWings
ExecStart=/path/ke/SquidWings/.venv/bin/python main.py --no-update tunnel --port 8080
Restart=always
RestartSec=10

[Install]
WantedBy=default.target
```

Lalu `systemctl --user enable --now squidwings-tunnel`. Jangan me-restart layanan ini untuk update, karena itulah yang memegang link.

> [!IMPORTANT]
> **Akses dari luar.** Browser di komputer ini masuk tanpa login. Perangkat lain (lewat tunnel atau jaringan) perlu PIN akses dari `/access`, kecuali `REMOTE_PIN=off`. Dengan PIN mati, siapa pun yang punya URL tunnel bisa memakai agent dan membaca semua chat, jadi jaga link-nya. Situs lain tidak bisa memakai DNS rebinding untuk masuk: saat tunnel menyala, server hanya menerima alamat IP, `*.trycloudflare.com`, `*.ts.net`, dan nama di `WEB_ALLOWED_HOSTS`.

## ✨ Fitur

| Fitur | Keterangan |
|---|---|
| 💬 Terminal dan Web UI | Satu orchestrator yang sama untuk CLI dan browser |
| 🧑‍💻 AI coding agent | Membaca dan mengubah file, menjalankan perintah dan tes di sandbox, lalu memeriksa hasilnya |
| 🫶 Teman ngobrol dan tugas | Mendengarkan saat curhat, menjawab tugas dengan bahasa wajar, dan ingat isi chat sebelumnya |
| 📄 Baca dokumen | Teks dan gambar dari PDF, Word, PowerPoint, Excel, EPUB, ZIP, dan scan (OCR lokal) |
| 🔌 Provider bebas | Endpoint apa pun yang kompatibel dengan OpenAI. Daftar model diambil otomatis |
| 🧠 Execution harness | Verifikasi hasil, deteksi loop, perbaikan argumen tool, dan eskalasi ke model lebih kuat |
| 🧰 Toolbox | 144 tool (hitung, tanggal, satuan, tabel, uang, peta, cuaca, kurs, kalkulator risiko, Office, PDF, voice-over, video dan audio) yang tersembunyi sampai dibutuhkan |
| 🎬 Video dan audio | Unduh video, audio, atau subtitle dari YouTube dan ±1800 situs (yt-dlp), transkripsi lokal (faster-whisper), dan video dari kode yang dirender ke MP4 (HyperFrames atau Remotion) |
| 🎞️ Studio video | Editor motion di browser: klip, keyframe, catatan, dan chat AI untuk revisi |
| 📈 Trading | Panel MT4/MT5, model kuant dan neural, LLM analyst, simulasi, dan auto trade dengan stop loss |
| 📶 Wi-Fi rumah | Pantau dan atur router dari jauh: perangkat yang sedang dipakai atau tidur, kecepatan, blokir, password, channel. Baru ONT Huawei (diuji di EG8145V5) |
| 📑 Buat dokumen | Word, PowerPoint, Excel, CSV, dan PDF yang rapi, langsung muncul di chat untuk diunduh |
| 🗺️ Google Maps | Impor hasil scrape, saring dan rangking tempat, jarak, dan ekspor ke Excel atau GeoJSON |
| 👥 Tim agent | Alur ditulis sebagai langkah bernomor atau kanvas seperti n8n: minta input, beberapa AI bersamaan, syarat, jadwal, bot Telegram, dan database |
| 💬 Grup AI | Grup chat berisi AI dengan kerjaan masing-masing: admin membagi tugas, yang lain mengerjakan |
| 🔎 Riset web | Mencari (SearXNG, Brave), membuka beberapa halaman, membaca isinya, dan mencantumkan sumber |
| 🖥️ Terminal web | Terminal per chat di browser; agent bisa memakai sudo bila kamu izinkan |
| 🎙️ Suara dan brief | Bicara ke agent, jawaban dibacakan, dan ringkasan harian otomatis |
| 🗂️ Satu chat, satu set | Folder, memori, vault Obsidian, graph kode, skor aislop, dan mode Ponytail sendiri |
| 🛡️ Sandbox dan keamanan | Perintah agent terisolasi, policy engine, path jail, audit log, prompt shield, penyamaran rahasia |
| 🔀 Router model | Provider, URL, dan API key dari web; rotasi pintar, model default, dan pemakaian token |
| 📚 Skill dari GitHub | Repo skill (superpowers, anthropics/skills, GSAP, Remotion, humanizer, dan lainnya) di-clone dan diperbarui otomatis. Hanya skill penting yang aktif, sisanya tersimpan, dan skill pilihan ikut tersedia di Claude Code |

## 🧠 Dua mode model

| Mode | Perilaku |
|---|---|
| **Pilih sendiri** | Model yang kamu pilih di selector (atau `/model` di terminal) selalu dipakai. Kalau gagal, chat menjelaskan sebabnya (key ditolak, saldo habis, rate limit, model tidak ada, konteks kepanjangan, timeout, server error) dan **tidak** diam-diam pindah ke model lain |
| **Auto** | Autopilot (`ROUTING_QUALITY=smart`) memilih model termurah yang andal untuk tingkat kesulitan permintaan: easy ke model ringan, hard ke model terkuat. Kerja dengan tool tidak pernah ke model ringan, dan setelah giliran yang gagal giliran berikutnya naik satu tier. Alasannya tampil di chat |

`ROUTING_QUALITY=max` mengirim semua ke model terkuat, `balanced` memakai tabel di `brain/config/models_config.yaml`.

Supaya tetap pintar dan hemat saat skill dan tool makin banyak: indeks skill diurutkan dari yang paling relevan (tanpa batas buatan; konteks sampai 1 juta token), trigger dibobot menurut kelangkaannya, tool toolbox baru dikirim saat diminta, dan semua cache (klasifikasi, halaman web, indeks) dikelola di satu tempat dengan statistik di `/api/cache`. Detail di [brain/harness/README.md](brain/harness/README.md).

## 🧩 Add-on: trading, Studio, dan Wi-Fi rumah

Semuanya ada di repo ini (folder `addons/`), gratis, dan **mati bawaan**. Nyalakan dengan setup manual:

```bash
python main.py addon list              # apa saja, aktif atau mati, program yang belum ada
python main.py addon install trading   # pasang paket (torch, MetaTrader5 di Windows), nyalakan, tampilkan langkah manual OS ini
python main.py addon install studio    # cek dan pasang ffmpeg, nyalakan
python main.py addon install wifi      # build wifid (Rust), pasang layanan, nyalakan halaman Wi-Fi rumah
python main.py addon remove trading    # matikan lagi; file dan data tetap
```

Tiap add-on punya `addon.json` (file yang dibutuhkan, paket, program, langkah manual per OS) dan `README.md` sendiri.

- **Trading:** panel `/trading` dengan chart dan tiket order, jembatan EA MT4 dan adapter MT5, model kuant, otak neural, LLM analyst, simulasi live, auto trade dengan stop loss dan trailing stop, tool `trading_snapshot`, dan skill `analis-trading`. Pengaturannya ada di `addons/trading/env.enterprise.example`, dan panduannya di [docs/trading.md](docs/trading.md).
- **Studio video:** editor motion dengan keyframe, catatan, dan chat revisi.
- **Wi-Fi rumah:** halaman `/wifi` untuk memantau dan mengatur router, juga dari luar rumah lewat tunnel: perangkat tersambung dan apakah sedang dipakai, kecepatan langsung, pemakaian harian, blokir sementara, nama dan password Wi-Fi, channel dan lebar kanal, pindai Wi-Fi tetangga, restart, kabar ke Telegram. Isi `WIFI_ROUTER_HOST`, `WIFI_ROUTER_USER`, `WIFI_ROUTER_PASSWORD` di `.env`. **Baru mendukung ONT Huawei dengan halaman `.asp` (diuji di EG8145V5)**; merek lain belum. Panduan dan daftar yang sudah diuji di [addons/wifi/README.md](addons/wifi/README.md).

Saklarnya disimpan di `addons/enabled.json` (tidak ikut Git). `ADDON_TRADING=1` atau `ADDON_STUDIO=0` di `.env` mengalahkan saklar itu. Add-on yang mati atau filenya tidak lengkap disembunyikan, dan bagian lain tetap berjalan. Data trading (`addons/trading/data/`: jurnal, histori candle, bobot model) tidak ikut di repo.

> [!WARNING]
> Fitur trading tidak menjamin keuntungan. Uji di akun demo dulu; seluruh keputusan dan risiko trading ada pada pemakainya.

## 📁 Struktur file

Kode dibagi per segmen. Setiap folder punya `README.md` sendiri yang menjelaskan isinya.

```text
SquidWings/
├── main.py          entry point: chat, ask, web, tunnel, addon, skills, tools, doctor, trading
├── CLAUDE.md        konteks proyek untuk Claude Code (fork lalu buka claude di folder ini)
├── brain/           otak + harness: agent/ (orchestrator, loop, tim), harness/ (autopilot, skill & tool),
│                    classifier, memori, model, prompt, config, utils (cache, platform), security
├── input/           apa yang dikirim ke model: konteks, batas token, cara berpikir, gaya desain
├── skills/          panduan kerja: builtin/, skill GitHub (sources.json), adapters/
├── tools/           semua tool AI, satu folder per segmen, plus toolbox tersembunyi
├── web/             server FastAPI dan halaman chat
├── go/              web dalam Go: gateway (file halaman, gzip) di depan server Python
├── rust/            logika berat dalam Rust: worker (dokumen, PDF, cari file) dan core/ (harness yang dipindah)
├── addons/          fitur tambahan, mati bawaan: trading/, studio/, ide/, game/, wifi/
├── scripts/         setup.py, launch.py, toolchain.py, check_all.sh, tunnel.sh, upgrade_python.sh
├── tests/           test suite offline
├── site/            situs publik (squidwings.pages.dev): HTML statis, SEO, bahasa Indonesia dan Inggris
└── docs/            panduan lengkap
```

| Segmen | Baca |
|---|---|
| Otak, agent, model, cache | [brain/README.md](brain/README.md) |
| Harness: autopilot, skill & tool | [brain/harness/README.md](brain/harness/README.md) |
| Input ke model | [input/README.md](input/README.md) |
| Skill dan adapter | [skills/README.md](skills/README.md) |
| Tool | [tools/README.md](tools/README.md) |
| Web | [web/README.md](web/README.md) |
| Gateway Go | [go/README.md](go/README.md), [docs/GO_MIGRATION.md](docs/GO_MIGRATION.md) |
| Rust | [rust/README.md](rust/README.md), [docs/RUST_MIGRATION.md](docs/RUST_MIGRATION.md) |
| Add-on | [addons/README.md](addons/README.md) |
| Skrip | [scripts/README.md](scripts/README.md) |
| Test | [tests/README.md](tests/README.md) |
| Situs publik | [site/README.md](site/README.md) |

Folder yang dibuat saat jalan dan **tidak** ikut Git. Saat start, SquidWings memindahkan isinya ke folder data pengguna (Linux `~/.local/share/squidwings`, macOS `~/Library/Application Support/squidwings`, Windows `%LOCALAPPDATA%\squidwings`, atau `SQUIDWINGS_HOME`) dan meninggalkan link di tempat lama:

| Folder | Isi |
|---|---|
| `data/` | Log (`data/logs/`), audit chain (`data/audit.jsonl`), laporan (`data/reports/`). `SQUIDWINGS_DATA_DIR` memindahkannya |
| `workspace/` | Folder kerja tiap chat (`sessions/`) dan proyek dari `python main.py chat` (`projects/`) |
| `vault/` | Profil pengguna dan playbook, berlaku di semua chat |
| `web/data/` | Provider router, kredensial dari web, run tim |
| `brain/memory/chat_store/` | Riwayat chat |
| `.agent_memory/` | Statistik model, brief harian, riwayat gaya |
| `skills/.sources/` | Clone skill dari GitHub |
| `addons/enabled.json`, `addons/trading/data/` | Saklar add-on, data trading |

Karena tempat lamanya tinggal link, chat yang tersimpan dan menunjuk ke `workspace/` atau `vault/` dengan path lengkap tetap berfungsi. File lama yang dulu ditulis ke root (`*.log`, `audit.jsonl`, `logs/`, `reports/`) dipindah otomatis ke `data/` saat SquidWings start.

## ⚙️ Pengaturan

Pengaturan ada di tiga tempat. Yang di web langsung berlaku tanpa restart.

| Tempat | Untuk apa |
|---|---|
| `.env` | Semua pengaturan dasar. Contoh lengkap di [.env.example](.env.example). Tulis komentar di baris sendiri |
| Web → **Router & token** | Provider, URL, API key, model default, dan rotasi |
| Web → **Tim agent → Kredensial** | Token Telegram, Brave/SearXNG, dan URL database |
| `brain/config/models_config.yaml` | Batas konteks per model dan aturan routing tetap |
| `brain/config/providers.yaml` | Beberapa endpoint sekaligus |

<details>
<summary><b>Variabel <code>.env</code> utama</b></summary>

| Kelompok | Variabel |
|---|---|
| API | `API_BASE_URL`, `API_KEY`, `TIMEOUT_SECONDS`, `MAX_RETRIES` |
| Model | `DEFAULT_MODEL` (boleh kosong), `DEFAULT_TEMPERATURE`, `DEFAULT_MAX_TOKENS`, `MODEL_SYNC_EVERY_S` |
| Web UI | `WEB_HOST`, `WEB_PORT`, `WEB_ALLOWED_HOSTS` (domain tunnel sendiri), `WEB_ALLOWED_ORIGINS`, `WEB_TEAMS_ENABLED` |
| Akses dari luar | `REMOTE_PIN` (`off` mematikan PIN), `TELEGRAM_ACCESS_LINK` (`0` berhenti mengirim link ke Telegram) |
| Agent | `AGENT_TOOLS_ENABLED`, `AGENT_DISABLED_TOOLS`, `HARNESS_ADVISOR`, `SKILLS_DIR`, `SKILLS_DISABLED` |
| Sandbox | `SANDBOX_MODE`, `SANDBOX_NETWORK`, `SANDBOX_MEMORY_MB`, `SANDBOX_RO_PATHS` |
| Riset web | `SEARXNG_URL`, `BRAVE_SEARCH_API_KEY`, `WEB_BROWSER_ENABLED` |
| Memori | `HISTORY_SUMMARY_CHARS`, `HISTORY_MAX_TOKENS`, `OBSIDIAN_VAULT_PATH` |
| Ponytail | `PONYTAIL_MODE`, `PONYTAIL_TASKS` |
| Tim agent | `WEB_TEAMS_ENABLED`. Selebihnya (batas tim, Telegram, database, Google Sheets, SQLite) diatur di UI: Tim agent > Kredensial. Nama env lama tetap berlaku sebagai cadangan |
| Upload | `MAX_UPLOAD_MB`, `UPLOAD_INLINE_CHARS`, `DOCUMENT_OCR`, `OCR_MAX_IMAGES`, `OCR_TIER`, `OCR_IMAGE_S`, `OCR_TOTAL_S`, `SEND_IMAGES` |
| Alat lokal | `GRAPHIFY_AUTO`, `AISLOP_AUTO`, `TOOLS_AUTO_UPDATE` |
| Suara dan brief | `VOICE_LANG`, `VOICE_STT_MODEL`, `ELEVENLABS_API_KEY`, `DAILY_BRIEF`, `BRIEF_TIME` |
| Add-on | `ADDON_TRADING`, `ADDON_STUDIO`, `ADDON_WIFI` (`1` nyala, `0` mati; mengalahkan `python main.py addon …`). `ENTERPRISE_*=0` lama tetap mematikan |
| Wi-Fi rumah | `WIFI_ROUTER_TYPE`, `WIFI_ROUTER_HOST`, `WIFI_ROUTER_USER`, `WIFI_ROUTER_PASSWORD`, `WIFI_TELEGRAM` (contoh di `addons/wifi/env.example`) |

</details>

<details>
<summary><b>Menghubungkan provider</b></summary>

SquidWings memakai endpoint apa pun yang kompatibel dengan OpenAI Chat Completions. Isi dua baris ini di `.env`, atau tambahkan lewat halaman Router:

```bash
API_BASE_URL=https://openrouter.ai/api/v1
API_KEY=kunci-kamu
```

Lalu jalankan `python main.py models`. Tidak ada nama model yang tertanam di kode: daftarnya diambil dari `/models`, dan mode Auto memilih di antaranya.

| Provider | `API_BASE_URL` |
|---|---|
| OpenAI | `https://api.openai.com/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| Groq | `https://api.groq.com/openai/v1` |
| 9Router | `http://localhost:20128/v1` |
| Ollama | `http://localhost:11434/v1` |
| LM Studio | `http://localhost:1234/v1` |

Ollama dan LM Studio tetap butuh `API_KEY`, tetapi isinya boleh apa saja.

Nama model yang berisi `flash`, `mini`, atau `lite` dianggap murah dan dipakai untuk tugas mudah. Nama seperti `opus` dipakai untuk tugas sulit. Untuk memaksa satu model, isi `DEFAULT_MODEL`, atau tulis di `routing` pada `brain/config/models_config.yaml`. Bila endpoint tidak melaporkan batasnya, agent memakai perkiraan aman: konteks 32 ribu token dan output 4 ribu token.

</details>

<details>
<summary><b>Pilihan model pada mode Auto</b></summary>

- Kandidat diambil dari `brain/config/models_config.yaml` dan dari daftar model yang sedang dikembalikan API. Model baru dari provider ikut dicoba tanpa mengubah konfigurasi.
- Tugas mudah memakai model murah. Tugas sedang memakai semua model kecuali tier frontier. Tugas sulit memakai model yang dikonfigurasi.
- Tiap pilihan melihat catatan sukses, gagal, dan latensi model, ditambah sedikit acak supaya model baru tetap kebagian giliran.

Router menilai keandalan dan kecepatan, bukan mutu jawaban. Catatannya ada di `.agent_memory/model_stats.json`, hanya berisi angka per model, tanpa isi chat. Daftar model diambil ulang tiap 30 menit lewat `MODEL_SYNC_EVERY_S`.

</details>

<details>
<summary><b>Hasil riset web yang lebih baik</b></summary>

Tanpa API pencarian, agent memakai halaman hasil publik yang sering lemah. Pakai salah satu:

- **SearXNG:** gratis dan berjalan di mesinmu. Aktifkan `json` di `search.formats` pada `settings.yml`, lalu isi `SEARXNG_URL`.
- **Brave Search API:** isi `BRAVE_SEARCH_API_KEY`. Query dikirim ke Brave.

Agent tidak menembus CAPTCHA atau blokir bot. Situs yang menolak dilaporkan apa adanya.

</details>

## ▶️ Menjalankan

```bash
python main.py chat                     # terminal, dengan pilihan folder proyek
python main.py chat --project nama      # langsung ke workspace/projects/nama
python main.py ask "pertanyaan"         # satu pertanyaan
python main.py web                      # Web UI di http://127.0.0.1:8080
python main.py web --tunnel             # Web UI lewat Cloudflare Tunnel (memakai link tetap bila penjaga jalan)
python main.py tunnel                   # penjaga link tetap untuk HP (layanan squidwings-tunnel)
python main.py web --replace            # port dipakai SquidWings lama: matikan yang lama dulu
python main.py models                   # daftar model
python main.py health                   # cek koneksi API
python main.py doctor                   # uji isolasi sandbox
python main.py tools                    # program pendukung yang terpasang (ffmpeg, yt-dlp, Node, cloudflared, ...)
python main.py tools install            # pasang yang wajib dan belum ada, tanpa sudo
python main.py tools install all        # pasang semua yang belum ada, termasuk yang opsional
python main.py update                   # ambil versi terbaru dari GitHub sekarang
python main.py skills                   # skill dari GitHub: status (sync, update, link, search)
python main.py addon list               # add-on (trading, Studio, Wi-Fi, ...): status, install, enable, remove
python main.py trading                  # server trading port 80 untuk EA MT4 (add-on trading)
```

Perintah di dalam `chat`: `/model` (pilih dan kunci model), `/model auto` (balik ke Auto), `/model <id>`, `/cache` (statistik cache, `/cache clear`), `/stack`, `/ponytail`, `/memory`, `/chats`, `/brief`, `/voice`, `/sandbox`, `/status`, dan `/help`. Setiap jawaban diawali satu baris: jenis tugas, tingkat kesulitan, dan model (🔒 kalau dipilih sendiri, atau alasan pilihan Auto).

**Suara.** `/voice` merekam lewat mikrofon (perlu `arecord` atau `parecord`), mengubahnya jadi teks, lalu menampilkan hasilnya: Enter untuk kirim, atau ketik perbaikan. Pengenal suara memakai `faster-whisper` (lokal, sudah termasuk di `requirements.txt`; model diunduh sekali saat pertama dipakai). Bila tidak terpasang, `SpeechRecognition` dipakai, yang mengirim audio ke layanan online Google. Transkripsi audio dan video yang diunggah ke chat memakai mesin yang sama. `/voice on` membacakan jawaban dengan ElevenLabs (butuh API key dan `ffplay` atau `mpv`); `/voice status` menunjukkan apa yang sudah siap. Di Web UI ada tombol mikrofon di kotak pesan dan tombol *Bacakan* di bawah jawaban; keduanya memakai fitur suara browser, jadi tidak butuh key, dan pesan tidak pernah terkirim sendiri.

**Video dan audio.** Minta saja dalam chat, misalnya "ringkas video YouTube ini", "unduh audionya", "buat subtitle dari rekaman rapat ini", atau "bikin video intro 15 detik vertikal". Skill `video-audio` memilih tool-nya:

| Tool | Untuk |
|---|---|
| `media_info`, `media_download` | Info, video (MP4), audio (MP3), atau hanya subtitle dari satu link lewat yt-dlp. Hanya alamat publik, tidak pernah satu playlist sekaligus |
| `transcribe` | Suara ke `.txt`, `.srt`, `.vtt`, dan waktu per kata, dihitung di mesin ini |
| `video_new`, `video_docs`, `video_check`, `video_render` | Proyek **HyperFrames** (HTML + GSAP) atau **Remotion** (React), diperiksa, lalu dirender ke MP4 dan tampil di chat |
| `media_tools_status` | Apa yang terpasang dan perintah pasang untuk sisanya |

Program di luar Python (ffmpeg, Node.js 22+ untuk HyperFrames, Deno opsional untuk YouTube, cloudflared, Tesseract, Pandoc, ImageMagick, ExifTool, jq, dan lainnya) dicek dengan `python main.py tools` dan dipasang tanpa sudo dengan `python main.py tools install all`: lewat **Homebrew** bila ada, winget di Windows, atau unduhan resmi GitHub yang dicek SHA-256 (cloudflared). Agent memakai tool `program_install` yang sama, jadi `sudo apt install` untuk program ini tidak pernah menunggu password. Homebrew sendiri dipasang sekali dengan perintah resminya, yang ditampilkan oleh `python main.py tools`. yt-dlp ikut diperbarui otomatis setiap hari (`TOOLS_AUTO_UPDATE`), karena versi yang tertinggal beberapa bulan biasanya sudah tidak bisa mengunduh dari YouTube.

**Brief harian.** Sekali sehari agent merangkum chat sejak kemarin: yang dikerjakan, file yang dibuat atau diubah, dan yang masih menggantung (pesan belum dijawab, pertanyaan untukmu, langkah gagal). Terminal menampilkannya saat start pertama hari itu, Web UI sebagai kartu di halaman kosong, dan `/brief` kapan saja. Dibuat dengan aturan biasa tanpa memanggil model, disimpan di `.agent_memory/briefs/`.

## 📎 Mengunggah dokumen

Tekan ikon klip di kotak chat, pilih file, lalu kirim. Isi file diekstrak apa adanya, lalu agent sendiri yang membaca maksudnya.

| File | Teks | Gambar |
|---|---|---|
| PDF | Baris per baris, dengan tabel di tempatnya | Gambar di tiap halaman. Halaman scan jadi satu gambar utuh |
| Word, PowerPoint, Excel, EPUB, ZIP | Lewat MarkItDown | Semua gambar di dalam file |
| OpenDocument (`.odt`, `.odp`, `.ods`) | Dari isi dokumennya | Semua gambar di dalam file |
| Teks dan kode | Apa adanya | Tidak ada |

Teks lengkap masuk ke `uploads/` di folder chat, jadi agent bisa membukanya lagi tanpa unggah ulang. Gambar dan halaman scan dibaca OCR lokal (RapidOCR di CPU, tanpa internet, sekitar 3 detik per halaman). Gambar tidak dikirim ke model, kecuali `SEND_IMAGES=true`.

## 🗄️ Data dan memori

Setiap folder kerja punya memorinya sendiri:

| Komponen | Isi | Lokasi |
|---|---|---|
| Memori proyek | Keputusan, fakta, error, file, dan catatan per giliran | `.agent_memory/` |
| Vault | Catatan chat, bisa dibuka di Obsidian | `.vault/` |
| Graphify | Graph kode | `graphify-out/` |
| aislop | Skor kualitas kode | `.agent_memory/aislop.json` |
| Ponytail | Mode `off`, `lite`, `full`, atau `ultra` | `.agent_memory/session.json` |

Semua data ini diabaikan Git. Menghapus chat di web juga menghapus foldernya.

## 🛡️ Sandbox

`execute_command`, `run_checks`, dan tes dari verifikasi berjalan terisolasi lewat bubblewrap atau Docker. Agent hanya bisa menulis ke folder kerjanya; folder home, `.env`, dan kunci tidak terlihat. Internet di dalam sandbox **menyala** secara bawaan supaya `pip install` dan `npm install` jalan; `SANDBOX_NETWORK=false` mematikannya. `python main.py doctor` mencoba keluar dari sandbox dan melaporkan hasilnya.

Alat opsional yang aktif otomatis setelah terpasang:

```bash
npm install -g aislop        # skor kualitas kode
uv tool install graphifyy    # graph kode
```

## 📚 Dokumentasi

| Panduan | Isi |
|---|---|
| [Cara kerja agent](docs/cara-kerja-agent.md) | Harness, tier model, dan skill |
| [Router model](docs/router.md) | Provider, URL, dan API key dari web; rotasi, model default, dan pemakaian token |
| [Tim agent](docs/tim-agent.md) | Langkah, kanvas alur, jadwal, Telegram, dan database |
| [Grup AI](docs/grup-ai.md) | Grup chat berisi AI dengan kerjaan masing-masing |
| [Trading](docs/trading.md) | Panel, EA MT4, adapter MT5, model kuant, dan batas risiko |
| README per segmen | Lihat tabel di [Struktur file](#-struktur-file) |
| [Catatan perubahan](docs/CHANGELOG.md) | Apa yang berubah dan kapan |

## 🧪 Pengembangan

```bash
bash scripts/check_all.sh        # ruff, mypy, compile, pytest, import, Go (fmt, vet, test), Rust (fmt, clippy, test), ukuran repo
cargo test --workspace           # di folder rust/: tes Rust saja
python -m pytest -q              # test suite offline
python -m tests.routing_eval     # akurasi routing: jenis tugas, skill, dan tool per prompt
```

Kasus routing ada di `tests/eval_data/*.json`; menambah prompt tidak perlu menyentuh kode. Kasus bertanda `"gap": true` adalah kekurangan yang sudah diketahui: tesnya gagal-yang-diharapkan, jadi saat diperbaiki tes memintamu menghapus tandanya.

Test menyalakan kedua add-on sendiri dan memakai folder `data/` sementara, jadi tidak menyentuh data asli. Jangan pernah meng-commit `.env`: key disimpan di sana, dan `.env.example` hanya berisi contoh.

## 🩺 Troubleshooting

| Gejala | Solusi |
|---|---|
| Perintah agent ditolak | Linux: pasang bubblewrap. macOS/Windows: jalankan Docker Desktop (`SANDBOX_MODE=off` hanya kalau kamu menerima perintah jalan tanpa isolasi). Lalu `python main.py doctor` |
| Panel Terminal tidak jalan di Windows | Inti Rust belum dibangun: jalankan `windows.bat setup`, lalu `windows.bat check` |
| Koneksi ditolak | Periksa `API_BASE_URL` dan `API_KEY`, lalu jalankan `python main.py health` |
| Hasil riset kurang lengkap | Pasang SearXNG atau isi `BRAVE_SEARCH_API_KEY` |
| Gambar atau PDF scan tidak terbaca | Periksa `DOCUMENT_OCR=true` dan `pip install -r requirements.txt` (rapidocr). `OCR_TIER=max` untuk scan sangat sulit |
| Nilai env tidak terbaca | Pindahkan komentar ke baris sendiri |
| Menu tim tidak muncul | `.env` berisi `APP_ENV=development` mematikannya: atur `WEB_TEAMS_ENABLED=true` |
| Menu Trading atau Studio tidak ada | Add-on mati bawaan: `python main.py addon install trading` (atau `studio`), lalu restart |
| "This host is not allowed" | Domain tunnel sendiri (bukan `*.trycloudflare.com` atau `*.ts.net`): tambahkan namanya ke `WEB_ALLOWED_HOSTS` |
| Link HP berganti setiap restart | Jalankan penjaga link (`python main.py tunnel`, lihat [Link tetap untuk HP](#-link-tetap-untuk-hp)) |
| Port 8080 sudah terpakai | `web` pindah sendiri ke port kosong berikutnya. Untuk SquidWings lama, pakai `--replace` |

## 📜 Lisensi

SquidWings gratis dan untuk dibagikan, dirilis di bawah **GNU Affero General Public License v3.0** (AGPL-3.0-only), termasuk modul trading dan Studio. Teks lengkapnya ada di [LICENSE](LICENSE), sedangkan atribusi dan komponen pihak ketiga ada di [NOTICE](NOTICE).

Ringkasan singkat (bukan pengganti teks lisensi):

- **Bebas dipakai, diubah, dibagikan, dan di-fork**, termasuk untuk keperluan komersial.
- **Kode sumber tetap terbuka.** Jika kamu membagikan SquidWings atau turunannya, atau menjalankannya sebagai layanan yang diakses orang lain lewat jaringan (misalnya Web UI atau tunnel), kamu wajib menyediakan seluruh kode sumber versimu dengan lisensi yang sama.
- **Atribusi dipertahankan.** Pemberitahuan hak cipta, LICENSE, NOTICE, dan tautan ke repositori asli tidak boleh dihapus.
- Disediakan **tanpa jaminan apa pun**. Fitur trading tidak menjamin keuntungan. Komponen pihak ketiga (antara lain `animate` dan `humanizer-indonesia`, MIT) memakai lisensinya sendiri.

Dengan mengirim pull request, kamu setuju kontribusimu dilisensikan di bawah AGPL-3.0-only yang sama. Kalau membuat fork, kabari lewat issue di repositori ini. Itu hanya permintaan, bukan syarat lisensi.

## ⭐ Dukung proyek ini

Kalau SquidWings berguna, beri **bintang** di GitHub supaya lebih mudah ditemukan orang lain. Laporan bug, ide fitur, dan pull request sangat diterima lewat [Issues](https://github.com/zynxx24/SquidWings/issues).

## 🌏 In English

**SquidWings is a free, open-source AI agent (AGPL-3.0) that runs on your own machine, in the terminal or the browser.** It is an alternative to Claude Code, Cursor, Aider, and Open Interpreter that works with any OpenAI-compatible API, including OpenRouter, OpenAI, Groq, Ollama, and LM Studio. That covers Claude, GPT, Gemini, DeepSeek, Qwen, Llama, and local LLMs.

- **AI coding agent:** edits files, runs commands and tests in a bubblewrap or Docker sandbox, and checks its own work.
- **Execution harness:** result verification, loop detection, tool-argument repair, and escalation to a stronger model, so cheap models do more.
- **Multi-agent teams:** an n8n-style visual workflow canvas with schedules, Telegram bots, and databases.
- **Research and documents:** web search with sources, PDF and Office reading with local OCR, Word, Excel, PowerPoint, and PDF output.
- **Media:** YouTube and yt-dlp downloads, local Whisper transcription, video from code (HyperFrames, Remotion), and a browser motion editor.
- **Trading:** MT4/MT5 bridge, quant and neural models, LLM analyst, paper trading, and auto trade with stop loss.
- **Home Wi-Fi:** monitor and manage your router remotely (connected devices and whether they are in use, live speed, blocking, Wi-Fi password and channel). Huawei ONTs with the `.asp` web UI only for now (tested on EG8145V5).
- **Security:** sandboxed commands, policy engine, path jail, audit log, prompt-injection shield, and secret masking.

Heavy logic is in Rust (`rust/`), the web gateway in Go (`go/`), machine learning and the agent in Python. A separate `python main.py tunnel` service keeps one Cloudflare link for your phone, so restarting or updating the app keeps the same URL. Runs on Windows, macOS, and Linux (`./linux.sh setup` or `windows.bat setup` checks the tools, installs the packages and builds the Rust and Go parts). Trading, the video Studio and home Wi-Fi are optional add-ons, off until `python main.py addon install <name>`. Every top-level folder has its own README. The interface and docs are in Indonesian; dark-mode screenshots are [near the top](#-tampilan-mode-gelap). Quick start: see the commands [above](#-mulai-cepat), or the English page at [squidwings.pages.dev/en](https://squidwings.pages.dev/en/).

---

<sub>**Kata kunci:** AI agent open source, asisten AI Indonesia, AI agent bahasa Indonesia, alternatif Claude Code, alternatif Cursor, AI coding agent, terminal AI, CLI AI agent, chatbot AI lokal, LLM lokal, Ollama, OpenRouter, multi-agent, workflow otomatis seperti n8n, bot Telegram AI, riset web AI, baca PDF dengan AI, OCR, transkripsi Whisper, unduh YouTube, video AI, Remotion, trading bot MT4, MT5, XAUUSD, Python, FastAPI.</sub>
