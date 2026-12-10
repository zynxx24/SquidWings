# Menjalankan SquidWings

Detail dari [README](../README.md): apa yang dikerjakan launcher, pembaruan otomatis, link untuk HP, semua perintah, suara, video, unggah dokumen, dan di mana data disimpan.

## Launcher

Web jalan lewat **gateway Go** (`docs/GO_MIGRATION.md`): Go menyajikan file halaman sendiri dengan gzip dan meneruskan sisanya ke Python. Halaman chat termuat sekitar 4 kali lebih cepat (diukur: 37 ms jadi 8 ms, 1.268 KB jadi 340 KB). Gateway dibangun otomatis bila Go terpasang; tanpa Go, server Python jalan sendiri dan launcher menyebutnya.

`linux.sh` dan `windows.bat` memakai `.venv` sendiri, dan kalau `.venv` belum ada mereka menjalankan `scripts/setup.py` dulu (jadi langkah `setup` boleh dilewati). Setiap kali web atau chat dinyalakan, launcher (`scripts/launch.py`) mematikan sesi SquidWings lama di port yang sama (termasuk layanan systemd yang menjalankannya), mengambil versi terbaru SquidWings dan skills dari GitHub, meng-compile yang sumbernya berubah (inti Rust dulu, lalu gateway Go dan worker Rust, dengan keterangan waktu setiap 20 detik), baru menjalankannya. Kalau inti Rust tidak bisa dibangun (Rust belum terpasang, linker C tidak ada, build gagal), launcher berhenti dan menyebut penyebab serta perintah pemasangannya, bukan menyalakan aplikasi yang lalu error. Gagal membangun gateway atau worker hanya dilaporkan: web tetap jalan dengan versi yang ada. Di komputer developer, tandai checkout-nya dengan `git config squidwings.dev true` supaya tidak ditarik dari GitHub. Opsi saja (`--tunnel`, `--port 9000`) adalah opsi gateway; `./linux.sh -h` menampilkan semuanya. `--tunnel` membuka link Cloudflare untuk HP ke gateway dan mengirimnya ke Telegram, atau memakai link tetap dari layanan `squidwings-tunnel` kalau layanan itu jalan (lihat [Link tetap untuk HP](#link-tetap-untuk-hp)); aturan PIN akses sama seperti tanpa gateway (`REMOTE_PIN`). Perintah lain diteruskan ke `main.py`, dan `web` menjalankan server Python tanpa gateway.

Di Windows, panel Terminal memakai PowerShell lewat ConPTY dari inti Rust (tanpa paket tambahan), dan perintah agent memakai Git Bash kalau ada (kalau tidak, PowerShell). Diuji di Python 3.14 (direkomendasikan) dan 3.12.

**Sudah terpasang dengan Python lama?** Hentikan SquidWings, lalu jalankan `bash scripts/upgrade_python.sh`. Skrip ini memasang Python 3.14 lewat uv tanpa mengubah python3 bawaan sistem, menyimpan venv lama sebagai `.venv-py3.12`, membuat venv baru, lalu memeriksanya. Kalau ada langkah yang gagal, venv lama dikembalikan otomatis.

## Pembaruan otomatis

Tidak perlu mengunduh ulang. Setiap kali dijalankan, SquidWings mengambil versi terbaru dari GitHub lalu memulai ulang dengan kode baru. Selama `chat` atau `web` berjalan, pengecekan diulang tiap 30 menit, dan web UI memberi tahu bila server perlu dijalankan ulang.

- **Hasil `git clone`:** langsung berjalan.
- **Hasil *Download ZIP*:** pada start pertama folder itu otomatis disambungkan ke repo ini (perlu `git` terpasang). Setelah itu pembaruannya sama seperti clone.
- **Perubahan Anda aman.** Hanya fast-forward. File yang Anda ubah tetap, dan bila pembaruan menyentuh file yang sama, pembaruan ditunda. `.env`, `workspace/`, dan data lain yang di-ignore tidak pernah disentuh.
- Perbarui sekarang: `python main.py update`. Matikan: `AUTO_UPDATE=false` di `.env`, atau `python main.py --no-update web`.

**Dari HP:** jawaban tetap dikerjakan di server walau layar mati atau pindah aplikasi; buka lagi halamannya dan jawabannya menyusul sendiri. Hanya tombol stop yang menghentikan.

## Link tetap untuk HP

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

## Semua perintah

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

## Suara, video, dan brief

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

## Mengunggah dokumen

Tekan ikon klip di kotak chat, pilih file, lalu kirim. Isi file diekstrak apa adanya, lalu agent sendiri yang membaca maksudnya.

| File | Teks | Gambar |
|---|---|---|
| PDF | Baris per baris, dengan tabel di tempatnya | Gambar di tiap halaman. Halaman scan jadi satu gambar utuh |
| Word, PowerPoint, Excel, EPUB, ZIP | Lewat MarkItDown | Semua gambar di dalam file |
| OpenDocument (`.odt`, `.odp`, `.ods`) | Dari isi dokumennya | Semua gambar di dalam file |
| Teks dan kode | Apa adanya | Tidak ada |

Teks lengkap masuk ke `uploads/` di folder chat, jadi agent bisa membukanya lagi tanpa unggah ulang. Gambar dan halaman scan dibaca OCR lokal (RapidOCR di CPU, tanpa internet, sekitar 3 detik per halaman). Gambar tidak dikirim ke model, kecuali `SEND_IMAGES=true`.

## Data dan memori

Setiap folder kerja punya memorinya sendiri:

| Komponen | Isi | Lokasi |
|---|---|---|
| Memori proyek | Keputusan, fakta, error, file, dan catatan per giliran | `.agent_memory/` |
| Vault | Catatan chat, bisa dibuka di Obsidian | `.vault/` |
| Graphify | Graph kode | `graphify-out/` |
| aislop | Skor kualitas kode | `.agent_memory/aislop.json` |
| Ponytail | Mode `off`, `lite`, `full`, atau `ultra` | `.agent_memory/session.json` |

Semua data ini diabaikan Git. Menghapus chat di web juga menghapus foldernya.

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
