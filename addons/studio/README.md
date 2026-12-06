# Add-on Studio video

Editor video motion di web (klip, keyframe ala After Effects dengan editor kurva, transisi, koreksi warna, chroma key, LUT, mask, track, potong di playhead, catatan di frame, chat revisi) dengan **render engine di server** (Rust, dengan mesin C sebagai cadangan). Mati bawaan.

## Pasang

```bash
python main.py addon install studio
```

Perintah ini memasang `ziglang` (compiler C dari pip, juga untuk Windows tanpa Visual Studio), mengompilasi engine `engine/sqengine.c`, mengecek ffmpeg, lalu menyalakan add-on. Restart `python main.py web` sesudahnya.

## Engine render (Rust, C sebagai cadangan)

Ekspor, still, mix audio, dan blok video kode dikerjakan `squidwings studio ...` (`rust/src/studio/`), port dari `engine/sqengine.c` dengan file adegan, opsi, dan piksel yang sama (`tests/test_studio_rust_engine.py` membandingkan keduanya). Bedanya, mesin Rust lebih ringan: kerja per lapisan (blur, bayangan, motion blur, 3D, menimpa ke frame) hanya di kotak yang dijangkau lapisan itu, frame yang sama persis dengan sebelumnya tidak digambar ulang, klip video di-decode lebih dulu di thread sendiri dan ditutup begitu lapisannya selesai, dan frame dikirim ke ffmpeg sambil frame berikutnya digambar. Mesin C dipakai kalau binary Rust belum ada atau belum dibangun ulang dari sumber terbaru, atau kalau `STUDIO_ENGINE=c`.

| Bagian | Isi |
|---|---|
| `rust/src/studio/` | Mesin utama (lihat `rust/README.md`) |
| `engine/sqengine.c` | Rasterizer anti-alias sendiri, teks (stb_truetype), path SVG, stroke, blur, gambar, klip video, transisi, warna, chroma key, LUT .cube, mask, easing cubic-bezier, mixer audio, pool thread lintas OS |
| `engine/vendor/` | stb_truetype, stb_image, stb_image_write (public domain / MIT) |
| `renderer.py` | Pilih mesin (`engine()`), kompilasi mesin C, motion.json ke scene, pilih encoder GPU, ekspor dan still |
| `fonts.py` | TTF Google Fonts yang sama dengan editor (cache bersama), font sistem kalau offline |
| `captions.py` | Caption dari suara (Whisper, waktu per kata) |

Ekspor jalan di mesin server, bukan di browser: HP boleh tidur, render tetap jalan, dan editor yang dibuka lagi langsung menampilkan progresnya. Hasil ekspor sama persis dengan pratinjau karena aturannya mengikuti `web/static/render.js`.

| Pengaturan `.env` | Arti |
|---|---|
| `STUDIO_GPU` | `auto` (bawaan: NVENC, Quick Sync, VAAPI, VideoToolbox, atau AMF yang lolos tes encode), `off` (CPU/libx264), atau nama encoder |
| `STUDIO_THREADS` | Thread render (bawaan: semua core kecuali satu) |
| `STUDIO_MEM_MB` | Batas memori engine (bawaan 2048); thread dikurangi supaya muat |
| `STUDIO_NICE` | `1` (bawaan): render berprioritas rendah supaya mesin tetap lancar |
| `STUDIO_ENGINE` | `auto` (bawaan: Rust bila siap, selain itu C) atau `c` |

Status: `GET /api/studio/engine` (engine siap, GPU yang terdeteksi, thread, batas memori).

## Keyframe dan efek gerak

Cara kerja keyframe mengikuti After Effects dan Premiere Pro:

| Aksi | Cara |
|---|---|
| Tambah keyframe | ◇ di Properti, ◇ di baris properti timeline (X, Y, Skala, Rotasi, Opasitas selalu tampil), atau `P` untuk posisi |
| Pilih banyak | `Shift`/`Ctrl` + klik, seret kotak di baris keyframe, `Ctrl+A` |
| Geser | seret salah satu (yang lain ikut, menempel ke playhead dan keyframe lain; `Alt` lepas), `Alt+←/→` per frame |
| Easing | `F9` Easy Ease, `Shift+F9` pelan di awal, `Ctrl+Shift+F9` pelan di akhir, `Ctrl+Alt+H` tahan; atau klik kanan diamond |
| Salin | `Ctrl+C`, lalu `Ctrl+V` menempel di playhead pada lapisan terpilih |
| Lompat | `J` / `K` ke keyframe sebelumnya / berikutnya |
| Lapisan | `[` `]` pindah agar mulai/selesai di playhead, `Alt+[` `Alt+]` potong |
| Nilai | seret label angka di Properti (`Shift` 10x, `Alt` halus), satu kali urungkan |

