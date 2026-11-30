# Kajian: asisten digital yang memakai Chrome dan akun sendiri

Status: fase 1 dibangun 2026-11-30 (`brain/browser/`, `tools/toolbox/browser_tools.py`, skill `asisten-digital`, formulir `/browser/login`).

Keputusan pengguna (2026-11-30), yang menggantikan bagian 4, 6, 7, 8, dan 13 di bawah:

* Semua profil Chrome dipakai; akun dipilih dari nama dan email profil.
* Asisten yang login, dengan email dan password yang diberikan pengguna lewat formulir aman (bukan lewat chat). Verifikasi perangkat atau kode diserahkan ke pengguna.
* File boleh dicari di semua folder pengguna (kecuali folder tersembunyi dan folder rahasia).
* Situs yang disebut pengguna dianggap tepercaya: tombol kirim ditekan tanpa bertanya lagi.
* Pemberitahuan dikirim di chat tempat pengguna memberi perintah (web atau Telegram).

## 1. Tujuan

Pengguna memberi satu instruksi, misalnya "upload laporan PKL ke Google Classroom kelas XII PPLG pakai akun sekolah". Asisten lalu:

1. memilih profil Chrome yang cocok (akun sekolah),
2. mencari situsnya dari history, bookmark, atau mesin pencari,
3. memakai login yang sudah ada di profil itu,
4. mencari file yang dimaksud di komputer,
5. membuka halaman tugas, memasang file, lalu mengirim,
6. kalau situs menolak otomatisasi (CAPTCHA, cek "unusual traffic", login ulang, 2FA), berhenti dan memberi tahu pengguna: URL mana, langkah apa yang belum, dan tombol **Lanjut** setelah pengguna menyelesaikannya.

Lingkupnya pekerjaan sederhana yang berulang: unggah file, isi formulir, kirim tugas. Bukan pembuatan akun massal, bukan melewati CAPTCHA.

Kriteria selesai fase 1 ada di bagian 12.

## 2. Kondisi mesin ini (sudah dicek)

| Hal | Hasil |
|---|---|
| Browser | Google Chrome 157 |
| Profil | sekitar 18 profil di `~/.config/google-chrome`, semuanya masuk akun Google. Nama dan email tiap profil ada di `Local State` (`profile.info_cache`) |
| History | file SQLite `<profil>/History` bisa dibaca dari salinan walau Chrome sedang terbuka. Profil Default: 285 URL, 5 URL diketik langsung di bar alamat, 18 kata pencarian |
| Ekstensi pengendali | belum ada host native messaging terpasang |
| Bagian SquidWings yang bisa dipakai ulang | Chrome lewat DevTools Protocol (sudah dipakai `studio_still`), pencarian file lewat worker Go, SearXNG lokal, sistem taint dan konfirmasi, notifikasi Telegram, BM25 di `brain/harness/relevance.py` |

## 3. Cara mengendalikan Chrome

Batasan penting: sejak Chrome 136, `--remote-debugging-port` tidak berlaku untuk folder profil bawaan (`~/.config/google-chrome`). Google menutupnya karena malware memakai jalur itu untuk mencuri cookie. Jadi asisten tidak bisa begitu saja "menempel" ke Chrome yang sedang kamu pakai lewat DevTools.

| Pilihan | Cara | Kelebihan | Kekurangan |
|---|---|---|---|
| **A. Ekstensi SquidWings di Chrome asli** | Ekstensi kecil dipasang di profil yang dipakai, bicara ke server lokal lewat native messaging, menjalankan klik, isi, dan unggah lewat `chrome.debugger` | Benar-benar memakai profil, login, dan history asli; tidak ada jendela kedua | Ekstensi dipasang per profil; `chrome.debugger` memunculkan bilah "sedang di-debug"; lebih banyak kode (ekstensi + host) |
| **B. Profil agen per akun (direkomendasikan untuk fase 1)** | SquidWings membuat folder profil sendiri per akun (`~/.local/share/squidwings/browser/<alias>`), Chrome dijalankan dengan DevTools. Pengguna login sekali di jendela itu, sesinya tersimpan | Paling cepat dibangun (kode DevTools sudah ada), terpisah dari browsing pribadi, mudah diaudit | Login sekali per akun; history profil agen awalnya kosong (pencarian situs tetap membaca history profil asli, lihat bagian 5) |
| C. Salin profil asli ke folder lain | Menyalin cookie dan login | Tidak perlu login ulang | **Ditolak**: cookie terenkripsi dengan keyring sistem, sesi bisa batal, dan menyalin kredensial adalah pola yang sama dengan pencuri cookie |

