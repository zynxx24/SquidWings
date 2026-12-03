# addons/

Fitur tambahan yang **mati bawaan** dan butuh setup manual. Bagian lain harness tetap lengkap tanpa add-on.

| Add-on | Isi | Panduan |
|---|---|---|
| `trading/` | Model kuant, EA MT4, MT5, panel trading, tool `trading_snapshot` | [trading/README.md](trading/README.md) |
| `studio/` | Editor video motion dengan chat revisi dan render MP4 | [studio/README.md](studio/README.md) |
| `ide/` | IDE untuk file dan proyek buatan AI: editor, diff perubahan AI per giliran, kembalikan, pratinjau | [ide/README.md](ide/README.md) |
| `game/` | Game tembak 3D Riso Range: Battle Royale, Tarung Kill 100 kill, leaderboard, rompi dan helm; jalan di HP dan laptop | [game/README.md](game/README.md) |
| `wifi/` | Halaman Wi-Fi rumah: pantau dan atur router dari jauh (perangkat dipakai atau tidur, kecepatan, blokir, password, channel); baru ONT Huawei, diuji di EG8145V5 | [wifi/README.md](wifi/README.md) |

```bash
python main.py addon list              # status semua add-on
python main.py addon install trading   # pasang paket, nyalakan, tampilkan langkah manual OS ini
python main.py addon enable studio     # nyalakan saja (paketnya sudah ada)
python main.py addon remove trading    # matikan; file dan data tetap
```

## Isi satu add-on

```text
addons/<nama>/
├── addon.json         file wajib, requirements, program, langkah manual per OS (windows, linux, macos)
├── requirements.txt   paket Python tambahan
├── README.md
├── web/               API dan halaman (dipasang di /static/<nama>/)
├── tools/             tool agent, didaftarkan hanya saat aktif
└── skills/            skill, dimuat hanya saat aktif
```

### Halaman sendiri di menu

Add-on bisa punya halaman sendiri, dengan tombol di menu kiri dan palet perintah, lewat bagian `page` di `addon.json`:

```json
"page": {
  "path": "/contoh", "title": "Contoh", "icon": "app", "hint": "satu baris penjelasan",
  "index": "addons/contoh/web/static/index.html", "static": "addons/contoh/web/static",
  "api": "addons.contoh.web.api:router", "start": "addons.contoh.web.api:start"
}
```

`index` dibuka di dalam halaman chat (atau langsung dengan `?embed=1`), `static` dipasang di `/static/<nama>/`, `api` adalah `APIRouter` FastAPI, dan `start` dipanggil sekali saat server menyala. Semua file harus di dalam folder add-on, dan `api` serta `start` harus di paket `addons.<nama>.`; halaman yang tidak memenuhi syarat diabaikan. Halaman hanya muncul saat add-on aktif.

Saklarnya tersimpan di `addons/enabled.json` (tidak ikut Git). `ADDON_<NAMA>=1` atau `=0` di `.env` mengalahkan saklar itu. `manager.py` berisi logika install dan saklar.
