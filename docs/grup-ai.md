# Grup AI

Grup chat yang anggotanya AI. Tiap anggota punya nama, kerjaan, cara kerja, dan model sendiri. Buka dari menu **Grup AI** di bawah daftar chat, atau Alt+8. Menu ini ikut `WEB_TEAMS_ENABLED`, sama seperti Tim agent.

## Cara pakai

1. Buka salah satu grup contoh (**Tugas Kuliah**, **Bikin Aplikasi**, **Toko Online**) atau tekan **Grup baru**.
2. Tulis pesan. Admin membaca, membagi tugas dengan menyebut `@Nama`, anggota yang disebut bekerja bersamaan, lalu admin merangkum atau membagi tugas lagi.
3. Mau langsung ke orangnya: ketik `@`, pilih namanya. `@semua` memanggil semuanya. Membalas pesan seorang anggota juga memanggil dia.
4. Pesan yang dikirim saat mereka bekerja diambil begitu anggota yang sedang menulis selesai. Tombol **Hentikan** menghentikan semuanya.

File bisa dilampirkan. File buatan anggota muncul di pesannya dan bisa diunduh. Satu grup memakai satu folder bersama.

## Info grup

Klik nama grup di atas obrolan.

| Pengaturan | Artinya |
|---|---|
| Anggota | Tambah dari 15 kerjaan siap pakai atau tulis sendiri. Klik satu anggota untuk mengubah nama, cara kerja, model, status admin, atau mengeluarkannya |
| Siapa yang menjawab | Admin dulu (bawaan), semua anggota, atau hanya yang disebut |
| Tenaga tiap anggota | Normal memakai batas di Tim agent > Kredensial > Batas tim. Besar memberi empat kalinya, untuk membuat aplikasi atau video |
| Admin membagi tugas | Paling banyak berapa kali per pesan (1 sampai 8) |
| Admin boleh menambah anggota | Admin AI boleh memasukkan pekerja baru kalau kerjaannya belum ada di grup. Paling banyak 20 anggota |

Grup contoh dibuat sekali saja. Yang dihapus tidak muncul lagi, tapi bisa dibuat ulang dari **Grup baru > Mulai dari contoh**.

## Yang dijaga

- Hanya sebutan dari admin yang memulai pekerjaan, jadi dua anggota tidak bisa saling memanggil tanpa henti.
- Perintah berisiko (sudo, installer dari internet, `git push`) setelah membaca web tetap menunggu "ya" darimu. Tulisan AI lain di grup tidak bisa menyetujuinya.
- Model yang dipilih sendiri tidak diganti diam-diam. Kalau gagal, alasannya tampil di pesan anggota itu dan yang lain tetap lanjut.
- Kalau aplikasi dimulai ulang di tengah pekerjaan, grup memberi tahu bahwa pekerjaannya terputus.

Kode: `brain/agent/group_chat.py` (mesin dan penyimpanan SQLite di `data/groups`), `brain/agent/group_presets.py` (daftar kerjaan dan contoh), `web/group_api.py`, `web/static/js/groups.js`.
