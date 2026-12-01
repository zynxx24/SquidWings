# Pindah ke Go: rencana

> **Diubah (2026-12-01):** Go sekarang khusus untuk web (gateway, rute, WebSocket). Kerja berat pindah ke Rust dan machine learning tetap di Python; pembagiannya di `docs/RUST_MIGRATION.md`. Worker Go (fase 0b) sudah dicabut dan diganti worker Rust. Fase di bawah yang berupa web tetap berlaku untuk Go.

Keputusan pemilik (2026-11-29): SquidWings ditulis ulang dalam Go dengan logika yang sama. Alasannya: Go menangani ribuan koneksi sekaligus (goroutine) dengan CPU dan RAM rendah, dan hasilnya satu file binary.

## Ukuran pekerjaan

| Bagian | Baris Python | Catatan |
|---|---|---|
| `brain/` | 39.338 | orchestrator, agent loop, router model, keamanan, memori, tim agent, Telegram |
| `tools/` | 20.036 | tool AI dan toolbox |
| `addons/` | 18.441 | trading, Studio, IDE |
| `skills/` | 5.980 | pemuat dan installer skill |
| `web/` | 3.124 | server FastAPI dan API halaman |
| `main.py` + `input/` | 4.149 | CLI dan perakitan konteks |
| tes | sekitar 27.000 | 2.233 tes |

Halaman web (`web/static`, HTML/CSS/JS) tidak ikut ditulis ulang: Go menyajikan file yang sama.

## Cara pindah: bertahap, aplikasi tetap jalan

Server Go berdiri di depan. Rute yang sudah ditulis dalam Go dijawab oleh Go, sisanya diteruskan ke server Python di port internal. Tiap fase memindahkan satu kelompok rute dan logikanya, lengkap dengan tes yang membandingkan jawaban Go dan Python. Python dicabut setelah tidak ada rute yang tersisa.

Yang tetap program luar (dipanggil Go sebagai proses, bukan ditulis ulang): `yt-dlp`, `ffmpeg`, `faster-whisper`, Node (HyperFrames, Remotion), mesin C Studio, dan model candle trading (torch). Di Python pun semuanya sudah berupa program atau library terpisah.

| Fase | Isi | Selesai bila |
|---|---|---|
| 0 | Gateway Go: menyalakan Python di port internal, menyajikan `/static` sendiri (gzip, cache), meneruskan rute lain dan WebSocket, header keamanan | `./linux.sh` membuka halaman chat yang sama; tes Go lulus |
| 0b | Worker Go untuk bagian berat: `file_search` dan baca halaman web (`extract_page`), dinyalakan Python sendiri | selesai 2026-11-29, lihat bagian di bawah |
| 1 | Rute baca: `/api/health`, `/api/config`, `/api/models`, `/api/sessions`, `/api/cache`, `/api/brief` | jawaban Go sama dengan Python untuk data yang sama |
| 2 | Klien model dan router: provider, key, harga, autopilot (Auto hemat), penjelasan error model terkunci | tes router lama ditulis ulang dan lulus |
| 3 | Keamanan: access PIN, cookie, link sekali ketuk, rate limit, penjaga perintah (`command_risk`), taint | serangan skill `redhat` nol celah |
| 4 | Agent loop dan tool inti: file, shell (lewat penjaga), web search, fetch, share_file | satu giliran chat lengkap di Go |
| 5 | Orchestrator, sesi per chat, memori, skill, relevance (BM25), cache per sesi | WebSocket `/ws/chat` dijawab Go |
| 6 | Tim agent, Telegram (termasuk tombol pemilik), tabel data | alur Telegram berjalan di Go |
| 7 | Terminal web (PTY), preview, tunnel, update otomatis | Python hanya tersisa untuk add-on |
| 8 | Add-on Studio, IDE, trading | Python dicabut |

## Aturan selama pindah

- Satu fase satu commit (atau beberapa), tiap commit lulus `bash scripts/check_all.sh` dan `go test ./...`.
- Logika disalin, bukan dikarang ulang: tiap fungsi Go menyebut file Python asalnya di komentarnya.
- Keamanan tidak turun: permintaan dari luar komputer selalu ditandai sebagai jarak jauh, sehingga PIN tetap berlaku.
- Storage: sisa disk sekitar 5 GB. Toolchain Go sudah terpasang; cache build Go dibersihkan dengan `go clean -cache` bila perlu.

