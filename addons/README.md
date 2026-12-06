# addons/

Fitur tambahan yang **mati bawaan** dan butuh setup manual. Bagian lain harness tetap lengkap tanpa add-on.

| Add-on | Isi | Panduan |
|---|---|---|
| `trading/` | Model kuant, EA MT4, MT5, panel trading, 12 tool chat (program Rust) | [trading/README.md](trading/README.md) |
| `studio/` | Editor video motion dengan chat revisi dan render MP4 | [studio/README.md](studio/README.md) |
| `ide/` | IDE untuk file dan proyek buatan AI: editor, diff perubahan AI per giliran, kembalikan, pratinjau | [ide/README.md](ide/README.md) |
| `game/` | Game tembak 3D Riso Range: Battle Royale, Tarung Kill 100 kill, leaderboard, rompi dan helm; jalan di HP dan laptop | [game/README.md](game/README.md) |
| `wifi/` | Halaman Wi-Fi rumah: pantau dan atur router dari jauh (perangkat dipakai atau tidur, kecepatan, blokir, password, channel); baru ONT Huawei, diuji di EG8145V5; juga dari chat (4 tool di `wifid`) | [wifi/README.md](wifi/README.md) |
| `osint/` | Cari jejak digital: satu username di sampai 3000 situs (cara Maigret, database ikut upstream) dan situs .onion lewat Ahmia, dijawab dalam 2 detik; seluruhnya program Rust | [osint/README.md](osint/README.md) |

### Dari chat

Yang bisa dilakukan di halaman add-on juga bisa diminta di chat. Aksi yang menyentuh uang atau memutus perangkat
menunggu "ya" di pesanmu berikutnya.

| Add-on | Tool chat | Menunggu ya |
|---|---|---|
| `trading/` | `trading_snapshot` (selalu ada), order, close, ubah SL/TP, batal order, sambung/putus, auto trade, simulasi, lab, otak, analyst | order, close, ubah SL/TP, batal, mulai auto trade dan forward test, reset risiko, latih dari nol |
| `wifi/` | `wifi_status`, `wifi_history`, `wifi_scan`, `wifi_action` | blokir, ubah Wi-Fi, radio, setelan lanjut, optimasi channel, restart router |
| `osint/` | `username_search`, `darkweb_search` | tidak ada (hanya membaca) |
| `studio/` | `studio_*` (buat, edit, catatan, caption, cuplikan, duplikat), `studio_render` (MP4), `video_render` untuk video kode | tidak ada |
| `ide/` | file lewat tool file biasa; linimasa perubahan AI lewat `ai_changes`, `ai_change_diff`, `ai_change_restore` (inti, jalan juga tanpa add-on) | tidak ada (pengembalian bisa dikembalikan lagi) |
| `game/` | tidak ada: game-nya jalan penuh di browser, tanpa server yang bisa diperintah | |

```bash
python main.py addon list              # status semua add-on
python main.py addon install trading   # pasang paket, nyalakan, tampilkan langkah manual OS ini
python main.py addon enable studio     # nyalakan saja (paketnya sudah ada)
python main.py addon remove trading    # matikan; file dan data tetap
python main.py addon history osint     # perintah milik add-on (addon.json "commands"), misalnya update, approve, history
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

### Add-on berupa program (tanpa Python)

Add-on boleh berisi satu program Rust saja. `addon.json` memberi tahu harness cara membangun dan memakainya
(`addons/native.py`):

```json
"native": {"crate": "addons/contoh/rust", "binary": "addons/contoh/bin/contoh"},
"tools": {"group": {"name": "contoh", "label": "...", "keywords": "..."},
          "list": [{"name": "contoh_cari", "description": "...", "keywords": "...", "network": true,
                    "params": [{"name": "kata", "type": "str", "description": "..."}]}]},
"background": {"run": ["tick"], "every_s": 600},
"commands": {"update": ["command", "update"]}
```

- `addon install` membangun program dengan cargo di folder sementara. Kalau sumbernya berubah, program lama
  tetap menjawab sementara yang baru dibangun di latar.
- Tool dipanggil sebagai `<program> tool <nama>` dengan argumen JSON di stdin, dan menjawab satu objek JSON.
- `commands` dijalankan dengan `python main.py addon <perintah> <nama>`; program menjawab `{"ok", "lines"}`.
  Nama perintahnya harus ada di pilihan `addon` di `main.py`.
- `background` dijalankan tiap `every_s` detik saat online, selama server web atau chat terminal menyala
  (add-on OSINT memakainya untuk mengikuti database situs Maigret).
- Program mendapat `SQUIDWINGS_ADDON_DATA` (folder datanya di folder data pengguna) dan `SQUIDWINGS_UTC_OFFSET`.
- Isian per tool: `timeout_s` (batas waktu), `read_only: false` untuk tool yang mengubah sesuatu, `enum` pada
  parameter untuk pilihan tetap, dan `always: true` untuk tool yang selalu ada di daftar tool (bukan menunggu
  `find_tools`).
- `confirm: true`: aksi menunggu ya. Program dipanggil dulu dengan `confirmed: false`; kalau menjawab `ok`, `ask`
  (pertanyaan untuk user) dan `action` (persis apa yang akan berubah), belum ada yang dijalankan. Harness menjalankannya
  dengan `confirmed: true` dan `approved` berisi `action` itu hanya kalau pesan user berikutnya "ya". Model tidak bisa
  mengisi `confirmed` dan `approved` sendiri.

Saklarnya tersimpan di `addons/enabled.json` (tidak ikut Git). `ADDON_<NAMA>=1` atau `=0` di `.env` mengalahkan saklar itu. `manager.py` berisi logika install dan saklar.
