# go/

Bagian web SquidWings dalam Go (gateway, rute, WebSocket). Kerja berat ada di `rust/`, machine learning di Python; pembagiannya di `docs/RUST_MIGRATION.md`, fase web di `docs/GO_MIGRATION.md`.

| Folder | Isi |
|---|---|
| `cmd/squidwings/` | Gateway: menyalakan server Python di port internal, lalu berdiri di depannya |
| `internal/gateway/` | Menyajikan `/static` sendiri (gzip, header keamanan, cache setahun untuk URL bersidik `?v=` dari `web/asset_version.py`), meneruskan rute lain dan WebSocket ke Python, aturan lokal atau jarak jauh |
| `internal/mabar/` | Server game online (add-on game): ruang, bot, peta yang sama persis dengan browser, penilaian tembakan. Dipasang di `/game/ws` dan di port khusus game (`--game-port`, bawaan 8095, 0 = mati) |
| `internal/backend/` | Menyalakan dan mematikan server Python beserta proses anaknya (Linux, macOS, Windows) |

## Jalankan dan tes

```bash
./linux.sh                           # dari folder repo: http://127.0.0.1:8080, Python di 8090 (Windows: windows.bat)
./linux.sh --tunnel                  # plus link Cloudflare untuk HP ke gateway (link tetap dari squidwings-tunnel bila jalan)
./linux.sh -attach http://127.0.0.1:8090 -port 8081   # pakai server Python yang sudah jalan
cd go && go test ./...               # tes Go (juga dijalankan scripts/check_all.sh)
```

`--host` selain loopback ditolak. Akses dari HP lewat `--tunnel`: tunnel menunjuk ke gateway, dan gateway meneruskan header tunnel ke Python, jadi PIN akses dan pemeriksaan Host (anti DNS rebinding) tetap dijalankan Python (`brain/security/web_access.py`). File `/static` hanya disajikan Go sendiri untuk browser di komputer ini; perangkat lain lewat Python. Link yang tidak berganti saat aplikasi direstart dijaga `python main.py tunnel` (lihat README utama).

Hasil ukur fase 0 (2026-11-29, laptop 12 core, `app.js` dengan gzip): gateway 23.485 request per detik dengan 500 koneksi sekaligus, sekitar 0,23 ms CPU per request, RAM 37 MB. Server Python di mesin yang sama: sekitar 1,1 ms CPU per request, dan sebagian besar request ditolak rate limiter-nya (429) pada beban itu.