## Fase 0: yang ada sekarang

`go/cmd/squidwings` adalah gateway. Sejak 2026-12-01 gateway ini yang dijalankan launcher secara bawaan: `./linux.sh` (Windows: `windows.bat`, atau `cd go && go run ./cmd/squidwings`).

- Gateway mendengarkan di `127.0.0.1:8080` dan menyalakan `main.py web` di `127.0.0.1:8090`.
- `/static/...` (kecuali folder add-on) dijawab Go untuk browser di komputer ini, dengan gzip dan header keamanan yang sama dengan `brain/security/headers.py`. Permintaan dari luar tetap lewat Python, supaya PIN akses berlaku.
- Rute lain, Server-Sent Events, dan WebSocket diteruskan ke Python apa adanya.
- `--tunnel` membuka link Cloudflare ke gateway (Python membuka tunnelnya dengan `--tunnel-port`). Header tunnel (`Cf-Connecting-Ip`) diteruskan apa adanya, jadi Python tetap menganggapnya jarak jauh dan aturan PIN (`REMOTE_PIN`) sama seperti tanpa gateway. Gateway menolak `--host` selain loopback sampai Fase 3 memindahkan access PIN ke Go.
- Python di belakang gateway tetap update sendiri dari GitHub (saat menyala dan tiap 12 jam); `-no-update` mematikannya. Gateway Go yang ikut berubah dibangun ulang oleh launcher saat dijalankan berikutnya.
- Diukur 2026-12-01, 23 file statis halaman chat: Python 37 ms dan 1.268 KB, gateway 8 ms dan 340 KB (gzip). Logika chat (model, tool) masih Python sampai fase berikutnya.

## Fase 0b: bagian berat di worker Go

Diukur dulu, baru dipindah. Memilih tool dan skill (1 sampai 7 ms) dan menjalankan tool file kecil (2 sampai 5 ms) sudah cepat, jadi tetap di Python. Yang berat:

| Bagian | Python | Go | Kesamaan hasil |
|---|---|---|---|
| Baca halaman web 600 KB (`extract_page`) | 1.717 ms | 179 ms | sama per kata; halaman kalibrasi sama byte demi byte |
| 8 halaman asli (Wikipedia, docs Python, MDN, blog Go, PEP 8, GitHub, HN) | 1.502 ms, RAM puncak 90 MB | 247 ms, 54 + 20 MB | 99,2 sampai 100% kata sama; HN: Python hanya tabel kosong, Go berisi |
| `file_search` teks di 2.865 file | 343 sampai 423 ms | 50 sampai 113 ms | sama (jumlah, file, baris, teks) |
| `file_search` yang cepat berhenti | 15 sampai 50 ms | 20 sampai 60 ms | sama |

Cara kerjanya (tetap satu run):

- `brain/utils/go_worker.py` menyalakan `go/bin/squidwings worker` sebagai proses anak. Permintaan dan jawaban berupa JSON per baris lewat stdin/stdout: tanpa port, tidak bisa dijangkau dari jaringan. Worker berhenti saat Python berhenti, juga bila Python dimatikan paksa.
- Binary dibangun otomatis di belakang (`go build`) bila belum ada atau lebih tua dari kode Go, misalnya setelah update. Selama itu, dan di mesin tanpa Go, Python yang mengerjakan, dan log menyebutnya sekali.
- Regex yang hanya dibaca sama oleh mesin Python (`\b`, look-around, back-reference, `\A`, `\Z`) tetap dikerjakan Python. Baris dicocokkan beserta `\n`-nya, seperti Python, sehingga `$`, `\s` dan `[^x]` berarti sama.
- Bedanya yang disengaja: file dibaca urut nama (Python: urut direktori). Hasilnya selalu sama, tapi bila batas `max_files` atau `max_hits` memotong, file yang terbaca duluan bisa berbeda.
- `SQUIDWINGS_GO_WORKER=off` mematikannya.
