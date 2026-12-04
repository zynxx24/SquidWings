# addons/osint/

Add-on OSINT: cari jejak digital dari sumber terbuka. Mati bawaan. Seluruhnya satu program Rust (`osint`)
plus datanya; tidak ada Python di folder ini. Harness menjalankannya lewat `addon.json` (`addons/native.py`).

| Tool | Isi |
|---|---|
| `username_search` | Satu username dicek di situs populer (sampai 3000 dari 15.700+ situs aktif), dengan cara Maigret: hasilnya akun yang ditemukan, yang tidak ada, dan situs yang tidak bisa dicek (diblokir, captcha, belum selesai) |
| `darkweb_search` | Cari situs .onion lewat indeks [Ahmia](https://ahmia.fi), tanpa Tor: judul, alamat, cuplikan, kapan terakhir terlihat |

## Menjawab dalam 2 detik

Kedua tool menjawab paling lama 2 detik (program 1,75 detik, sisanya untuk aplikasi). Supaya sebanyak mungkin
situs selesai dalam waktu itu:

- **DNS sendiri.** Router rumah butuh rata-rata 5 detik kalau ditanya ratusan nama sekaligus. Program
  bertanya ke 1.1.1.1, 8.8.8.8, dan 9.9.9.9 lewat satu socket UDP (387 nama selesai dalam 60 ms), dan tiap
  situs langsung jalan begitu namanya terjawab. Nama yang tidak terjawab tetap lewat resolver sistem.
- **Hanya baca yang perlu.** Cek kode status cukup 64 KB awal halaman (16 KB untuk 404 atau 403); cek pesan
  berhenti begitu tulisan "tidak ada" muncul. 500 situs mengunduh sekitar 10 MB, bukan 16 MB.
- **500 situs sekaligus**, urut popularitas. Lebih dari itu malah membuat semua situs lambat di jaringan rumah.
- **Sisanya di latar.** Situs yang belum selesai dalam 2 detik tidak dianggap tidak ada: program menyerahkannya
  ke proses latar (`osint username-rest`, 20 detik), dan jawaban tiap situs disimpan per username
  (`usernames/` di folder data; ditemukan atau tidak ada 1 jam, diblokir 10 menit). Pencarian ulang username
  yang sama keluar seketika dengan hasil lengkap. Ahmia sama: token form disimpan 6 jam, hasil 6 jam, dan kata
  kunci yang lambat diteruskan di latar.

Diukur di laptop ini (Wi-Fi, sekitar 85 Mbit/s), username `torvalds`, 500 situs:

| | Sebelum | Sekarang |
|---|---|---|
| Panggilan pertama | 19,3 detik (48 sekaligus) | 1,89 detik: 87 akun ditemukan, 49 situs diteruskan ke latar |
| Panggilan berikutnya (setelah latar selesai) | 19 detik lagi | 0,09 detik: 102 akun, 238 tidak ada |
| Ahmia, kata kunci yang sama | 2,3 detik | 0,00 detik (dari simpanan) |

Skill `osint` menjelaskan cara memakainya dengan jujur dan aman. Untuk metadata foto dan dokumen ada skill
bawaan `exiftool`.

## Pasang

```bash
python main.py addon install osint     # build program Rust (sekitar 1 menit), lalu nyalakan
python main.py addon history osint     # database situs yang dipakai dan riwayat update-nya
python main.py addon update osint      # cek update database sekarang
python main.py addon approve osint     # pakai update yang menunggu (kalau SKILL_SOURCES_AUTO_APPROVE=0)
```

Butuh Rust (`cargo`, https://rustup.rs). Restart server web supaya tool-nya ikut dimuat.

## Isi

```text
addons/osint/
├── addon.json     tool, perintah, tugas latar, dan cara build (dibaca addons/native.py)
├── rust/          program `osint` (Rust)
│   └── src/
│       ├── main.rs           perintah: tool, command, tick, username, ahmia, update, approve, status
│       ├── tool.rs           jawaban tool untuk model, baris perintah, tugas latar
│       ├── search.rs         satu username di banyak situs dalam batas waktu, simpanan, sisa di latar
│       ├── check.rs          satu situs: permintaan, halaman error, keputusan (checking.py Maigret)
│       ├── sites.rs          database situs: gabung engine, urut peringkat (sites.py Maigret)
│       ├── common_errors.rs  tulisan halaman blokir dan captcha (errors.py Maigret)
│       ├── ahmia.rs          pencarian .onion lewat Ahmia, token dan hasil disimpan
│       ├── update.rs         database ikut upstream: cek, unduh, periksa, pin, riwayat
│       ├── dns.rs            DNS ratusan nama sekaligus
│       └── http.rs           klien HTTP (ureq, rustls) dengan satu batas waktu
├── data/          database situs Maigret (bawaan, cadangan) dan lisensinya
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
cd addons/osint/rust && cargo test --release         # logika Maigret, Ahmia, DNS, update (tanpa internet)
.venv/bin/python -m pytest -q tests/test_osint_addon.py   # program utuh lewat harness dan server HTTP lokal
```
