# addons/osint/

Add-on OSINT: cari jejak digital dari sumber terbuka. Mati bawaan.

| Tool | Isi |
|---|---|
| `username_search` | Satu username dicek di situs populer (sampai 3000 dari 15.700+ situs aktif), dengan cara Maigret: hasilnya akun yang ditemukan, yang tidak ada, dan situs yang tidak bisa dicek (diblokir, captcha, timeout) |
| `darkweb_search` | Cari situs .onion lewat indeks [Ahmia](https://ahmia.fi), tanpa Tor: judul, alamat, cuplikan, kapan terakhir terlihat |

Skill `osint` menjelaskan cara memakainya dengan jujur dan aman. Untuk metadata foto dan dokumen ada skill
bawaan `exiftool`.

## Pasang

```bash
python main.py addon install osint     # build mesin Rust (sekitar 30 detik), lalu nyalakan
python main.py addon history osint     # database situs yang dipakai dan riwayat update-nya
python main.py addon update osint      # cek update database sekarang
python main.py addon approve osint     # pakai update yang menunggu (kalau SKILL_SOURCES_AUTO_APPROVE=0)
```

Butuh Rust (`cargo`, https://rustup.rs). Restart server web supaya tool-nya ikut dimuat.

## Isi

```text
addons/osint/
├── rust/          mesin `osint` (Rust): cek username, Ahmia, update database
│   └── src/
│       ├── check.rs          satu situs: permintaan, halaman error, keputusan (checking.py Maigret)
│       ├── sites.rs          database situs: gabung engine, urut peringkat (sites.py Maigret)
│       ├── common_errors.rs  tulisan halaman blokir dan captcha (errors.py Maigret)
│       ├── ahmia.rs          pencarian .onion lewat Ahmia
│       ├── update.rs         database ikut upstream: cek, unduh, periksa, pin, riwayat
│       └── http.rs           klien HTTP (ureq, rustls)
├── data/          database situs Maigret (bawaan, cadangan) dan lisensinya
├── service.py     build, jalankan, jadwal update (lem Python sementara)
├── tools/         tool agent
└── skills/osint/  panduan untuk agent
```

## Database situs ikut upstream

Database situs dari [Maigret](https://github.com/soxoj/maigret) (MIT, `data/MAIGRET_LICENSE`) diperbarui seperti
skill dari GitHub, dengan pengaturan yang sama:

- Dicek sesering skill (`SKILL_SOURCES_UPDATE_HOURS`, 0 = tidak pernah) saat online. Commit terbaru dibaca dari
  endpoint git GitHub (yang dibaca `git ls-remote`), bukan dari REST API yang dibatasi 60 panggilan per jam.
- `data.json` pada commit itu diunduh dan diperiksa: harus JSON, minimal 1000 situs, dan tidak menyusut lebih
  dari separuh. Yang gagal ditolak, dicatat sebagai `last_error`, dan database lama tetap dipakai.
- Lolos: disimpan di folder data pengguna (`~/.local/share/squidwings/addons/osint/`), pin pindah, dan riwayat
  mencatat commit lama dan baru serta situs yang bertambah, hilang, dan berubah.
- `SKILL_SOURCES_AUTO_APPROVE=0`: update menunggu `python main.py addon approve osint`.
- Salinan di `data/` (commit `8bc4672`) dipakai kalau belum ada update atau update-nya rusak.

## Batas

- Situs yang butuh Tor, I2P, atau DNS khusus dilewati. Situs dengan proteksi bot berat bisa masuk "tidak bisa
  dicek"; itu dilaporkan, bukan dianggap tidak ada.
- "Ditemukan" berarti profil dengan username itu ada, bukan bukti pemiliknya orang yang sama.
- Ahmia hanya mengindeks sebagian situs .onion, dan membukanya butuh Tor Browser.

## Tes

```bash
cd addons/osint/rust && cargo test --release         # logika Maigret, Ahmia, update (tanpa internet)
.venv/bin/python -m pytest -q tests/test_osint_addon.py   # mesin utuh lewat server HTTP lokal
```
