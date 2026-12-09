# web/

Server web (FastAPI) dan halaman chat. Halaman add-on (trading, Studio, IDE) ada di folder add-on masing-masing dan dipasang di `/static/<add-on>/` saat add-on aktif.

| File / folder | Isi |
|---|---|
| `server.py` | Server utama: chat, upload, terminal, preview, halaman, pemasangan API add-on, dan perubahan file per giliran (`/api/session/{id}/changes`) |
| `team_api.py` | API alur kerja (tim agent): simpan, aktif/nonaktif, jalankan, tes satu node, kredensial |
| `group_api.py` | API Grup AI: grup, anggota, pesan, dan aliran kabar (SSE) |
| `router_api.py` | API halaman Router (provider, model default, harga, token) |
| `quick_api.py` | Menu cepat di chat: daftar aksi, saran otomatis untuk link dan file, instruksi aksi AI, info video. Download-nya berjalan sebagai giliran chat `{"type": "quick"}` di WebSocket. Juga tombol klien (`/api/quick/clients`), lihat di bawah |
| `db_api.py` | API halaman Database (`/database`): satu pintu `POST /api/db/call` untuk semua aksi database harness, unduh ekspor (`GET /api/db/export`), impor file yang sudah diunggah (`POST /api/db/import`). Membaca bebas; mengubah dan SQL dari luar komputer ini butuh PIN router (`can_edit`) |
| `asset_version.py` | Sidik file statis: setiap `src` dan `href` ke `/static/...` di halaman diberi `?v=<sidik>` (dari ukuran dan waktu ubah file). URL bersidik disimpan browser setahun (`private, max-age=31536000, immutable`, dari `brain/security/web_access.py` dan gateway Go), jadi membuka halaman lewat tunnel tidak menanyakan ulang setiap file. File yang diubah dapat sidik baru, jadi tidak pernah basi. File yang dimuat belakangan (KaTeX, xterm, kode Tim agent) didaftar di `<template id="lazy-assets">` di `static/index.html` supaya ikut bersidik |
| `live_socket.py` | `/ws/live`: aliran kabar (SSE) lewat WebSocket. Tunnel Cloudflare menahan SSE sampai respons selesai, jadi Grup AI, Tim agent, dan Studio membaca kabarnya lewat sini (`static/js/live.js`, `SQLive`). Permintaan di dalamnya tetap melewati semua middleware |
| `data_api.py` | API Tabel data: sumber, tabel, baris, kolom, dan relasi antar tabel |
| `browser_api.py` | Formulir login asisten digital (`/browser/login`): email dan password situs disimpan terenkripsi, tidak lewat chat |
| `static/` | Halaman chat (`index.html`, `js/`, `css/`), halaman Router (`router/`), formulir login asisten (`browser/`), font (`vendor/`) |
| `static/js/flowsteps.js` | Menerjemahkan garis alur jadi langkah bernomor dan sebaliknya, tanpa DOM (dites lewat node di `tests/test_flow_steps.py`). `teamsteps.js` menggambarnya, `team.js` kanvas dan sisanya |
| `static/js/groups.js` | Halaman Grup AI (gaya iPhone: daftar bergrup, gelembung pesan, panel Info) |
| `static/database/` | Halaman Database: pohon database dan tabel, grid data (ubah sel, filter, urut, halaman), Struktur (seret kolom untuk mengubah urutan), Desain (kartu tabel yang diseret, tarik garis untuk relasi), SQL, Operasi (impor, ekspor, salin, cek, VACUUM). Menu klik kanan dan tekan lama di semua item |
| `static/js/live.js` | `SQLive`: pengganti `EventSource` lewat `/ws/live`, tersambung lagi sendiri |
| `static/js/clientmenu.js` | Tombol klien di Menu cepat: foto tagihan jadi baris CSV |
| `static/js/chatwidgets.js` | Blok di jawaban AI yang digambar jadi sesuatu untuk diketuk: ` ```pilihan ` (tombol jawaban, `@lokasi` untuk lokasi pengguna), ` ```tempat ` (kartu tempat bertab dengan peta) dan ` ```rute ` (peta rute, Google Maps, langkah). Kartu diambil dari `/api/session/<chat>/widget/<id>` (`brain/utils/chat_widgets.py`); peta memakai Leaflet di `vendor/leaflet/` dan tile OpenStreetMap |
| `tailwind/` | Konfigurasi Tailwind (prefix `tw-`) |
| `data/` | Kredensial dari web, provider router, run tim (tidak ikut Git) |

Selector model punya dua mode: **Auto (hemat)** atau satu model yang dipilih (dikunci; kalau error, alasannya tampil di chat). Pada Auto, alasan pilihan autopilot tampil di langkah-langkah jawaban. Statistik cache: `GET /api/cache`, kosongkan: `POST /api/cache/clear`.

Jalankan dengan `python main.py web`, lalu buka http://127.0.0.1:8080. Warna tema dibuat oleh `scripts/build_ui_palettes.py` ke `static/css/tokens.css`.

## Tombol klien di Menu cepat

Taruh `menu.json` di folder proyek klien, `workspace/projects/<folder>/menu.json`. Tombolnya muncul saat Menu cepat dibuka lagi, tanpa menjalankan ulang aplikasi:

```json
{"client": "Bu Sari", "title": "Tagihan listrik ke CSV", "job": "pln", "csv": "tagihan-listrik.csv"}
```

`job` baru ada satu: `pln`, rekening PLN dengan meter LWBP dan WBP (`brain/utils/pln_bill.py`). CSV-nya dibuat di folder yang sama, dan 17 kolom pertamanya mengikuti urutan kolom Excel rekap listrik. Nama dan data klien hanya ada di folder itu, tidak pernah di git.
