# addons/wifi: Wi-Fi rumah

Pantau dan atur router rumah dari SquidWings, termasuk dari luar rumah lewat tunnel (`./linux.sh --tunnel`). Halamannya muncul di menu kiri sebagai **Wi-Fi rumah** (`/wifi`) setelah add-on dinyalakan.

> [!IMPORTANT]
> **Router yang didukung baru satu jenis: ONT Huawei dengan halaman web `.asp`.** Diuji di **Huawei EG8145V5** (firmware V5R020C10S212, dipakai beberapa ISP fiber di Indonesia). ONT Huawei lain dengan halaman yang mirip (HG8145V5, HG8245H5, EG8141A5, dan sejenisnya) kemungkinan jalan, tapi **belum diuji**. Router merek lain (ZTE, TP-Link, Fiberhome, Tenda, MikroTik, dan seterusnya) **belum didukung**: wifid menolak jalan dan menyebut tipe yang didukung.
>
> Cara mengecek: buka halaman router di browser. Kalau alamat halamannya berakhiran `.asp` dan logonya Huawei, kemungkinan besar cocok. Jalankan `addons/wifi/bin/wifid once` (lihat di bawah) sebelum memakainya.

## Fitur

| Tab | Isi |
|---|---|
| Ringkasan | Jalur internet sampai perangkat (internet, sinyal fiber, router, Wi-Fi, LAN), kecepatan unduh dan unggah langsung dengan grafik 10 menit, 1 jam, dan 24 jam, pemakaian hari ini, catatan hal yang perlu dilihat, aktivitas terakhir |
| Perangkat | Semua perangkat (Wi-Fi dan kabel), status **sedang dipakai / tidur / tidak tersambung** per perangkat, garis waktu pemakaian 24 jam, sinyal, kecepatan link, lama tersambung. Cari dan saring. Aksi: ganti nama, blokir 1 menit, 1 jam, sampai besok pagi, atau sampai diizinkan |
| Wi-Fi | Per band: nama dan password (dengan pembuat password dan pengukur kekuatan), keamanan, channel, lebar kanal, daya pancar, standar, nyala/mati, sembunyikan nama, isolasi antarperangkat, batas perangkat. Panel saran kecepatan dengan tombol **Terapkan semua** |
| Diblokir | Daftar blokir dengan sisa waktu, blokir lewat alamat MAC |
| Aktivitas | Perangkat datang dan pergi, perangkat baru, internet putus dan tersambung, setiap perubahan, dikelompokkan per hari |
| Alat | Pindai Wi-Fi tetangga (channel, sinyal, keamanan, standar, kecepatan maksimal, BSSID) dengan saran channel paling sepi dan tombol pindah channel, pemakaian 30 hari, kesehatan pemantau, restart router |

Kabar penting dikirim ke Telegram (kalau Telegram sudah diatur di Tim agent > Kredensial): perangkat baru, internet putus atau tersambung lagi, sinyal fiber lemah. `WIFI_TELEGRAM=off` mematikannya.

### Dari chat

Minta saja di chat (web, terminal, atau Telegram), misalnya "siapa yang lagi pakai wifi", "blokir HP adik sejam",
"ganti password wifi 5G", atau "restart router". Empat tool di program `wifid` yang sama (`wifid tool <nama>`) bertanya
ke wifid yang sedang jalan lewat API yang sama dengan halaman, jadi pemeriksaan dan pembacaan ulang dari router tetap
berlaku:

| Tool | Isi |
|---|---|
| `wifi_status` | Internet, kecepatan, sinyal fiber, tiap Wi-Fi, perangkat yang online (`devices="semua"` untuk semuanya) |
| `wifi_history` | Pemakaian per hari dan 20 kejadian terakhir |
| `wifi_scan` | Wi-Fi tetangga dan channel paling sepi |
| `wifi_action` | Blokir, buka blokir, ganti nama perangkat, ubah Wi-Fi, radio, setelan lanjut, optimasi, restart, login ulang, baca ulang |

Blokir, ubah Wi-Fi, radio, setelan lanjut, optimasi channel, dan restart router menunggu "ya" di pesanmu berikutnya.
Password Wi-Fi baru tidak pernah ditulis di pertanyaan maupun di catatan persetujuan. Komputer server tidak bisa
diblokir dari chat, sama seperti dari halaman.

"Sedang dipakai" dibaca dari mode hemat daya yang dilaporkan router per perangkat Wi-Fi: HP yang layarnya mati menaruh Wi-Fi-nya di mode hemat daya. Ini perkiraan, bukan hitungan data per perangkat (router ini tidak menghitung data per perangkat).

## Pasang

1. Pasang Rust (`cargo`) dari https://rustup.rs.
2. Salin isi [env.example](env.example) ke `.env` SquidWings, lalu isi:

   ```dotenv
   WIFI_ROUTER_TYPE=huawei-ont
   WIFI_ROUTER_HOST=192.168.1.1
   WIFI_ROUTER_USER=isi-username-admin-router
   WIFI_ROUTER_PASSWORD=isi-password-admin-router
   ```

   Username dan password di sini adalah **login halaman admin router**, bukan password Wi-Fi. Biasanya tertulis di stiker bawah router atau diberikan ISP.