Bentuk diamond menunjukkan gerak ke keyframe berikutnya: belah ketupat = linear, sudut membulat = ada easing, kotak = tahan.

**3D** seperti layer 3D After Effects: Rotasi X, Rotasi Y, dan Z (kedalaman) di Properti, semua bisa di-keyframe, dilihat lewat kamera dengan jarak **Kamera 3D** di pengaturan video (bawaan 2000 px). Lapisan digambar datar, lalu diproyeksikan per piksel (homografi) dengan rumus yang sama di `render.js` dan `sqengine.c`. Preset gerak: Balik 3D, Kartu miring 3D, Putar 3D.

Efek gerak per lapisan (panel **Efek gerak**): **goyang** (wiggle posisi, rotasi, skala, berulang sama setiap render), **bayangan** (warna, jarak, arah, lembut), dan **motion blur** (sampel dan shutter seperti kamera; bukan untuk klip video). Ketiganya dihitung di `render.js` dan `sqengine.c` dengan rumus yang sama; selisih pratinjau dan ekspor di bawah 0,2/255 rata-rata.

## Efek dan sinkron

* Efek (transisi, warna, chroma key, LUT, mask) dihitung dengan rumus yang sama di `render.js` (pratinjau) dan `sqengine.c` (ekspor). Kalau satu diubah, ubah yang lain juga; `tests/test_studio_engine.py` membandingkan keduanya lewat node.
* Klip video besar (lebih dari 960 px atau 40 MB) dibuatkan **proxy** di `proxies/` saat diunggah: 960 px, keyframe tiap setengah detik, supaya editor lancar di HP. Tombol Proxy di bawah pratinjau mematikannya. Ekspor dan still selalu memakai file asli.
* Editor tidak polling: `GET /api/studio/{sesi}/events?project=` adalah satu aliran Server-Sent Events yang mengirim stamp proyek (simpanan AI atau tab lain), progres render, dan progres proxy. HP yang tidur memutus aliran; browser menyambung lagi sendiri.

## Video Editor untuk proyek kode (HyperFrames, React, HTML)

Halaman `/studio/code` (tombol **Video kode** di Studio, atau tombol **Edit di Video Editor** di hasil tim) mengubah video yang dibuat sebagai kode tanpa menyentuh kodenya. Ia mencari folder di chat yang berisi proyek HyperFrames (`hyperframes.json`, atau `index.html` dengan `data-composition-id`), Remotion (`remotion` di `package.json`), atau halaman HTML biasa. Proyek Studio (`motion.json`) tetap diedit di Studio.

| Bagian | Yang bisa diubah |
|---|---|
| HTML | teks elemen ber-`id` (tanpa tag lain di dalamnya), `data-start` dan `data-duration` (detik), `src` media |
| CSS (di `<style>` atau `.css`) | variabel `--nama`: warna hex jadi pemilih warna, nilai lain (font, ukuran) jadi isian |
| JSON | setiap teks dan angka, dengan jalur kuncinya (`adegan[0].judul`) |
| React (`.tsx`, `.jsx`) | teks JSX, prop teks (`title`, `subtitle`, `caption`, `text`, ...) termasuk `defaultProps`, warna `"#hex"`, frame (`from`, `durationInFrames`, `fps`), media (`src`, `staticFile()`) |

Struktur, animasi, dan logika diubah di IDE (tombol **Buka di IDE**) atau lewat AI. Pratinjau HTML memakai salinan ber-sandbox (`/a/`), proyek React dilihat dari hasil render. **Render** memakai `video_render` lewat render hub (satu render sekaligus, prioritas rendah, GPU kalau lolos uji).

**Sinkron otomatis** (bisa dimatikan di bawah pratinjau) bekerja dalam tiga lapis, dan file proyek baru berubah saat **Simpan**:

1. Instan: teks yang punya `id` dan warna di variabel CSS (`--nama`) langsung berubah di halaman pratinjau lewat `live-patch.js`, sebelum apa pun dibangun ulang. Warna yang belum valid tidak dikirim. Halaman yang membangun gambarnya dari DOM sekali saja (judul WebGL) bisa mendengarkan event `sq-live`.
2. Tanpa kedip: sesaat setelah berhenti mengetik (450 ms), salinan pratinjau ditulis ulang dari file tersimpan ditambah isian yang belum disimpan (`code_projects.preview_copy`, salinan yang sama dipakai ulang, tidak menumpuk). Salinan baru dimuat di bingkai tersembunyi, dibawa ke detik yang sama, lalu menggantikan yang lama. Isian yang belum valid diberi tanda beserta cara memperbaikinya, dan sisanya tetap tampil.
3. Dua arah: editor memeriksa `GET .../code/stamp` setiap 2,5 detik. Kalau AI atau IDE mengubah file yang terbuka, isian dimuat ulang (isian yang belum disimpan tetap ada), dan kalau file lain di proyek berubah, pratinjau dibangun ulang. Isian yang sedang diketik tidak ditarik; pembaruan menunggu sampai fokus pindah.

Pratinjau proyek HyperFrames punya pemutar (Putar/Jeda dan penggeser waktu). Salinan pratinjaunya diberi `hf-player.js`, yang memutar timeline halaman, menampilkan klip hanya di waktunya, mengirim event `hf-seek` ke adegan canvas dan WebGL (Three.js), dan menyelaraskan audio dan video. File proyek tidak diubah.

Proyek yang teksnya berasal dari naskah atau perlu disiapkan dulu boleh menulis `scripts.prerender` di `package.json`. Render menjalankan `npm run prerender` lebih dulu (dengan `SQ_PYTHON` menunjuk Python aplikasi ini), lalu berhenti dengan log-nya kalau gagal. Contohnya video tipografi 3D yang menyalin editan halaman ke `naskah.md` dan membuat ulang suaranya. Langkah ini menjalankan kode proyek, sama seperti render Remotion.

Pembacaan dan penulisan file dikerjakan engine (Rust `squidwings studio blocks|patch`, atau `sqengine` C), bukan backend Python:

```bash
sqengine blocks FILE        # satu objek JSON per baris: kind, key, value, start, len (quote untuk string JS)
sqengine patch FILE EDITS   # baris "start<TAB>len<TAB>lama<TAB>baru" (%XX), ditulis lewat satu rename
```

`patch` menolak span yang isinya sudah berubah (kode 4), yang tumpang tindih, atau yang keluar dari file, sehingga perubahan AI di tengah jalan tidak tertimpa. Server tidak memercayai offset dari halaman: setiap simpan memindai ulang file, memeriksa stamp, dan hanya menambal span yang memang blok saat itu (`code_projects.py`). API: `GET /api/studio/{sesi}/code/projects`, `.../code/files`, `GET` dan `PUT .../code/blocks`, `POST .../code/preview`, `POST .../code/render`.

Tim agent **Video lengkap: rencana, video, editor** (mode `codevideo`) memakai alur ini: perencana menulis `naskah.md` final lebih dulu, pembuat video membangun proyek dengan teks ber-`id` dan warna di variabel CSS supaya bisa diedit tanpa koding, lalu pemeriksa mencocokkan video dengan naskah. Hasil run memberi tombol Video Editor dan IDE untuk setiap proyek yang diubahnya.

## Video baru: HyperFrames yang bisa diedit seperti Toba

Sejak proyek Toba, video baru dibuat sebagai proyek HyperFrames yang diedit di **Video kode**, bukan kanvas motion.json.
Tombol **Baru** (dan kartu **Buat video baru** di Riwayat) memilih **Video kode (HyperFrames)** sebagai bawaan; **Kanvas
Studio** tetap ada untuk keyframe bebas. AI memakai tool `studio_video_new` dengan aturan yang sama.

Template `templates/hyperframes-dasar` (dibuat oleh `video_templates.create`) mengikuti pola Toba:

* setiap teks punya `id` (`label-N`, `judul-N`, `keterangan-N`), setiap warna adalah variabel `:root`, setiap adegan
  adalah `adegan-N` dengan `data-duration`; adegan berikutnya bergeser saat satu adegan dipanjangkan;