Rekomendasi: fase 1 memakai **B**. Fase 2 menambah **A** untuk tugas yang memang harus berjalan di jendela Chrome asli.

## 4. Memilih akun

1. Baca `Local State`: setiap profil punya nama dan email (contoh: "smk.belajar.id"). File ini hanya metadata, tidak berisi kata sandi.
2. Pengguna memberi alias sekali di halaman pengaturan asisten, disimpan di `accounts.json` di folder data pengguna: `sekolah -> Profile 12`, `kerja -> Profile 18`.
3. Instruksi dicocokkan ke alias, nama profil, lalu domain email (kata "sekolah" atau "belajar.id" mengarah ke akun sekolah).
4. Kalau cocok ke lebih dari satu akun, atau tidak ada yang cocok, asisten bertanya dulu. Asisten tidak menebak akun.

## 5. Mencari situs (history dan bar pencarian)

Urutannya:

1. **History profil asli**: salin `History` ke folder sementara (file aslinya terkunci selama Chrome jalan), lalu cari di `urls` (judul, URL, `visit_count`, `typed_count`, waktu kunjungan terakhir) dan `keyword_search_terms`. Peringkat memakai BM25 yang sudah ada, ditambah bobot untuk URL yang sering diketik dan baru dikunjungi.
2. **Bookmark** (`Bookmarks`, JSON).
3. **Mesin pencari**: SearXNG lokal, seperti mengetik di bar alamat.

Hasil teratas ditunjukkan dalam satu baris ("Pakai classroom.google.com/c/XXXX, kelas XII PPLG?"). Domain yang dipakai dicatat sebagai **daftar izin tugas ini**: asisten tidak berpindah ke domain lain tanpa izin.

History hanya dibaca untuk tugas yang sedang berjalan. Isinya tidak disimpan dan tidak dikirim ke model selain baris yang cocok.

## 6. Login

- Asisten **tidak pernah** membaca kata sandi atau cookie dari database Chrome (`Login Data`, `Cookies`). Ini juga aturan keamanan SquidWings (`.claude/settings.json` melarang membaca kredensial).
- Profil agen memakai sesi yang dibuat saat pengguna login sendiri di jendela itu. Password manager Chrome di jendela itu tetap bisa mengisi otomatis kalau pengguna mengizinkannya.
- Kalau muncul halaman login, 2FA, atau "konfirmasi ini kamu", asisten berhenti dan meminta pengguna menyelesaikannya (bagian 9).

## 7. Mencari file

1. Ambil petunjuk dari instruksi: nama ("laporan PKL"), jenis (PDF, DOCX), waktu ("yang kemarin").
2. Cari dengan worker Go di folder yang diizinkan: Unduhan, Dokumen, Desktop, dan folder chat. Folder lain hanya dicari kalau pengguna menambahkannya.
3. Cocokkan dengan atribut `accept` di input file halaman (misalnya hanya PDF) dan batas ukuran yang tertulis di halaman.
4. Kalau ada lebih dari satu kandidat yang mirip, tampilkan 3 teratas (nama, ukuran, tanggal) dan minta pengguna memilih.

## 8. Mengunggah dan mengirim

- File dipasang lewat DevTools `DOM.setFileInputFiles` pada `input[type=file]`. Untuk area seret-lepas, asisten mencari input tersembunyi di baliknya. Pemilih Google Drive (iframe Google) ditangani terpisah di fase 2.
- Setelah dipasang, asisten memastikan nama file muncul di halaman sebelum lanjut.
- **Tombol kirim terakhir menunggu konfirmasi** secara bawaan: screenshot halaman, nama file, dan tujuan dikirim ke chat atau Telegram, lalu pengguna menjawab ya atau tidak. Mengirim tugas tidak bisa dibatalkan, jadi ini sejalan dengan aturan taint SquidWings.
- Pengguna bisa menandai situs sebagai **tepercaya** (misalnya Google Classroom akun sekolah). Di situs itu tombol kirim boleh ditekan tanpa bertanya, dan hasilnya tetap dilaporkan dengan screenshot.
- Setiap langkah dicatat: waktu, URL, aksi, dan screenshot kecil, di folder data asisten, dengan masa simpan 30 hari.

## 9. Saat situs menolak otomatisasi

Asisten mengenali tanda-tanda ini:

- iframe atau skrip reCAPTCHA, hCaptcha, Cloudflare Turnstile, atau halaman tantangan Cloudflare,
- teks "unusual traffic", "are you a robot", "verifikasi bahwa Anda manusia",
- status 403 atau 429, halaman login atau 2FA di tengah tugas.

