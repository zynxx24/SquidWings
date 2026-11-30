# {{JUDUL}}

Video HyperFrames dari template **Video dasar** SquidWings. Semua yang biasa diubah bisa diedit tanpa koding di
**Studio > Video kode**, dengan pratinjau yang langsung ikut berubah.

| Yang diubah | Di mana |
|---|---|
| Teks | `label-N`, `judul-N`, `keterangan-N` (kosongkan teks untuk menyembunyikannya) |
| Warna | `--latar`, `--latar-2`, `--aksen`, `--teks`, `--panel`, `--label-teks` |
| Lama adegan | `adegan-N.data-duration` (detik). Adegan berikutnya ikut bergeser |

Gerakannya ada di `assets/js/adegan.js` dan dibangun dari halaman, jadi perubahan di atas langsung terpakai. Saat
**Render**, `alat/waktu.mjs` menulis ulang waktu mulai tiap adegan dan panjang video ke `index.html`.

Menambah adegan: salin satu blok `adegan-N` di `index.html`, ganti nomornya, lalu atur durasinya. Atau minta AI di
chat. Untuk membuat versi lain dari video ini, pakai **Duplikat** di Riwayat proyek atau di Video kode.

Font Plus Jakarta Sans (SIL Open Font License 1.1) dan GSAP ikut di `assets/`, jadi video ini tidak butuh internet
untuk diputar dan dirender.