3. Nyalakan:

   ```bash
   python main.py addon install wifi    # build wifid, pasang layanan, nyalakan halaman
   addons/wifi/bin/wifid once           # opsional: cek sekali, cetak ringkasan tanpa rahasia
   ```

4. Restart web (`./linux.sh` atau `windows.bat`), lalu buka menu **Wi-Fi rumah**.

Setelah `.env` diubah: `systemctl --user restart squidwings-wifi` (Linux), atau restart web di OS lain.

| Variabel | Bawaan | Isi |
|---|---|---|
| `WIFI_ROUTER_TYPE` | `huawei-ont` | Jenis router. Saat ini hanya `huawei-ont` |
| `WIFI_ROUTER_HOST` | (wajib) | Alamat router, misalnya `192.168.1.1` atau `192.168.100.1` |
| `WIFI_ROUTER_USER`, `WIFI_ROUTER_PASSWORD` | (wajib) | Login admin router |
| `WIFI_LISTEN` | `127.0.0.1:8766` | Port API wifid, hanya loopback |
| `WIFI_UTC_OFFSET_MINUTES` | jam sistem | Zona waktu untuk pemakaian harian, misalnya `480` untuk WITA |
| `WIFI_TELEGRAM` | `on` | `off` mematikan kabar ke Telegram |

## Cara kerjanya

- **wifid** (Rust, `rust/`) login ke router dan membaca halamannya terus-menerus: WAN 3 detik, perangkat Wi-Fi 5 detik, perangkat LAN 10 detik, sinyal fiber 15 detik, info router 30 detik, pengaturan Wi-Fi 60 detik. Hasilnya, riwayat, dan blokir berwaktu disimpan di folder data SquidWings (`addons/wifi/state.json`, hanya bisa dibaca pemiliknya).
- Server SquidWings meneruskan halaman `/api/wifi/*` ke wifid di loopback dengan kunci (file `key` di folder data). Input diperiksa dua kali, di Python dan di wifid.
- **Setiap perubahan dibaca ulang dari router.** Halaman baru bilang berhasil kalau router benar-benar sudah menerapkannya.
- Di Linux, wifid jalan sebagai layanan `squidwings-wifi.service` dan menyala sendiri saat komputer menyala. Di OS lain, server web yang menyalakannya.

## Supaya aman

- **Router mengunci akun setelah 3 kali login gagal.** Kalau login ditolak, wifid berhenti mencoba dan menunggu kamu memperbaiki `.env`, lalu menekan **Coba login lagi** di tab Alat.
- **Router hanya mengizinkan satu sesi admin.** Selama wifid jalan, login ke halaman router dari browser akan membuat salah satunya keluar. Hentikan wifid dulu kalau mau membuka halaman router langsung.
- **Wi-Fi tetap jalan walau SquidWings mati**, karena semua pengaturan tersimpan di router. Hanya pemantauan, notifikasi, dan berakhirnya blokir berwaktu yang menunggu SquidWings nyala lagi.
- **Kalau mengatur dari jauh, sambungkan komputer SquidWings ke router pakai kabel LAN.** Kalau tersambung lewat Wi-Fi, mematikan band itu atau mengganti password-nya akan memutus akses jarak jauhmu sendiri. Halaman ini memberi peringatan sebelum perubahan seperti itu, dan komputer server tidak bisa diblokir dari halaman ini (Linux).
- Halaman ini bisa mengubah router. Siapa pun yang memegang link tunnel bisa membukanya, kecuali akses jarak jauh dilindungi PIN (`REMOTE_PIN`).

## Diuji

- Linux (Ubuntu) dengan Huawei EG8145V5: semua bacaan, ganti keamanan ke WPA2 (AES), pindai, dan halaman web di HP (360 px) maupun desktop.
- Windows dan macOS: kode dibuat lintas OS (kunci dibuat Python, zona waktu dikirim server), tapi **belum diuji**. Perlindungan "tidak bisa memblokir komputer server" hanya di Linux.
- Belum diuji langsung di router: blokir, ganti nama perangkat, ganti channel atau lebar kanal, mematikan radio, restart. Susunan form-nya disalin dari halaman router dan diuji di tes (`cargo test` di `rust/`).

## Menambah merek router lain

Yang bergantung pada merek router ada di `rust/src/router.rs` (login dan form), `rust/src/parse.rs` (membaca halaman), dan alamat halaman di `rust/src/daemon.rs`. Jenis baru didaftarkan di `SUPPORTED` di `rust/src/settings.rs`. Petakan halaman routernya dulu dari JavaScript halaman itu sendiri, jangan menebak, dan tulis tes dengan contoh halaman yang data pribadinya sudah diganti.
