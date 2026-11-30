# brain/browser/

Asisten digital: mengerjakan tugas sederhana di Chrome sebagai pengguna, dengan akun pengguna sendiri. Contohnya membuka situs, login, mengunggah file, mengisi form, dan mengirim. Kajian dan alasannya ada di [docs/KAJIAN_ASISTEN_DIGITAL.md](../../docs/KAJIAN_ASISTEN_DIGITAL.md).

| File | Isi |
|---|---|
| `profiles.py` | Profil Chrome di komputer ini (nama dan email dari `Local State`), dan folder Chrome milik asisten untuk tiap profil |
| `history.py` | Mencari situs dari history dan bookmark profil, seperti bar alamat (BM25 + seberapa sering dan seberapa baru dikunjungi) |
| `files.py` | Mencari file yang disebut tugas di semua folder pengguna; folder tersembunyi, folder paket, dan folder rahasia dilewati |
| `logins.py` | Email dan password per situs, terenkripsi AES-256-GCM, hanya diketik di situs pemiliknya |
| `cdp.py` | Klien kecil Chrome DevTools Protocol |
| `session.py` | Satu Chrome per chat dan akun: elemen bernomor (juga di dalam iframe), klik, ketik, pilih, unggah, ketik login, screenshot, dan deteksi cek manusia |

## Cara kerjanya

1. Skill `asisten-digital` bangun sendiri saat instruksi berisi kata seperti upload, kirim, atau kumpulkan, ditambah tempatnya (classroom, elearning, situs, form). Tool-nya ada di `tools/toolbox/browser_tools.py`.
2. Chrome 136 ke atas menolak dikendalikan lewat DevTools di folder profil asli. Karena itu setiap profil punya kembaran di `~/.local/share/squidwings/browser/profiles/<profil>`, dan asisten login di sana sekali dengan email dan password dari formulir `/browser/login`. Sesinya tersimpan.
3. Profil asli hanya dibaca untuk nama, email, history, dan bookmark. Kata sandi dan cookie Chrome tidak pernah dibaca.
4. Situs yang disebut pengguna dianggap tepercaya: asisten menekan tombol kirim tanpa bertanya lagi. Mengetik dan mengunggah hanya boleh di situs itu, atau di halaman login akun yang sama (misalnya `accounts.google.com` untuk situs Google).
5. Kalau situs meminta manusia (CAPTCHA, verifikasi perangkat, kode 2 langkah, login ditolak, 403 atau 429), asisten berhenti dan memberi tahu di chat yang sama: halaman mana dan langkah apa. Jendela Chrome tetap terbuka. Setelah pengguna membalas "lanjut", asisten meneruskan dari langkah itu. Asisten tidak mencoba melewati cek seperti itu.

## Keamanan

* Password masuk lewat formulir aplikasi, tidak lewat chat, dan tidak pernah dikembalikan ke model. Entri terikat ke situs dan emailnya (data tambahan AES-GCM), jadi tidak bisa dipindah ke situs lain.
* `browser/` (login dan profil asisten) termasuk `secret_stores()`: perintah yang dijalankan agen tidak boleh membacanya.
* Hasil tool browser menandai chat sebagai berisi konten luar (`brain/security/taint.py`), dan teks halaman diperlakukan sebagai data.
* Formulir login hanya menerima JSON dari halaman aplikasi sendiri. Dari jauh, formulir ini ada di balik PIN akses seperti halaman lain.

## Variabel

| Nama | Untuk |
|---|---|
| `SQ_BROWSER_HEADLESS=1` | Chrome asisten tanpa jendela (server tanpa layar, tes) |
| `SQ_CHROME_USER_DATA` | Folder data Chrome lain (tes) |
| `SQ_FILE_ROOTS` | Folder awal pencarian file, dipisah `:` (tes) |