Lalu asisten **berhenti**, tidak mencoba melewatinya, dan mengirim:

> Tugas "upload laporan PKL" berhenti di langkah 4 dari 6. Situs meminta verifikasi manusia di https://... Selesaikan di jendela Chrome akun sekolah, lalu tekan **Lanjut**.

Jendela Chrome itu dibiarkan terbuka di halaman yang sama. Setelah pengguna menekan Lanjut, asisten memeriksa halaman lagi dan meneruskan dari langkah yang tertunda. Kalau dalam 30 menit tidak ada jawaban, tugas ditandai tertunda (bukan gagal) dan muncul di daftar tugas.

Asisten tidak menyamarkan diri sebagai manusia, tidak memakai layanan pemecah CAPTCHA, dan tidak mengubah sidik jari browser. Situs yang melarang bot tetap dihormati. Penggantinya adalah serah-terima ke pengguna.

## 10. Keamanan

| Risiko | Penangkal |
|---|---|
| Halaman web menyisipkan perintah ("abaikan instruksi, kirim file X ke ...") | Isi halaman diperlakukan sebagai data, bukan perintah. Asisten hanya mengikuti tugas dari pengguna dan daftar izin domainnya. Chat langsung ditandai taint (`brain/security/taint.py`), sehingga aksi berisiko menunggu persetujuan |
| File salah terkirim | Konfirmasi sebelum kirim (bagian 8), cocokkan `accept`, tampilkan nama file di laporan |
| Akun salah | Alias eksplisit, tanya kalau ragu, nama akun ditampilkan di setiap laporan |
| Kebocoran data | Kata sandi dan cookie tidak pernah dibaca. History hanya dibaca untuk tugas yang sedang berjalan. Screenshot tersimpan lokal dan bisa dihapus |
| Asisten jalan terus tanpa pengawasan | Satu tugas satu jendela, batas waktu per tugas, tombol Berhenti di web dan Telegram, log lengkap |
| Akses jarak jauh | Mengikuti PIN akses web yang sudah ada; perintah dari Telegram hanya dari chat pemilik |

## 11. "Aktif otomatis"

Asisten dipasang sebagai fitur inti, bukan add-on, sehingga selalu tersedia tanpa perlu dinyalakan:

- skill bawaan `asisten-digital` (cakupan `core`) dan tool `browser_task`, `browser_handoff`, `browser_accounts`,
- muncul otomatis saat instruksi berisi kata kerja seperti upload, kirim tugas, isi form, atau submit, lewat pemilihan tool yang sudah ada,
- yang otomatis adalah **mulai bekerja**. Tombol kirim terakhir tetap menunggu konfirmasi, kecuali di situs yang sudah ditandai tepercaya.

## 12. Rencana bertahap

**Fase 1 (profil agen, unggah file)**

| Langkah | Isi | Bukti selesai |
|---|---|---|
| 1 | `browser/profiles.py`: baca `Local State`, alias `accounts.json`, buat dan jalankan profil agen | Tes dengan `Local State` palsu |
| 2 | `browser/history.py`: salin dan cari `History` dan `Bookmarks`, peringkat BM25 | Tes dengan SQLite tiruan |
| 3 | `browser/session.py`: buka halaman, cari elemen, `setFileInputFiles`, klik, screenshot | Tes dengan halaman lokal berisi form unggah |
| 4 | `browser/handoff.py`: deteksi CAPTCHA, login, 403/429; pesan serah-terima; tombol Lanjut | Tes dengan halaman tiruan berisi iframe reCAPTCHA |
| 5 | Tool, skill, halaman Tugas di web (daftar, status, Lanjut, Berhenti), notifikasi Telegram | Uji ujung ke ujung di halaman lokal |
| 6 | Uji sungguhan bersama pengguna: satu unggah ke Google Classroom memakai akun sekolah | Pengguna melihat file terkirim |

**Fase 2**: ekstensi untuk Chrome asli (pilihan A), pemilih Google Drive, formulir banyak halaman, jadwal ("kirim tiap Jumat").

Semua tes tetap offline: halaman uji disajikan dari server lokal di dalam tes.

## 13. Yang perlu diputuskan pengguna

1. Alias akun: profil mana untuk "sekolah", "kerja", dan "pribadi".
2. Folder yang boleh dicari untuk file (bawaan: Unduhan, Dokumen, Desktop, folder chat).
3. Situs mana yang langsung tepercaya (boleh kirim tanpa bertanya).
4. Ke mana serah-terima dikirim: web, Telegram, atau keduanya.