* gerak dibangun dari halaman (`assets/js/adegan.js`, GSAP lokal), jadi isian yang diedit langsung terpakai di pratinjau;
* `alat/waktu.mjs` (prerender) menulis waktu mulai dan panjang video ke `index.html` sebelum render;
* font (Plus Jakarta Sans, OFL) dan GSAP ikut di proyek: diputar dan dirender tanpa internet;
* bentuk 9:16, 16:9, 1:1, dan 4:5; ukuran teks mengikuti `--u` (1% dari sisi terpendek).

## Duplikat

**Duplikat** (di kartu Riwayat dan di bilah atas Video kode, tool AI `studio_duplicate`) menyalin video dengan nama baru di
chat yang sama, supaya isinya bisa diubah sementara aslinya tetap. Cocok untuk "buat seperti Toba tapi tentang X".

* Video kode: seluruh folder disalin (`node_modules` ikut, supaya build salinan tetap jalan), tanpa cache dan render
  (`renders/`, `.layers/`, `.hyperframes/`, dan sejenisnya). `package.json` dan `meta.json` memakai nama baru.
* Proyek Studio: folder `studio/<nama>` tanpa hasil ekspor (`out/`).
* Salinan selalu file baru, bukan hard link: build sebuah proyek bisa menulis ulang file di tempat (Toba membuat ulang
  suaranya), dan lewat link itu akan mengubah aslinya.
* API: `POST /api/studio/{sesi}/code/new`, `POST .../code/duplicate`, `POST .../project/{nama}/duplicate`.

## Riwayat proyek

Membuka tab Studio video tanpa memilih proyek menampilkan **Riwayat proyek**: semua video dari semua chat, yang terakhir diubah paling atas, dikelompokkan per tanggal (Hari ini, Kemarin, 7 hari terakhir, lalu per bulan). Tombol **Riwayat** di bilah atas membukanya kapan saja, dan Esc kembali ke proyek yang sedang terbuka.

* Isinya proyek Studio (`motion.json`) dan video kode (HyperFrames, Remotion). Halaman HTML biasa tidak dimasukkan karena bukan video.
* Gambar kartu: proyek Studio memakai satu frame dari engine (`/still`, dimuat saat kartu terlihat). Video kode memakai render terakhir yang sudah dibagikan, dan diputar tanpa suara saat kursor di atasnya. Proyek tanpa keduanya diberi label "Belum dirender".
* Ada pencarian (nama video atau chat) dan saringan: Semua, Chat ini, Studio, Video kode.
* Kartu dibuka di sesi chat asalnya, jadi editor, tab Chat AI, dan simpanannya tetap di chat itu. Video kode dibuka di **Video kode**.
* Ini satu-satunya tempat yang melihat lintas chat, dan memang disengaja, supaya video lama bisa dicari tanpa ingat chat mana. Halaman ini hanya membaca. Folder chat yang sudah dihapus (id-nya tidak lagi mengarah ke folder itu) tidak ditampilkan.
* API: `GET /api/studio-library` (`library.py`).

## Langkah manual

| OS | Yang perlu dilakukan sendiri |
|---|---|
| Windows | Tidak ada yang wajib. ffmpeg bawaan imageio-ffmpeg dipakai kalau belum ada `winget install Gyan.FFmpeg`. GPU NVIDIA/Intel/AMD otomatis kalau driver terpasang |
| Linux | `sudo apt install ffmpeg`; GPU Intel/AMD: `intel-media-va-driver` atau `mesa-va-drivers` |
| macOS | `brew install ffmpeg`; VideoToolbox otomatis |

## Isi folder

| Folder | Isi |
|---|---|
| `studio_doc.py`, `studio_context.py` | Dokumen motion.json dan konteks untuk agent |
| `harness_studio.txt` | Protokol chat revisi di dalam editor |
| `web/` | API Studio (proyek, aset, render server, still, proxy, aliran events) dan halaman editor (`web/static/`) |
| `library.py` | Riwayat proyek: video dari semua chat, terbaru di atas |
| `video_templates.py`, `templates/` | Video baru dari template HyperFrames yang bisa diedit, dan duplikat video |
| `code_projects.py` | Proyek video kode: cari proyek, blok lewat `sqengine blocks`, simpan lewat `sqengine patch` dengan validasi tiap nilai |
| `tools/` | Tool agent `studio_*`, termasuk `studio_still` (engine), `studio_captions`, dan `studio_render` (ekspor MP4 dari chat lewat job yang sama dengan tombol Render di editor) |
| `skills/` | Skill `studio` |

Matikan lagi dengan `python main.py addon remove studio`.
