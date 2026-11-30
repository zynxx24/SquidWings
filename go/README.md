# go/

SquidWings dalam Go. Pindahnya bertahap: rencana, fase, dan aturannya ada di `docs/GO_MIGRATION.md`.

| Folder | Isi |
|---|---|
| `cmd/squidwings/` | Gateway: menyalakan server Python di port internal, lalu berdiri di depannya |
| `internal/gateway/` | Menyajikan `/static` sendiri (gzip, header keamanan), meneruskan rute lain dan WebSocket ke Python, aturan lokal atau jarak jauh |
| `internal/worker/` | `squidwings worker`: bagian berat untuk Python lewat stdin/stdout (JSON per baris), dinyalakan `brain/utils/go_worker.py` |
| `internal/fsearch/` | `file_search`: teks atau regex di file workspace, dibaca paralel |
| `internal/webextract/` | Halaman HTML jadi Markdown ringkas, aturan sama dengan `web_reader.extract_page` |
| `internal/backend/` | Menyalakan dan mematikan server Python beserta proses anaknya (Linux, macOS, Windows) |

## Jalankan dan tes

```bash
./linux.sh                           # dari folder repo: http://127.0.0.1:8080, Python di 8090 (Windows: windows.bat)
./linux.sh --tunnel                  # plus link Cloudflare untuk HP ke gateway
./linux.sh -attach http://127.0.0.1:8090 -port 8081   # pakai server Python yang sudah jalan
cd go && go test ./...               # tes Go (juga dijalankan scripts/check_all.sh)
```

Fase 0 hanya untuk komputer ini (`--host` selain loopback ditolak). Akses dari HP lewat tunnel tetap memakai `main.py web --tunnel` sampai access PIN pindah ke Go di fase 3.

Hasil ukur fase 0 (2026-11-29, laptop 12 core, `app.js` dengan gzip): gateway 23.485 request per detik dengan 500 koneksi sekaligus, sekitar 0,23 ms CPU per request, RAM 37 MB. Server Python di mesin yang sama: sekitar 1,1 ms CPU per request, dan sebagian besar request ditolak rate limiter-nya (429) pada beban itu.
