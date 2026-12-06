# Pembagian bahasa: Rust, Python, Go

Keputusan pemilik (2026-12-01, bentuk akhir): **semua kerja berat di Rust**, termasuk inferensi model (OCR), bagian berat add-on, dan bagian berat harness, berapa pun lamanya.

Keputusan pemilik (2026-12-03): **semuanya jadi Rust**, dengan syarat checkout tidak sampai memakan 15 GB. Kode `brain/` dipindah satu modul demi satu modul (fase 11), file Python-nya dihapus setelah pindah, dan file yang sudah tidak dipakai dihapus. Rust jadi wajib.

| Bahasa | Mengerjakan |
|---|---|
| **Rust** | semua kerja berat: dokumen, PDF, pencarian, halaman web, OCR (CPU, Intel lewat OpenVINO, NVIDIA lewat CUDA), suara ke teks, hitungan trading, peringkat dan pemadatan teks di harness |
| **Python** | perekat: agent loop, orkestrasi, panggilan API model, dan cadangan saat Rust belum ada |
| **Go** | web: gateway, rute, WebSocket, tunnel (`docs/GO_MIGRATION.md`) |

Python menyalakan worker Rust sebagai proses anak (stdin/stdout, tanpa port), jadi aplikasi tetap satu kali jalan. Setiap bagian yang pindah punya tes yang membandingkan hasilnya dengan Python, dan jalur Python tetap jadi cadangan.

## Yang diukur dulu, supaya tenaga dipakai di tempat yang benar

Diukur 2026-12-01 di laptop ini (Intel Core 5 120U: 2 P-core + 8 E-core, 12 thread, 13 GB RAM).

| Pekerjaan | Python | Ke mana waktunya |
|---|---|---|
| Workbook 3 sheet, 60.000 baris (4 MB) | 34,7 s | MarkItDown: pandas, lalu HTML, lalu markdownify. Python murni |
| Presentasi 80 slide, 20 gambar | 0,4 s baca, 31,6 s OCR | OCR: 97% di dalam ONNX Runtime (C++), 2% kode Python |
| Dokumen Word 400 bab + tabel 200 baris | 1,1 s | mammoth, lalu markdownify |

Yang dipelajari dari pengukuran ini:

- **Pembaca dokumen** menang besar di Rust, karena waktunya habis di kode Python.
- **OCR**: menulis ulang kode di sekitar model hanya menghemat sekitar 2%, karena modelnya sudah jalan di C++. Yang membuatnya cepat adalah mesin inferensi yang cocok dengan perangkatnya (OpenVINO di Intel, CUDA di NVIDIA). OCR tetap pindah ke Rust (fase 4) karena keputusan pemilik dan karena worker Rust bisa memuat mesin GPU sendiri, tanpa bentrok paket Python.
- **Program luar** (`ffmpeg`, `yt-dlp`, Node untuk HyperFrames dan Remotion) tetap dipanggil apa adanya. Mesin C Studio sudah di-port (fase 10).

## Fase 1: dokumen dan OCR (selesai 2026-12-01)

| Pekerjaan | Sebelum | Sesudah | Kesamaan hasil |
|---|---|---|---|
| Workbook 60.000 baris | 34.742 ms | 547 ms (Rust) | sel sama; angka kini 15 digit seperti Excel (pandas memotong ke 6), sel kosong tetap kosong (bukan `NaN`), `\|` di dalam sel tidak merusak tabel |
| Dokumen Word besar | 1.062 ms | 6 ms (Rust) | teks sama; baris pertama tabel jadi header (MarkItDown menambah header kosong) |
| Presentasi 80 slide, teks | 386 ms | 130 ms (Rust 30 ms, sisanya mengambil gambar) | teks sama baris demi baris |
| OCR 20 gambar slide | 31.592 ms | 6.316 ms (OpenVINO) | teks dan skor keyakinan sama persis |
| Presentasi asli (TT Beach Club, 21 gambar: 17 ikon, 3 foto, 1 gambar berteks), baca + OCR | 85,0 s | 13,7 s (Rust + OpenVINO + ikon dibaca sekali) | isi sama; hilang hanya 3 huruf sampah dari ikon (`W`, `J`, `4`) |

Cara kerjanya:

- `rust/` berisi crate `squidwings`. `squidwings worker` membaca satu permintaan JSON per baris lewat stdin dan menjawab lewat stdout, protokolnya sama dengan worker Go. Tanpa port, tidak bisa dijangkau dari jaringan, dan berhenti saat Python berhenti.
- `brain/utils/rust_worker.py` menyalakannya. `brain/utils/native_worker.py` sekarang dipakai bersama oleh worker Go dan Rust (build di belakang, restart setelah crash, cek versi protokol).
- Binary dibangun otomatis (`cargo build --release --locked`) bila belum ada atau lebih tua dari `rust/src`. Selama itu, di mesin tanpa Rust, atau bila sebuah file gagal dibaca Rust, MarkItDown yang mengerjakan.
- Jenis file: `.xlsx`, `.xlsm`, `.xls`, `.ods` (calamine), `.docx` dan `.pptx` (zip + roxmltree). Gambar di dalam arsip tetap diambil Python.
- OCR memakai OpenVINO bila paketnya terpasang (`OCR_ENGINE=auto`, bawaan). `OCR_ENGINE=onnxruntime` kembali ke cara lama. Gambar yang sama persis dalam satu upload (logo di tiap slide) dibaca sekali.
- Temuan sampingan: Python membaca jawaban worker tanpa buffer, sehingga jawaban 7 MB dibaca byte demi byte (1,7 s). Sekarang ber-buffer (35 ms). Worker Go ikut cepat.
- `SQUIDWINGS_RUST_WORKER=off` mematikan worker Rust.

## Fase 2: worker Go pindah ke Rust (selesai 2026-12-01)

`file_search` dan baca halaman web (`extract_page`) sebelumnya dikerjakan worker Go. Keduanya kerja berat, bukan web, jadi pindah ke Rust. Worker Go, `go/internal/fsearch` dan `go/internal/webextract` dicabut; gateway Go tetap.

Diukur di repo ini (56.104 file), median 5 kali, lewat jalur aplikasi (Python memanggil worker):

| Pekerjaan | Go | Rust | Kesamaan hasil |
|---|---|---|---|
| Cari `def ` (100.000 hasil) | 340 ms | 216 ms | sama persis (file, baris, teks) |
| Cari `todo` tanpa beda huruf besar/kecil | 1.288 ms | 675 ms | sama persis |
| Regex `def \w+_worker` | 1.634 ms | 1.263 ms | sama persis |
| Halaman web 469 KB | 31 ms | 31 ms | sama persis; halaman kalibrasi sama byte demi byte dengan Python |

- Regex yang hanya dibaca sama oleh mesin Python (`\b`, look-around, back-reference, `\A`, `\Z`, kelas bersarang, `&&`) tetap dikerjakan Python.
- Byte UTF-8 rusak diganti seperti Python (`errors="replace"`), lebih dekat daripada versi Go.
- Ditemukan dan diperbaiki: klien worker deadlock saat binary lebih tua dari kodenya (setelah update), sehingga upload dan pencarian hang. Bug ini sudah ada sejak worker Go.

## Fase 3a: membaca PDF (selesai 2026-12-01)

pdfplumber membangun setiap halaman dari pdfminer, yang membaca isi halaman token demi token dalam Python: 80% waktu baca PDF. Sekarang worker Rust membaca huruf, kotak, dan garis tiap halaman dengan pdfium (mesin PDF Chrome, C++, library yang sudah dibawa `pypdfium2`), lalu `brain/utils/pdf_native.py` memasukkannya ke cache objek halaman pdfplumber. Semua logika sesudahnya (baris, kata, tabel, potongan, urutan kolom) tetap kode yang sama, jadi akurasi yang sudah disetel tidak berubah.

| PDF | pdfminer | Rust (pdfium) | Kesamaan hasil |
|---|---|---|---|
| Dokumen teks 102 halaman, 207.610 huruf | 4.014 ms | 1.351 ms | Markdown sama persis |
| Presentasi TT Beach Club, 18 halaman, 40 gambar | 930 ms | 491 ms | Markdown sama persis |

- Huruf diukur pada 186.000 huruf: urutan sama, posisi atas dan bawah sama persis (dihitung dari baseline + descent seperti pdfminer), posisi horizontal paling jauh 2,4 pt. Ligatur seperti `ﬁ` digabung jadi satu huruf seperti di pdfminer.
- Halaman yang mungkin diletakkan berbeda oleh keduanya tetap dibaca pdfminer: halaman berputar, kotak halaman yang tidak mulai dari nol atau dipotong, atau ukuran halaman yang tidak sama.
- Membaca hurufnya sendiri kini 1,5 ms per halaman; sisa waktu ada di logika tata letak pdfplumber (fase 3b).

**Koreksi (2026-12-02).** Diuji pada 28 PDF asli (292 halaman: CV, surat kampus, peraturan, slide Canva dan PowerPoint, laporan), jalur ini membuat kata menempel di 8 PDF ("AgenAIberbahasaIndonesia"). Sebabnya: API teks pdfium tidak memberi glyph spasi asli di banyak PDF (Chrome, Canva). Ia membuangnya lalu menebak spasi dari celah, kadang di tempat yang salah ("o perasi"). pdfminer memberi glyph spasinya, dan pdfplumber butuh itu saat jarak antarkata di bawah 3 pt. API publik pdfium tidak punya cara membaca kode glyph asli.

Perbaikannya: worker menghitung spasi tebakan per halaman, dan halaman yang punya spasi tebakan dibaca pdfminer. Hasilnya 28 dari 28 PDF sama persis dengan pdfminer. Harganya, hampir semua halaman PDF asli (291 dari 292) kembali ke pdfminer; hanya halaman tanpa celah antarkata yang tetap cepat. Halaman yang kotaknya tidak mulai dari nol (umum di ekspor Canva dan PowerPoint) sekarang boleh lewat Rust, dengan koordinat yang digeser seperti pdfplumber.

Supaya PDF kembali cepat dengan benar, huruf harus dibaca langsung dari content stream seperti pdfminer (operator teks, font, encoding, ToUnicode, lebar glyph), bukan dari API teks pdfium. Itu masuk fase 5.

**Spasi asli dari content stream (2026-12-02, nyala bawaan; `PDF_REAL_SPACES=off` mematikan).** Worker membaca content stream dengan `lopdf` (`rust/src/pdfspaces.rs`): operator teks dan form, kode spasi tiap font (ToUnicode, Encoding dan Differences; Type0 hanya Identity-H/V; Type3 tidak). Bila jumlah glyph non-spasi sama dengan huruf dari pdfium, spasi asli disisipkan di posisinya; bila tidak, halaman ke pdfminer. Hasil pada 28 PDF: 212 dari 292 halaman bisa lewat Rust, waktu 17,0 s jadi 14,3 s, tapi baru 19 dari 28 PDF identik. Sisanya beda di teks berspasi lebar dan monospace ("1 4 T A HUN", "/ /"): lebar huruf dari pdfium adalah kotak glyph, bukan lebar langkah (advance) seperti pdfminer, jadi celah antarhuruf melewati toleransi 3 pt pdfplumber. Diperbaiki sesudahnya, lalu dinyalakan: spasi beruntun dibagi rata di celahnya (tadinya melewati huruf berikutnya, itu sebab "1 4 T A HUN"); tanda hubung akhir baris yang pdfium tulis sebagai U+0002 jadi `-`; tepi kanan huruf dari lebar langkah font (Widths, W/DW, Tz), bukan kotak glyph; dan ukuran huruf dibulatkan ke 0,001 pt di kedua jalur, karena noise float pdfminer (17,249999281249984 vs 17,249999281250012) mengacak pengelompokan per ukuran. Korpus akhir (Downloads, Documents, workspace; duplikat dibuang): 27 PDF, tidak ada satu kata pun yang berbeda, 26 identik persis, satu slide KasKu mengurutkan kartunya lain (versi Rust: 1, 2, 3 berurutan). Waktu 17,2 s jadi 13,2 s.

Korpus yang sama untuk Office (pembaca Rust fase 1 vs MarkItDown): XLSX acak 2.000/10.000/30.000 baris 15,3 s jadi 0,2 s (beda yang disengaja: angka penuh, sel kosong bukan `NaN`); PPTX 5,8 s jadi 4,1 s; DOCX 4,3 s jadi 1,9 s, tanpa isi yang hilang (beda: `payment_date` tidak di-escape jadi `payment\_date`, angka "0" dari slide tidak ikut). Ditemukan dan diperbaiki: daftar bernomor DOCX tertulis "1." semua; sekarang berurutan per daftar.

## Fase 4a dan 4b: OCR (selesai 2026-12-02)

Seluruh cara baca `local_ocr.py` (putar gambar, baca ulang dari salinan yang dibersihkan, cari teks di celah antarbaris, baca ulang baris yang ragu, urutan kolom) kini dikerjakan worker Rust di atas model PP-OCRv6 yang sama, lewat OpenVINO (Intel dan AMD) atau library ONNX Runtime yang dipasang paket Python. Python tetap mendekode gambar (`_prepare`): dekoder JPEG Rust membulatkan warna sedikit berbeda dari libjpeg, dan itu cukup untuk mengubah bacaan foto yang sulit.

Diukur pada 39 gambar asli di laptop ini (tangkapan layar, poster lowongan, foto, slide), tiap jalur di prosesnya sendiri:

| | Python | Rust |
|---|---|---|
| Waktu total | 194,9 s | 159,7 s |
| Kata yang sama | | rata-rata 98,1%, median 99,4%, 16 gambar identik |
| Keyakinan rata-rata | 0,872 | 0,874 |

Yang disamakan persis dengan kode asalnya dan diuji dengan fixture dari library aslinya (`scripts/ocr_geometry_fixture.py`, `rust/tests/data/ocr_geometry.json`):

- `unclip` seperti `pyclipper` (Clipper 6.4.2, sudut bulat dengan titik busur yang dibulatkan): 300 dari 300 kotak sama.
- `cv2.fillPoly` untuk skor kotak: 300 dari 300 mask sama.
- Normalisasi input deteksi seperti numpy (float32 kali 1/255, lalu dikurangi dalam float64).

Sisa selisih, sebabnya diketahui dan sengaja tidak dikejar:

- `cv2.resize` di mesin ini memakai Intel IPP. Untuk perbesaran, baris pertama dan terakhir hasilnya berbeda satu tingkat warna dari rumus OpenCV biasa; di mesin tanpa IPP, Python pun akan berbeda dengan hasil di sini.
- `cv2.minAreaRect` menghitung dalam float32, sehingga sudut kotak bisa jadi 285,99997, lalu dipotong ke 285. Rust menghitung 286. Pada peta deteksi yang sama, 183 dari 191 kotak identik; sisanya bergeser 1 piksel.
- Akibatnya hanya terasa di gambar yang padat dan buram (kolase lowongan: 89% kata sama, teks yang berbeda memang sampah di kedua jalur).

`OCR_RUST=off` mengembalikan OCR ke Python. `OCR_ENGINE=onnxruntime` memaksa ONNX Runtime.

Ditemukan dan diperbaiki: setiap proses Python yang menyalakan worker membangun ulang Rust dari nol di folder sementara, jadi saat sumber berubah, web dan terminal masing-masing menjalankan build penuh bersamaan (tadi lima sekaligus, 2 GB folder sementara tertinggal). Sekarang hanya satu proses yang membangun (file kunci di sebelah binary), dan hasil `cargo build --release` milik developer langsung dipakai bila lebih baru dari sumber.


Setelah itu, 2026-12-02: deck TT Beach Club masih 19 s OCR. Penyebabnya tiga, diukur pada 104 gambar asli (workspace, Pictures, Downloads):

| Bagian | Biaya | Hasil | Sekarang |
|---|---|---|---|
| Baca ulang (kontras, 2x, tajam) pada foto berwarna yang bacaan pertamanya kosong | 2 sampai 6 s per foto | 0 teks asli di sekitar 20 foto, hanya 1 huruf sampah | dilewati bila colourfulness > 15 (`PHOTO_COLOURFUL`) |
| Cari baris di celah (`fill_gaps`) pada gambar berwarna | 225 s total | teks asli di 3 gambar, sampah di 10 | hanya untuk halaman abu-abu |
| Gambar 1600x1600 dalam batch 3 stream | 13,8 s (sendiri 8,2 s) | | gambar dari 1 juta piksel dibaca sendiri dengan semua core (`OCR_ALONE_PX`) |

Hasil deck itu: OCR 19,1 s jadi 6,7 s (engine hangat), baca file 20,9 s jadi 11,2 s (proses baru). Teks penting tetap ada ("Fire Alarm Control Panel", "12V3.2Ah"); hilang hanya huruf sampah dari ikon dan foto.

## Fase 4c: NVIDIA bila ada, CPU bila tidak (2026-12-02, belum dicoba di GPU sungguhan)

Satu keputusan perangkat untuk semua mesin: `brain/utils/hardware.py`. NVIDIA terdeteksi lewat driver (`/proc/driver/nvidia`, `/dev/nvidia0`, atau `nvidia-smi -L`; macOS tidak pernah). `SQUIDWINGS_DEVICE=auto|cpu|cuda` menimpanya.

- **Setup** (`python scripts/setup.py`, `--gpu auto|on|off`): di mesin NVIDIA, ONNX Runtime versi CUDA plus cuDNN, cuBLAS, dan runtime CUDA dipasang ke folder data pengguna (`<data>/gpu`, sekitar 1,5 GB), tidak menukar paket `onnxruntime` di venv. Mesin tanpa NVIDIA tidak mengunduh apa pun.
- **OCR (worker Rust):** urutannya CUDA, lalu OpenVINO (Intel dan AMD), lalu ONNX Runtime di CPU. Worker dijalankan dengan path library CUDA. Bila CUDA gagal dimuat, ia turun ke CPU dan tetap membaca (dites: CUDA diminta tanpa library GPU, hasil tetap terbaca di CPU).
- **Whisper:** perangkat dari keputusan yang sama; cuBLAS dan cuDNN dari folder GPU dimuat dulu supaya CTranslate2 menemukannya.
- **OCR Python (cadangan):** tetap memakai CUDA bila paket `onnxruntime` di venv punya provider CUDA, kecuali `SQUIDWINGS_DEVICE=cpu`.

Laptop ini hanya punya GPU Intel, jadi yang terbukti baru jalur CPU, deteksi, pemilihan library, dan fallback. Jalur CUDA perlu dicoba di mesin NVIDIA: `python -m brain.utils.hardware --install`, lalu satu upload gambar.

## Fase 9a: HMM trading (2026-12-02)

Diukur dulu: fitur (`features.compute`) 19 ms untuk 2.400 bar dan 102 ms untuk 12.000 bar, jadi tetap di Python. Backtest 12.000 bar butuh 10,2 s, hampir semuanya di `hmm.py` (HMM Gaussian Baum-Welch dalam loop Python). Latihan dan filter HMM sekarang di Rust (`rust/src/hmm.rs`), dengan penjumlahan terkompensasi seperti `sum()` Python 3.12, sehingga parameter sama sampai 1e-16 dan hasil backtest (semua trade dan ringkasan) identik. Backtest 10,2 s jadi 1,0 s; proposal trading (`engine.propose`) memakai latihan yang sama.

## Fase 7, 8, 9b: diukur, tetap di tempatnya (2026-12-02)

- **Studio (fase 8):** kerja beratnya sudah bukan Python. Frame digambar mesin C `sqengine.c`, decode dan encode oleh ffmpeg (GPU bila ada, lewat `render_hub`). Python hanya menyusun file adegan dari `motion.json` dan menjalankan proses. Tidak ada yang perlu ditulis ulang.
- **Whisper (fase 7), diukur:** narasi asli 33,5 detik (video `reports/video-redhat`, naskah sebagai kunci), model `base`, bahasa Indonesia. faster-whisper (CTranslate2, sekarang) 2,89 s dengan WER 24,6%; whisper.cpp (dasar `whisper-rs`) 2,90 s dengan 12 thread dan WER 27,9%. Sama cepat, kurang akurat, dan menambah syarat cmake serta compiler C++ untuk membangun worker. Tetap faster-whisper.
- **Model candle trading (fase 9b), diukur:** forecast `base` (1,8 juta parameter) 166 ms dan `xl` (14,2 juta) 386 ms, termasuk menyiapkan data; inferensi sudah di C++ torch, jadi port ke crate `candle` tidak memberi percepatan berarti. Latihan tetap di torch. Fitur (`features.compute`, 19 ms) dan HMM versi numpy (`regime.py`) sudah cukup cepat.

## Fase 9c: model candle cepat di Rust (2026-12-06)

Fase 9b mengukur forecast GPT dan memutuskan torch tetap. Masalah yang lebih besar ternyata di hasilnya: GPT `base` (ARCH 4) hanya 0,24% lebih dekat dari tebakan tanpa otak, angka itu dipilih dari 188 kali ujian (jadi sedikit terlalu bagus), dan latihannya berjam-jam. Ujiannya juga hanya menilai tebakan tengah, padahal yang bisa ditebak di M5 emas adalah lebar gerak, bukan arahnya.

- **Model baru `rust/src/candle`** (`squidwings candle fit`, op worker `candle_predict`, `addons/trading/quant/candle_boost.py`): pohon kuantil (histogram, kedalaman 3) untuk 12 candle kali close/high/low kali 10/50/90%. Fiturnya 19 fitur GPT ditambah 12 fitur volatilitas (rata-rata TR 3 sampai 288 bar, profil jam dan hari dari bar latih saja).
- **Tidak pernah lebih buruk dari tanpa otak:** setiap model dicoba pada 15% bar latih terbaru yang ditahan. Pohonnya hanya dipakai bila menang di kedua paruh data tahanan itu, dengan bobot terbaik dari 0,25 sampai 1,25. Kalau tidak, tebakan tanpa otak yang dipakai. Tebakan tengah hanya untuk candle 1 sampai 3; lebih jauh dari itu sudah jalan acak.
- **Diuji walk-forward:** empat bulan sebelumnya, masing-masing dilatih hanya dari bar yang lebih tua, ditambah ujian akhir yang sama dengan GPT (60.982 bar, 2026-01-14 .. 2026-11-20):

| Periode | Error tengah | Pita 10-90% | Error total | Selisih candle 1 (poin) |
|---|---|---|---|---|
| 2026-06-19 .. 07-22 | 99,965% | 97,67% | 99,14% | +0,18 |
| 2026-07-22 .. 08-20 | 99,959% | 96,77% | 98,84% | +0,23 |
| 2026-08-20 .. 09-22 | 99,918% | 95,71% | 98,44% | +0,33 |
| 2026-09-22 .. 10-22 | 99,940% | 96,51% | 98,74% | +0,23 |
| 2026-10-22 .. 11-20 (ujian) | 99,933% | 96,49% | 98,73% | +0,20 |

  Pitanya lebih akurat di 5 dari 5 periode, dan tidak satu pun dari 36 target lebih buruk dari tanpa otak di periode mana pun. Pita 80% kena 79,2 sampai 79,4% di ujian. Arah tidak punya keunggulan: arah yang tertebak sama dengan sisi mayoritas, dan begitulah ia dilaporkan.
- **Waktu:** latihan penuh (5 periode, 108 model kecil, 76 dipakai) 41,5 detik di laptop ini pada nice 19; forecast dari worker 136 ms pertama kali (memuat model) lalu 3,5 ms, panel 17,7 ms lalu 0,5 ms dari cache (GPT `base` 166 ms); tebakan untuk 60.982 bar sekaligus 0,94 detik.
- **GPT ARCH 5 mulai dari model ini:** tebakannya jadi titik awal, jaringan hanya menambah koreksi (dimulai dari nol), jadi epoch 0 mendapat nilai ujian yang sama persis (99,933%, 96,486%, 98,726% pada 6.066 bar). Versi terbaik hanya diganti bila error total ujiannya lebih kecil. Dua epoch ukuran `fast` 4,5 detik per epoch; error total 98,73% jadi 98,69%. Panel dan analis memakai model dengan error total terkecil; GPT harus menang lebih dari 0,002 karena nilainya dipilih dari banyak ujian.
- Ujian GPT dulu melewatkan bar terbaru yang tidak muat satu langkah setengah jendela (19 bar di data ini). Kini jendela terakhir berakhir di bar terbaru, dan setiap bar ujian dinilai tepat sekali.
- **Ukuran besar (2026-12-06, permintaan pemilik: belajar lebih besar yang muat di laptop).** Profil `besar`: pohon sedalam 5 (dulu 3), 47 kolom (16 baru: tiga bar terakhir satu per satu, badan dan sumbu candle, volume tick dibanding biasanya pada jam itu, jarak ke high dan low hari ini, berapa banyak range harian yang terpakai, waktu sejak sesi buka, volatilitas 5 hari, volatilitas terealisasi), laju 0,05, dan empat model dirata-rata per tebakan. Kolom baru selalu di belakang, jadi model lama tetap terbaca. Diukur dengan walk-forward yang sama (5 periode), sambil GPT ikut berlatih di latar:

| Rata-rata 5 periode | Error tengah | Pita | Error total | Waktu | Memori puncak | Ukuran |
|---|---|---|---|---|---|---|
| `cepat` | 99,943% | 96,628% | 98,779% | 71 s | 90 MB | 2,7 MB |
| `cepat` + 47 kolom | 99,938% | 96,562% | 98,748% | 101 s | 90 MB | 3,0 MB |
| `besar` | 99,934% | 96,468% | 98,711% | 704 s | 211 MB | 41 MB |

  `besar` lebih baik dari `cepat` di 4 dari 5 periode (error total), dan tidak ada target yang lebih buruk dari tanpa otak di periode mana pun. Kenaikannya kecil (keunggulan atas tanpa otak 1,22% jadi 1,29%): batasnya jumlah data (61 ribu bar), bukan ukuran model. Forecast 4,3 ms setelah model dimuat (285 ms pertama kali); tebakan untuk semua bar, titik mulai GPT, 14 detik (dulu 1,1).
- **Model lama hanya diganti bila kalah.** Latihan baru disimpan sebagai calon, lalu `squidwings candle score` menilai model yang tersimpan pada bar ujian calon dengan tebakan tanpa otak yang sama. Calon dipakai hanya bila error totalnya lebih kecil; kalau tidak, model lama tetap dan percobaannya dicatat (`last_try`).
- **Tebakan out-of-fold untuk GPT (`squidwings candle oof`).** GPT ARCH 5 belajar di atas tebakan Rust pada bar latihan Rust sendiri. Di sana error total Rust 96,55% dari tanpa otak, di ujian 98,71%, jadi koreksi GPT tidak berlaku di bar baru: hanya 46 dari 145 epoch lebih baik dari titik mulainya, dan 50 epoch error tengahnya di atas tanpa otak. Kini bar latihan Rust dibagi lima potongan; tiap potongan ditebak resep yang sama yang dilatih tanpa potongan itu (bar yang targetnya masuk ke potongan, atau mulai dalam 12 bar sesudahnya, ikut dibuang). Hasil di emas M5: error total out-of-fold 98,81%, setara ujian. Lima latihan `besar` 487 detik, memori puncak 261 MB, 25 MB berkas per model Rust. GPT ARCH 6 juga memilih versi terbaiknya di bar cek sebelum ujian, dengan batas selisih cek-latih 0,010, sehingga skor ujiannya jujur. Epoch pertamanya: latih 100,02%, cek 99,96%, selisih -0,001 (ARCH 5: +0,017).

## Fase 6: harness, diukur per bagian (2026-12-02)

| Bagian | Python | Keputusan |
|---|---|---|
| Pemadat Markdown (`markdown_compact.py`), dipakai tiap upload, baca file, dan halaman web | 69 KB: 11,2 ms; 209 KB: 34,4 ms; 629 KB: 106 ms | **Pindah ke Rust** (pulldown-cmark): 2,4 / 6,8 / 18,9 ms termasuk panggilan worker. Hasil sama persis pada 1.947 file Markdown repo ini dan sumber skill. Teks di bawah 4.000 huruf tetap dikerjakan Python (panggilan worker lebih mahal). 2026-12-04: diganti port markdown-it-py di inti Rust, lihat fase 11 |
| Peringkat skill dan tool (`relevance.py`, BM25) | cari 0,6 ms; bangun indeks 21 ms (sekali, di-cache) | Tetap lewat worker, karena biaya panggilannya sebesar pekerjaannya. Pindah di fase 11 lewat inti dalam proses |
| Hitung token (`token_counter.py`) | di bawah 0,01 ms | Tetap |
| Ingatan antar-chat (`chat_recall.py`) | waktunya habis membaca riwayat dari penyimpanan chat, bukan menghitung | Tetap, sampai penyimpanan chat sendiri pindah |
| Pemeriksa ZIP (`file_scan.py`) | 470 ms untuk 400 file | Tetap untuk sekarang: isinya aturan keamanan (`command_risk`, `PromptShield`, `Redactor`) yang harus pindah bersama, dan upload ZIP jarang |

Beda kecil yang disengaja disamakan: daftar bernomor yang mulai dari 0 ditulis mulai dari 1, seperti markdown-it (yang hanya mencatat nomor awal selain 1, lalu Python membaca 0 sebagai kosong).

## Fase 11: harness penuh di Rust, satu modul demi satu modul (mulai 2026-12-03)

**Cara.** Logika `brain/` pindah ke crate `rust/core` (`squidwings-core`). Dengan fitur `python`, crate itu menjadi modul Python `squidwings_core` yang dimuat `brain/utils/rust_core.py` di proses yang sama (PyO3, abi3 untuk Python 3.12 ke atas). Satu panggilan semurah memanggil fungsi Python: tanpa proses worker, tanpa JSON. Karena itu bagian kecil yang sering dipanggil (peringkat, penjaga, parser) juga untung pindah, padahal di fase 6 bagian itu kalah oleh ongkos worker. Kode di `rust/core` adalah Rust biasa, jadi nanti dipakai langsung oleh binary harness Rust.

Tiap modul mengikuti langkah yang sama:

1. Ukur dulu versi Python-nya.
2. Salin logikanya ke `rust/core/src/<modul>.rs`, dengan nama file asal di atasnya.
3. Bandingkan dengan Python pada masukan asli dan acak (`==`, angka float juga). Rekam jawaban Python itu ke `tests/eval_data/<modul>_golden.json`, supaya `tests/test_rust_core.py` tetap membuktikannya setelah Python-nya hilang. Lalu ukur lagi.
4. Pemanggil memakai `rust_core.core().<Kelas>` langsung, dan file Python-nya dihapus. Tidak ada cadangan Python: Rust wajib.
5. Satu commit per modul.

**Build.** Sama seperti worker: prioritas rendah, di folder sementara yang langsung dihapus, jadi yang tersisa hanya `rust/bin/squidwings_core.so` (sekitar 0,5 MB). Launcher dan server web membangunnya saat mulai. Kalau masih belum ada atau lebih tua dari sumbernya saat dipakai, `core()` membangunnya dan menunggu, dan menolak jalan dengan pesan cara memasang Rust kalau `cargo` tidak ada. `PROTOCOL` di `rust/core/src/python.rs` dan `rust_core.py` harus sama.

**Batas ruang 15 GB.** `scripts/disk_budget.py` (bagian dari `check_all.sh`) menghitung isi checkout seperti `du`: hard link dihitung sekali dan symlink ke data runtime tidak diikuti. Pemeriksaan gagal di 15 GB dan memberi peringatan mulai 12 GB. Pada 2026-12-03 isinya 4,8 GB: `.venv` 2,85 GB, `rust/` 1,44 GB (hampir semuanya `rust/target`, bisa dikosongkan dengan `cargo clean`), `addons/` 0,32 GB. Dependensi dipilih yang ramping. Satu tumpukan HTTP baru masuk saat lapis jaringan dipindah.

**Urutan.** Dari lapis paling bawah (tanpa I/O) ke atas, supaya setiap modul yang pindah hanya memanggil modul yang sudah ada di Rust:

| Lapis | Modul `brain/` | Status |
|---|---|---|
| Dihapus, tidak dipakai | `utils/retry.py`, `security/integrity.py`, `security/secrets_vault.py` (hanya dipakai tes) | **dihapus 2026-12-03** |
| 1. Logika murni | `harness/relevance.py` | **selesai 2026-12-03, file Python dihapus** |
| | `input/` (hitung token, anggaran, batas token, ranking riwayat, pemangkas, cache prompt, think prompt) | **selesai 2026-12-03, file Python dihapus**; tinggal perekat `context_assembler.py` yang ikut `brain/memory` |
| | `skills/sections.py` (garis besar dan potongan panduan panjang) | **selesai 2026-12-03, file Python dihapus**. Regex judulnya ditiru persis, termasuk backtracking; 20.138 teks (138 panduan asli, 20.000 acak) sama dengan Python |
| | `skills/loader.py`: rekaman `Skill`, pembaca header `SKILL.md`/`*.md`, daftar panduan pendamping | **selesai 2026-12-03**. Kelas `Skill` sekarang objek Rust (`core().Skill`, `parse_skill`, `skill_guides`); `loader.py` tinggal `load_all` (cache, `FileWatch`, urutan sumber). Golden menyimpan teks 96 file (bawaan, add-on, 60 klon GitHub, 13 kasus pinggir: CRLF, `\r` saja, pemisah baris Unicode, kunci ganda) supaya tidak patah saat skill diedit |
| | `skills/selection.py`, `design.py`, `adapters.py`, `runtime.py` (memilih skill, rotasi desain, adapter, salinan skill per chat) | **selesai 2026-12-03**. `SkillBook` di Rust memegang semua skill dan bobot trigger; Python tinggal menyediakan yang memang hidup di Python (skill GitHub tersimpan, riwayat desain lintas chat lewat callback yang hanya dipanggil saat rotasi perlu). Golden: 58 skill, 194 permintaan acak dan nyata, 13 adapter |
| | `tools/toolbox/finance_id_tools.py` (19 alat: cicilan, bunga, NPV/IRR, diskon, PPN, zakat, terbilang, rupiah, nomor HP, plat nomor, BMI, kalori, detak jantung) | **selesai 2026-12-03**. Rust `tools/finance.rs` + `value.rs` (nilai keluaran yang membedakan `int` dan `float`, aturan `**`, `/`, `round`, `ceil` milik Python termasuk pesan errornya). Argumen dibaca di binding persis seperti `float(x)`, `int(x)`, dan truthiness Python, dengan urutan yang sama. Golden: 7.076 panggilan acak (1.744 berakhir error), semuanya identik. `pregnancy_dates` menunggu pengurai tanggal `units_time_tools`. Catatan: pesan error mengikuti Python 3.14 yang dipakai venv ("division by zero") |
| | `tools/toolbox/units_time_tools.py`, bagian murni: `unit_convert`, `unit_list`, `calendar_month`, `hijri_date`, `weton` | **selesai 2026-12-03**. Rust `tools/units.rs`; tabel 216 satuan dibuat dari dict Python (urutan dan nilai float sama). Golden: 10.499 panggilan; di luar golden, semua 3.652.059 tanggal 0001 sampai 9999 (hijriah, weton) dan 132.012 bulan tahun -500 sampai 10.500 (kalender, termasuk aturan Python 3.14 untuk tahun di luar 1 sampai 9999) sama persis. Argumen yang dibaca Python belakangan dibaca belakangan juga, dan errornya tetap error Python aslinya (`TypeError` tidak berubah jadi `ValueError`). `cron_next` menyusul hari yang sama: pengurai cron dan pencarian jadwal (jam dinding, `OverflowError` di tahun 9999 seperti datetime) di Rust, beserta `int()` dan `repr()` Python di `pytext.rs` supaya pesan errornya sama huruf demi huruf. Golden 5.108 panggilan, ditambah 300.000 ekspresi acak (digit Unicode, garis bawah, kutip, karakter kontrol) sama persis. Satu beda yang diketahui: surrogate tunggal tampil sebagai U+FFFD di pesan error. Bagian tanggal menyusul 2026-12-04 (baris di bawah) |
| | Pemindai kode berbahaya skill redhat (`skills/builtin/redhat/scripts/scan_patterns.py`, 110 aturan) | **selesai 2026-12-04**. Rust `rust/core/src/security.rs`; crate `regex` (linear, tanpa backtracking), lima aturan look-around (`eval`/`exec` lookbehind, `yaml.load`/`samesite` lookahead, SQL-concat) ditiru sebagai kode. `splitlines`, `strip`, filter placeholder rahasia, `# nosec`, dan nama khusus (Dockerfile) mengikuti Python huruf demi huruf. Meliputi Python/JS/TS/PHP + Go, Ruby, Java, C#, Rust, C/C++, Dockerfile, Terraform, Kubernetes, GitHub Actions, plus deteksi backdoor (reverse shell, webshell, eval terenkode, auth hardcoded). Atas seluruh repo: 597 temuan identik (urutan dan isi sama), ~30x lebih cepat (37 d jadi 1,4 d). Dipakai harness: gate penyelesaian (`brain/harness/verifier.py`) memindai file yang diubah, dan tool `security_scan`. Versi Python tetap jadi acuan portabel skill (stdlib saja), dipatok oleh tes exact-match atas fixture multi-bahasa |
| | `tools/toolbox/geo_maps_tools.py`, bagian OpenStreetMap: jenis tempat, jawaban Overpass dan Photon, rute, link Google Maps | **selesai 2026-12-04**, bersama fitur baru (kartu tempat dan kartu rute di chat), jadi bukan port 1:1 dengan golden: daftar jenis tempat diperluas (tempat makan, pura, pantai, wisata, SPKLU), tempat kembar digabung, label dan langkah rute dalam bahasa Indonesia. Rust `tools/maps.rs`; inti kini memakai `serde_json` (sudah ada di workspace, tidak menambah unduhan). Permintaan jaringan tetap di Python (`_net.py` dengan daftar host yang boleh, `get_text` untuk Rust). Rute dari OSRM FOSSGIS (`routing.openstreetmap.de`). Diuji: 5 tes Rust, 6 tes tool dengan jaringan palsu, 8 tes penyimpanan kartu dan endpoint. Masih Python: `parse_point`, `geo_distance`, `coord_convert`, `geo_area`, `maps_link`, dataset impor (`places_*`), `geocode` |
| | `skills/` lainnya (`sources`, `installer`, `connect`, `mcp_server`) dan sisa `tools/` (permintaan pemilik 2026-12-03: `tools`, `skills`, `input` yang utama) | berikutnya, bagian yang bukan perekat dulu. Skrip di dalam skill (`skills/builtin/*/scripts`, termasuk skrip Blender) adalah isi skill yang dijalankan agent menurut `SKILL.md`, bukan harness, jadi tetap apa adanya |
| | `security/command_risk.py` (penjaga perintah shell) | **selesai 2026-12-04**. Rust `command_risk.rs`: `shlex` posix dengan tanda baca `;&|()`, `os.path.normpath`, perbandingan `pathlib`, `urlsplit` beserta pemeriksaan IPv6 (`ipaddress`), IPvFuture dan NFKC yang bisa melempar `ValueError`, serta `\s`, `\w`, `\b` dan `(?i)` milik `re` (`(?i)i` juga cocok dengan İ dan ı, `(?i)k` dengan tanda Kelvin, `(?i)s` dengan ſ) ditiru persis. Python tinggal mencari yang ada di mesin: folder home, path rahasia, workspace yang di-`resolve`, folder proses. Path rahasia (sekitar 20 `resolve()`) hanya dicari saat sebuah kata menyebut path absolut, persis di titik yang sama dengan Python lama (Rust memberi sinyal, pembungkus memanggil ulang). Golden: 25.562 perintah dari 11 folder kerja (6.763 ditolak, 69 melempar `ValueError`), semuanya identik; ujung ke ujung di mesin ini dengan home dan path rahasia asli, 8.000 perintah identik |
| | Mesin regex Python (`re` untuk pola str) | **selesai 2026-12-04**, `rust/core/src/pyre.rs`: `Lib/re/_parser.py`, `_compiler.py` (termasuk `_optimize_charset` dan lipatan huruf besar/kecil) dan `Modules/_sre/sre_lib.h` CPython 3.14 diterjemahkan opcode demi opcode: urutan backtracking, `lastmark`, MARK_PUSH/POP, pelindung repeat lebar-nol, aturan `must_advance` antar-match, frame di stack heap (teks panjang tidak membuat stack native meluap). Tabel huruf (`unicode_tolower`, `_PyUnicode_ToUppercase`, `unicode_iscased`, `_EXTRA_CASES`) dibuat dari Python itu sendiri oleh `scripts/gen_pyre_tables.py`; crate Unicode dipatok ke Unicode 16.0, versi Python 3.14 (`unicode-normalization =0.1.24`, `unicode-properties =0.1.3`), dan sebuah tes gagal kalau Python di `.venv` berganti tanpa membuat ulang tabel. Tidak didukung karena tidak dipakai: LOCALE, VERBOSE, ASCII, grup atomik, repeat posesif, grup bersyarat (ditolak dengan error). Diuji: 365 pola literal yang dipakai kode ini x 277 teks asli (404.420 pemeriksaan), dan fuzz berbeda 135.619 pola acak (69.516 sebelum dan 66.103 sesudah optimasi terakhir) (grup, alternatif, look-around, back-reference, repeat malas dan berbatas, `(?i)`/`(?s)`/`(?m)`, pasangan huruf İ ı ſ K) x 6 teks x 8 operasi; semuanya sama dengan `re`. Lebih cepat dari `_sre` karena melewati percobaan yang pasti gagal di karakter pertamanya tanpa efek samping (filter karakter awal, cek `\b` di depan, cabang dan ekor repeat), perluasan dari trik yang `_sre` sendiri pakai untuk literal |
| | `security/redactor.py` (penyamar rahasia keluar), `security/prompt_shield.py` (skor prompt injection) | **selesai 2026-12-04**. Rust `redactor.rs` dan `prompt_shield.rs` di atas `pyre.rs`, pola disalin huruf demi huruf; `scrub_obj` menelusuri dict/list Python langsung dari Rust dengan urutan pemeriksaan tipe yang sama. Python tinggal pembungkus (`Redactor`, `PromptShield`, `ShieldVerdict`, `Severity`); parameter pola kustom yang tidak dipakai siapa pun dibuang. Golden: 12.433 teks redaksi, 512 kunci, 15.007 teks shield, ditambah `normalise` sama pada setiap code point Unicode dan 200.000 string acak (tanda gabung, Hangul, huruf lebar penuh), serta 3.007 nilai aneh (bytes acak, enum, UserDict) di `scrub_obj` |
| | `tools/toolbox/units_time_tools.py`, bagian tanggal: `parse_date`, `zone`, `date_info`, `date_diff`, `date_add`, `timezone_convert`, `unix_time`, `age_calc`, `countdown`, tanggal awal `hijri_date`/`weton`/`cron_next`, dan `pregnancy_dates` | **selesai 2026-12-04**, Python tidak lagi memakai `datetime`, `zoneinfo`, atau `dateutil` di sini. Rust `pydt.rs` (datetime dan zoneinfo CPython 3.14: kalender, timedelta dengan pembulatan dan pesan errornya, berkas TZif dari TZPATH atau paket `tzdata`, aturan TZ POSIX setelah transisi terakhir, aritmetika jam dinding, perbandingan tzinfo sama vs beda, `fromtimestamp` termasuk batas time_t dan EOVERFLOW glibc, `utcoffset` yang menolak offset sehari atau lebih seperti CPython), `dateutil.rs` (timelex, parser dengan dayfirst dan angka desimal persis, isoparse, relativedelta), `tools/time.rs`. Jam disuntikkan (`CLOCK` di modul Python) supaya tes tidak bergantung hari ini. Zona lokal dibaca seperti libc: kunci di TZ, lalu berkas `/etc/localtime`; kalau tidak ada keduanya (Windows, aturan POSIX di TZ), offset lokal diambil dari `time.localtime()`. Golden: 18.836 panggilan di empat waktu beku (zona aneh, satuan dan jumlah aneh, tahun 1 dan 9999, offset di luar ±24 jam, teks acak), ditambah fuzz 120.000 teks tanggal acak, semuanya identik. Catatan: tahun dua digit memakai tahun sekarang saat dipanggil, sedangkan dateutil memakai tahun saat modul diimpor (beda hanya pada proses yang berjalan melewati tahun baru). Untuk fase 12: Windows butuh data zona sendiri setelah paket `tzdata` Python hilang |
| | `security/taint.py`, `security/path_jail.py` | **selesai 2026-12-04**. Rust `taint.rs`: status per chat (sisa giliran, sumber, perintah yang ditanyakan dan yang disetujui) sebagai objek `TaintChat` yang disimpan Python di cache per chat (cache pindah di langkah 2), pola persetujuan dan `git push` di `pyre.rs`, perintah dikenali dari teks yang spasinya dirapikan seperti `" ".join(s.split())` (kunci SHA-256 lama hanya mewakili teks itu). Golden: 400 chat, 5.835 langkah acak, identik; 1,4x lebih cepat. Beda yang disengaja: pesan dengan surrogate tunggal dulu membuat `encode()` crash, sekarang dibaca biasa. `path_jail.py` **dihapus**: tidak ada pemakai di produksi (`Guard()` selalu dibuat tanpa jail, hanya tes yang membuatnya), jadi parameter `jail` dan pemeriksaan path di `Guard` ikut dihapus |
| | `security/policy_engine.py` (aturan allow / ask / deny tiap panggilan tool) | **selesai 2026-12-04**. Rust `policy.rs`: 8 aturan bawaan (pola disalin huruf demi huruf, di `pyre.rs`), urut prioritas yang stabil, cocok kalau tool tercakup dan setiap pola ditemukan di `str(argumen)`, mode strict dan default, pesan regex rusak seperti `re.error`. Tiap argumen dibaca sekali per panggilan, bukan sekali per aturan. Python tinggal tipe (`Decision`, `Rule`, `PolicyResult`, `PolicyEngine`). Golden: 21.567 perintah shell, 3.000 panggilan dengan argumen aneh, 6 set aturan kustom, 5 pola rusak, identik; 1,95x lebih cepat. **Dihapus** karena tidak ada pemakai di produksi: `policy.yaml` (tidak pernah dibaca aplikasi, dan isinya memblokir `sudo`, berlawanan dengan aturan pemilik), `PolicyEngine.load`/`from_dict`/`to_dict`/`is_allowed`, `PolicyDenied`, `Rule.matches`/`applies_to`/`to_dict`/`from_dict`, properti `PolicyResult` yang tidak dibaca |
| | `security/headers.py`, `access_gate.py`, `web_access.py`, `file_scan.py`, `guard.py`, `rate_guard.py`, `audit_chain.py`, `sandbox.py` | berikutnya |
| | `classifier/` (kata kunci, pola, skor, tingkat kesulitan, deteksi "lanjut") | **selesai 2026-12-04, 4 file Python dihapus** (`keyword_rules`, `pattern_matcher`, `confidence_scorer`, `continuation`). Rust `classifier.rs` di atas `pyre.rs`; `str.lower()`/`str.upper()` versi Python 3.14 (`pytext::lower`/`upper`, tabel dari Python, aturan sigma akhir CPython) karena std Rust memakai Unicode 17 dan 28 karakter berbeda. Python tinggal `IntentClassifier` (fallback model untuk pesan yang ragu) dan `ClassificationResult`. Golden: 9.410 teks, 7 keluaran per teks, identik. Versi pertama 0,9x Python; pyre kini memeriksa potongan literal wajib tiap pola sebelum mencoba posisi mana pun, jadi 5,9x |
| | `harness/recovery` (katalog 610 kasus error dan pencocoknya), `harness/model_errors.py` | **selesai 2026-12-04**. Rust `recovery.rs`: memuat `cases/*.yaml` (yaml-rust2; 610 kasus dibandingkan dengan PyYAML lewat golden), meng-compile pola dengan IGNORECASE di `pyre.rs`, memilih match terpanjang (seri: yang lebih dulu; match kosong = tidak ada), memotong teks panjang ke kepala dan ekor, membaca retry-after (digit Unicode diterima seperti `float()`), dan GIL dilepas selama mencocokkan. `model_errors`: kata jenis error dan pesannya di Rust, Python hanya membaca atribut exception. Golden: 6.913 teks error dan 452 exception model, identik. 1,8x lebih cepat. Python sisa: aksi otomatis (ulang, tunggu, buat folder, restart worker), jurnal, statistik |
| | `harness/tiers.py` (tier model dan batasnya) | **selesai 2026-12-04**. Rust `tiers.rs`: pola bawaan dan `harness.tiers` dari `models_config.yaml` (yaml-rust2, `dict.update`: daftar yang disebut file menggantikan default), IGNORECASE di `pyre.rs`, frontier dulu lalu lite. `AGENT_MAX_ROUNDS` dibaca seperti `isdigit()` lalu `int()` ("²" gagal dengan `ValueError` yang sama), `AGENT_TURN_TOKEN_BUDGET` dengan `_` dibuang, `AGENT_CONTEXT_CHARS`/`AGENT_TOOL_RESULT_CHARS` sekali saat pertama dipakai (Python: saat impor). Python tinggal `Tier` dan `Scaffold` (objek di-cache, terbatas 32). Golden: 20.029 id model di lima set pola, 3.048 nilai env, scaffold tiap tier, identik. `tier_for` 29 ms jadi 18 ms (20.029 id), `scaffold_for` 43 ms jadi 24 ms |
| | `harness/design_check.py` (apakah halaman mengikuti arah desain yang dipilih) | **selesai 2026-12-04, file Python dihapus**. Rust `design_check.rs`: file dibaca seperti `read_text(errors="ignore")` (UTF-8 rusak dibuang, `\r\n` dan `\r` jadi `\n`), proyek ditelusuri dengan urutan `os.walk` (file satu folder dulu, lalu subfolder; folder symlink terdaftar tapi tidak dimasuki), `PurePath.suffix` Python 3.14, enam pola template bawaan di `pyre.rs`, penanda CSS hasil build dicek dengan pencarian teks biasa yang setara polanya (diuji pada 20.000 teks acak), `style.json` lewat serde_json dengan `float()`, `str()` dan error Python untuk nilai yang aneh. `pytext` mendapat `float_repr` (`repr(float)`, digit terpendek dengan pembulatan seri ke genap) dan `parse_float` (`float(str)`), keduanya diuji pada 30.000 angka dan 20.000 teks acak; `lower` kini cepat per karakter ASCII walau teksnya tidak seluruhnya ASCII (6,7 ms jadi 0,9 ms untuk 227 ribu karakter). Pemanggil (`verifier.py`) memakai `core().harness.design_findings`. Golden: 3.000 workspace acak (symlink, file di atas 300 kB, lebih dari 400 file, folder yang dilewati), identik. Beda yang disengaja: `style.json` yang diedit tangan dengan `NaN`/`Infinity`, angka di luar 64 bit, atau objek di dalam `fonts`/`colors` bisa terbaca beda (versi Python bisa crash di sana); `style_pick` sendiri tidak pernah menulis itu. Proyek Laravel nyata (153 file UI): 2,70 ms jadi 1,94 ms |
| | `harness/divergence.py` (blok "think wider") dan `utils/style_history.py` (gaya yang dipakai belakangan, lintas chat) | **selesai 2026-12-04**. Rust `divergence.rs`: katalog `lenses.yaml` (yaml-rust2, dibaca ulang saat waktu atau ukuran file berubah), skor kata dengan batas `\w` seperti `(?<![\w])kata(?![\w])` lewat `memchr::memmem` (kemunculan yang tumpang tindih ikut dicoba), urutan stabil, `_PLAIN_RE`/`_AGAIN_RE` di `pyre.rs`, `str()`/`list()` Python untuk nilai YAML yang aneh. `pyrandom.rs`: MT19937 dengan seed int seperti CPython (`init_by_array`), `getrandbits`, `_randbelow`, `sample` (jalur pool dan jalur set), jadi `random.Random(seed)` memilih hal yang sama; tanpa seed, acak dari OS. `style_history.rs`: file JSON ditulis byte demi byte seperti `json.dumps(indent=1)` (ensure_ascii, urutan kunci; serde_json kini `preserve_order`, indexmap sudah ada di workspace), lalu `os.replace`. Python tinggal menunjuk file. Golden: 16.540 permintaan di lima katalog (asli, aneh, lebih dari 21 lensa, kosong, list) dengan pilihan acak ber-seed dan isi file riwayat sesudahnya, plus 360 urutan riwayat, identik. Beda yang disengaja: katalog yang berupa list YAML membuat Python crash di setiap giliran; Rust membacanya sebagai katalog kosong. Kata `yes`/`no`/`on`/`off` tanpa tanda kutip di katalog dibaca sebagai teks (YAML 1.2), bukan boolean seperti PyYAML; katalog sekarang tidak memakainya. 3.000 permintaan: `block` 513 ms jadi 56 ms, `domains_for` 454 ms jadi 10 ms |
| | `utils/markdown_compact.py` (pemadat Markdown untuk upload, baca file, dan halaman web) dan parser `markdown-it-py` di bawahnya | **selesai 2026-12-04**. Rust `markdown/`: markdown-it-py 4.3.0 (preset "commonmark" ditambah table dan strikethrough) diterjemahkan aturan demi aturan: blok (code, fence, blockquote, hr, list, reference, html_block, heading, lheading, paragraph, table), inline (text, newline, escape, backticks, strikethrough, emphasis, link, image, autolink, html_inline, entity), `balance_pairs`, `fragments_join`, `text_join`, mdurl (parse, format, encode, decode) dengan punycode, `normalizeReference`, 2.125 entitas HTML dan tabel tanda baca Unicode 16 dari Python 3.14, serta renderer HTML. Kebiasaan markdown-it yang janggal ikut disalin supaya setiap token sama (tipe, tag, nesting, attrs, map, level, children, content, markup, info, block, hidden), misalnya pencarian akhir teks dan backtick di seluruh sumber, bukan hanya sampai `posMax`. Pemadatnya di atas parser itu (`compact.rs`); `urlsplit`, `urlunsplit`, `parse_qsl`, `urlencode`, `unquote_plus` dan `quote_plus` dari `urllib.parse` kini `pyurl.rs`, bersama pemeriksa IPv6 dan NFKC yang dulu ada di `command_risk.rs`. Pola komentar, `<img>` dan tag ditulis tangan (sama dengan `re`, termasuk `İ`/`ı` di bawah IGNORECASE), karena menjalankan mesin regex di setiap posisi memakan seperenam waktu. Token inline dibaca paralel di semua core bila teks inlinenya 32 KB ke atas: setiap token inline berdiri sendiri setelah referensi terbaca, seperti di markdown-it. Python tinggal pembungkus yang mencatat peringatan. Jalur worker lama (pulldown-cmark, perintah `markdown`, `rust/src/mdcompact.rs`) dihapus. Golden: 1.609 dokumen (token dengan HTML hidup dan mati untuk setiap dokumen kelima, halaman HTML, halaman dengan `breaks`, `compact_markdown`, `fit_markdown`), termasuk satu dokumen 72 KB yang melewati jalur paralel. Fuzz pada kode akhir: 24.000 dokumen untuk token dan halaman, 15.146 untuk `compact` dan `fit` (termasuk semua file Markdown repo dan sumber skill), 200.000 dokumen penuh HTML (komentar, `<img`, `İmg`, `img²`, alt); sebelum optimasi terakhir sudah 62.000 dan 35.000 dokumen lagi; semuanya sama. Beda yang disengaja: surrogate tunggal dalam punycode (tidak bisa ada di string Rust) menjadi U+FFFD. Waktu ada di bagian "Pemadat Markdown di inti" di bawah |
| | `agent/telegram_format.py` dan `chat_widgets.as_text` | **selesai 2026-12-05, file Python dihapus**. Rust `telegram.rs` di atas parser `markdown/`: HTML Telegram (judul, daftar bertingkat dan bernomor, tabel sempit sebagai monospace dan lebar sebagai blok, kutipan, kode dengan nama bahasa yang aman, link `http`/`https`/`tg` saja), JSON dibaca dengan aturan pemindai C `json.loads` (NaN dan Infinity, bilangan bulat sampai 4.300 digit, kunci ganda: nilai terakhir di posisi yang pertama, koma di akhir ditolak) dan ditulis seperti `json.dumps(ensure_ascii=False)`, angka dicetak seperti `str()`, `repr(float)`, `int(float)` persis (juga 1e300) dan `f"{n:,}"`, digit Unicode di teks dibaca seperti `int()`. Error Python ikut sama (`OverflowError` untuk int yang tidak muat di float, `ValueError` batas 4.300 digit, `IndexError` untuk teks kosong panjang yang diringkas). Pemanggil memakai `rust_core.core().telegram`. Golden: 2.233 jawaban agent, 1.560 teks JSON, 1.609 dokumen golden Markdown (sidik jari), 300 halaman; fuzz 2 x 75.792 pemeriksaan dengan seed lain, semuanya identik. Beda yang disengaja: JSON lebih dalam dari 1.000 tingkat dikirim sebagai teks (Python membacanya sampai stack habis), surrogate tunggal jadi U+FFFD. Waktu: satu jawaban 0,8 sampai 4 KB 1.112 jadi 131 mikrodetik, 1.609 dokumen 497 jadi 56 ms, `body_html` 1.553 JSON 311 jadi 79 ms, `as_text` 10,0 jadi 9,0 ms |
| | `model/parser/tool_call_parser.py` (tool call di teks balasan) dan bagian teks `harness/guards.py` `repair_json_arguments` | **selesai 2026-12-05, parser Python dihapus**. Rust `toolcall.rs`: tiga format lama (DSML DeepSeek, tag `tool call begin`, blok ```` ```tool: ````) diport dengan pola `pyre.rs` yang sama, id dan teks sisa ikut sama; kalau format lama menemukan panggilan, format baru tidak dicoba. Format baru: `<tool_call>` (JSON, `<function=...>`, `<arg_key>`), `[TOOL_CALLS]`, `<|python_tag|>`, `<function=...>`, `<invoke>`, Kimi K2, token DeepSeek V3/R1/V3.1, JSON dan panggilan gaya Python yang menyebut tool yang ditawarkan, contoh di dalam blok kode dilewati. Rust `repair.rs` (tipe JSON bersama dipindah ke `json.rs`): objek yang dibaca Python dibaca sama persis (`json.loads` dulu, lalu `ast.literal_eval`: kutip tunggal, True/None, tuple, `0x1F`, `1_000`, string berderet, komentar `#`); yang baru: baris baru mentah di string, escape yang bukan escape JSON tetap teks (path Windows, regex), kutip tak di-escape di dalam string, key tanpa kutip, koma hilang, `//` dan `/* */`, kurung kurawal hilang; teks terpotong ditolak dengan alasannya. Golden: 4.874 teks argumen (3.694 dibaca Python, semuanya sama; 246 tambahan dibaca Rust; teks terpotong dan dua objek tetap ditolak) dan 409 balasan berformat lama (sama persis); 3.842 balasan biasa tanpa satu panggilan palsu. Beda yang disengaja: `,}` di dalam string tidak lagi dihapus, `\x41` dan escape non-JSON lain tetap tertulis, pasangan surrogate jadi satu karakter, argumen lebih dalam dari 256 tingkat ditolak, int lebih dari 4.300 digit dijawab None (Python melempar ValueError ke agent loop). Waktu: 4.874 teks argumen 84 jadi 17 ms, 409 balasan berformat lama 18,8 jadi 14,9 ms, 1.609 balasan biasa 38,6 jadi 14,9 ms walaupun membaca 9 format lebih banyak |
| 2. State dan file | `memory/chat_recall.py`, `memory/conversation_store.py`, `security/audit_chain.py`, `security/rate_guard.py`, `utils/cache.py`, `utils/datastore/*`, `model/router/store.py` | |
| 3. Jaringan | `model/connection/*`, `model/stream/*`, `browser/cdp.py`, `agent/telegram_connector.py` | |
| 4. Otak | `harness/guards.py`, `verifier.py`, `tool_select.py`, `autopilot.py`, `agent/agent_loop.py`, `orchestrator.py`, `team_*`; terakhir binary `squidwings agent` menggantikan `main.py` | |

### Pemadat Markdown di inti (2026-12-04)

`compact_markdown` pada potongan sumber skill, milidetik. Angka pertama: median 30 panggilan yang berjeda 20 ms, seperti di aplikasi (CPU sempat turun kecepatan, jadi semuanya lebih lambat); angka kedua: tercepat dari panggilan beruntun. Jalur lama: Python di bawah 4.000 huruf, worker pulldown-cmark di atasnya.

| Ukuran | Python | Jalur lama | Inti Rust |
|---|---|---|---|
| 1,5 KB | 1,61 / 0,22 | 1,42 / 0,23 | 0,21 / 0,02 |
| 3,9 KB | 3,48 / 0,63 | 3,21 / 0,63 | 0,49 / 0,05 |
| 20 KB | 10,33 / 3,07 | 2,64 / 0,76 | 2,12 / 0,45 |
| 69 KB | 24,57 / 13,81 | 5,26 / 1,78 | 4,82 / 1,43 |
| 209 KB | 56,85 / 46,74 | 10,95 / 4,37 | 8,93 / 2,81 |
| 629 KB | 114,98 / 103,96 | 20,16 / 9,50 | 15,91 / 5,94 |

Versi pertama port ini lebih lambat dari worker untuk dokumen besar (629 KB: 13,7 ms lawan 11,2 ms). Yang membuatnya menang, diukur satu per satu dengan sampel stack gdb (perf ditutup kernel di laptop ini): pola HTML ditulis tangan (seperenam waktu habis menyalakan mesin regex di setiap posisi), token inline dibaca dan ditulis ulang paralel mulai 32 KB teks inline (di bawahnya, membangunkan thread yang tidur sama mahalnya dengan yang dihemat), token dibebaskan di thread pool, buffer dipakai ulang dan diberi ukuran sejak awal, baris hasil langsung jadi satu teks.

### Fase 12: nol Python (permintaan pemilik 2026-12-04)

Pemilik: "No python di proyek ini, all in semua rust. Ga boleh ada python 1 pun." Ini melanjutkan fase 11 sampai habis: setiap file `.py` milik proyek pindah ke Rust, lalu `.venv`, `requirements*.txt` dan pytest ikut hilang. Caranya tetap sama: jawaban Python direkam ke golden sebelum filenya dihapus, Rust harus sama persis dan tidak boleh lebih lambat, satu commit per modul. Aplikasi harus tetap jalan setiap hari selama pemindahan, jadi urutannya dari bawah ke atas, dan prosesnya baru dibalik (binary Rust jadi tuan rumah, Python tidak dimuat lagi) setelah lapisan paling atas pindah.

Sisa per 2026-12-05 (baris Python, di luar tes; 375 file, 94,2k baris): `tools` 20.2k, `addons/trading` 14.9k, `brain/utils` 14.6k, `brain/agent` 9.5k, `skills` 6.6k (termasuk 25 skrip skill bawaan), `brain/model` 6.1k, `addons/studio` 3.6k, `web` 3.5k, `brain/security` 3.0k, `main.py` 2.6k, `brain/memory` 2.2k, `brain/harness` 2.1k, `brain/browser` 1.3k, `brain/config` 1.1k, `scripts` 1.0k, sisanya kecil. Tes Python 30k baris.

Urutan:

1. **Logika murni yang tersisa**: `security/` (taint, path_jail, headers, access_gate, policy_engine, web_access, file_scan, guard, rate_guard, audit_chain, sandbox), `harness/` (tiers, divergence, design_check, playbooks, briefing, autopilot, tool_select, verifier, guards), `agent/telegram_format`, `utils/` yang murni (cli_formatter, chat_widgets, helpers, extract), `config/`, `system_prompt`, `skills/` (sources, installer, connect, mcp_server), bagian murni `tools/`.
2. **State dan file**: `memory/`, `conversation_store`, `utils/cache`, `utils/datastore`, `model/router/store`.
3. **Jaringan**: klien model (`model/connection`, `model/stream`), Chrome (`browser/cdp`), Telegram, pencarian web. Butuh tumpukan HTTP async (tokio, reqwest) di Rust.
4. **Otak**: `agent_loop`, `orchestrator`, tim agent.
5. **Tuan rumah**: server web (`web/`, FastAPI) ke Rust (axum) di belakang gateway Go yang sudah ada, `main.py` jadi subperintah binary `squidwings` (`web`, `chat`, `tunnel`, `addon`, `skills`), `scripts/*.py` jadi subperintah juga.
6. **Machine learning dan add-on**: OCR (model ONNX lewat `ort`/OpenVINO dari Rust), suara ke teks (whisper lewat binding Rust), trading (model torch dipindah ke `candle`, dengan pemeriksaan bahwa prediksi model yang sama keluar sama), Studio, Wi-Fi, IDE.
7. **Skrip di dalam skill bawaan** (`skills/builtin/*/scripts/*.py`, 25 file, dijalankan agent menurut `SKILL.md`): jadi subperintah `squidwings`, dan `SKILL.md`-nya diubah. Klon skill GitHub (`skills/.sources/`, di-ignore git, bukan kode proyek ini) tetap apa adanya: itu isi repositori orang lain.
8. **Tes**: pytest diganti `cargo test` yang membaca golden yang sama; lalu `.venv` dan `requirements*.txt` dihapus.

Status per modul ada di tabel lapis di atas.

### `input/` (selesai 2026-12-03)

Sepuluh file Python pindah ke `rust/core/src/input/` dan dihapus. Token dihitung dengan `tiktoken-rs` (encoding cl100k_base yang sama), dan hasilnya sama persis dengan tiktoken pada teks repo, Unicode, dan token khusus. Teks yang memuat token khusus (`<|endoftext|>` dan sejenisnya, yang ditolak tiktoken) diperkirakan dari panjangnya, seperti dulu. Jawaban Python tersimpan di `tests/eval_data/input_golden.json.gz` (64 KB): hitungan per model, pemangkas, ranking, penanda cache, anggaran, dan batas token.

Diukur pada riwayat 300 pesan (sekitar 480 KB):

| Pekerjaan | Python | Rust |
|---|---|---|
| Hitung token, teks baru | 37,0 ms | 33,4 ms |
| Hitung token, teks yang sudah pernah dihitung | 0,05 ms | 0,03 ms (awalnya 0,29 ms, lihat di bawah) |
| Pemangkas pesan (`optimize`) | 12,6 ms | 0,3 ms |
| Ranking riwayat (`select_top`) | 9,6 ms | 7,5 ms |

Hitungan ulang awalnya lebih lambat di Rust: `lru_cache` Python memakai hash yang sudah tersimpan di objek string, sedangkan Rust menyalin dan meng-hash ulang seluruh teks. Sejak 2026-12-03 binding Python mengingat hitungan dengan kunci hash str Python itu sendiri plus panjangnya (hanya str asli, bukan subclass), jadi riwayat 300 pesan (434 KB) dihitung ulang dalam 0,028 ms, lawan 0,049 ms di Python. Teks bertoken khusus disimpan sebagai jumlah huruf, jadi taksirannya tetap mengikuti model tiap panggilan. Pemangkas dan ranking menghitung biaya tiap pesan sekali lalu menjumlahkannya, karena hitungan pesan bisa dijumlah; Python menghitung ulang daftar lengkap untuk setiap calon.

Satu beda yang disengaja: penanda cache Python crash pada pesan sistem dengan content `None` kalau batas minimalnya sangat kecil. Rust melewati pesan itu.

### `harness/relevance.py` (selesai 2026-12-03)

BM25 untuk mencari skill dan tool, plus bobot IDF untuk frasa trigger. Diukur dengan 58 skill aktif di mesin ini:

| Pekerjaan | Python | Rust (dalam proses) |
|---|---|---|
| Membangun indeks (sekali, lalu di-cache) | 1,14 ms | 1,38 ms (termasuk menyalin dokumen ke Rust); setelah kata dipinjam, bukan disalin satu per satu: 139 skill 2,13 → 1,43 ms, 167 tool 4,37 → 2,60 ms |
| Satu pencarian | 0,114 ms | 0,014 ms |
| Skor trigger semua skill pada pesan 2 KB | 30,1 ms | 0,21 ms |

Skornya sama sampai bit terakhir, karena dua hal disalin persis:

- urutan penjumlahan;
- `sum()` Python 3.12+, yang memakai penjumlahan terkompensasi Neumaier (`rust/core/src/pysum.rs`).

Pembanding memakai skill asli dan data acak dengan huruf non-ASCII (`é`, `ß`, tanda Kelvin, `İ`), frasa yang bertumpuk, batas negatif, dan id yang tidak ada. Jawaban Python-nya terekam di `tests/eval_data/relevance_golden.json`. Id yang bukan string ditolak (`TypeError`), surrogate tunggal dibaca sebagai U+FFFD.

**Catatan untuk modul berikutnya.** Hampir semua modul di lapis 1 memakai `re` Python, dan `regex` Rust berbeda di tepinya:

- `\s` Python ikut menangkap `\x1c` sampai `\x1f`;
- `\w` dan `\b` Python tidak menghitung tanda gabung (combining mark) sebagai huruf;
- backreference (`\2` di pola redactor) tidak ada di `regex` Rust.

Untuk redactor, beda seperti ini bisa membuat rahasia lolos tanpa disamarkan. Karena itu langkah berikutnya adalah lapisan regex dengan aturan Python (kelas huruf dari `pytext`, backreference ditangani sendiri), baru modul-modul itu menyusul.

### `skills/` dan alat toolbox, diukur (2026-12-03)

Python lama diambil dari git sebelum tiap port, dijalankan dengan masukan yang sama dengan Rust yang dipakai sekarang, diambil yang tercepat dari 5 kali:

| Pekerjaan | Python | Rust |
|---|---|---|
| Membaca skill, 123 file `SKILL.md` | 18,4 ms | 3,4 ms |
| Alat keuangan dan format Indonesia, 7.076 panggilan | 92,2 ms | 33,8 ms |
| Garis besar + potongan, 123 panduan | 73,7 ms | 33,3 ms |
| Memilih skill, 194 permintaan | 38,0 ms | 21,0 ms |
| Daftar skill untuk prompt (`index_text`), 50 permintaan | 3,9 ms | 2,9 ms |
| Konversi satuan dan kalender bulan, 6.489 panggilan | 23,7 ms | 10,9 ms |
| Hijriah + weton tanpa `parse_date`, 20.000 tanggal | 43,1 ms | 37,3 ms |
| `cron_next`, 5.108 panggilan | 814,8 ms | 178,3 ms |
| Mengolah jawaban Overpass, 200 tempat (2026-12-04, terbaik dari 7) | 0,690 ms | 0,484 ms |
| Pindai kode berbahaya, seluruh repo (2026-12-04, terbaik dari 5) | 32.500 ms | 1.096 ms |
| Penjaga perintah shell, 1.200 perintah agent biasa (2026-12-04, terbaik dari 3) | 72,6 ms | 21,8 ms |
| Penjaga perintah shell, 400 perintah dengan path absolut | 234,0 ms | 138,0 ms |
| Redaksi rahasia (`Redactor.scrub`), 12.433 teks (2026-12-04, terbaik dari 5) | 175,7 ms | 104,0 ms |
| Redaksi file 49 KB x 20 | 199,7 ms | 86,6 ms |
| `scrub_obj`, 300 pesan chat | 2,5 ms | 1,3 ms |
| Prompt shield, 15.007 teks | 251,9 ms | 184,5 ms |
| Prompt shield, file 49 KB x 20 | 230,9 ms | 144,0 ms |
| Klasifikasi intent, 9.410 teks (2026-12-04, terbaik dari 3) | 1.805 ms | 306 ms |
| Diagnosis error (katalog recovery), 3.000 error pendek | 3.476 ms | 1.925 ms |
| Diagnosis error, 100 output panjang (lebih dari 2.000 karakter) | 7.223 ms | 4.015 ms |
| Tool tanggal, per panggilan (2026-12-04, terbaik dari 3, rata-rata atas baris golden yang berhasil): `date_diff` | 90,9 µs | 15,7 µs |
| `age_calc` | 92,7 µs | 16,4 µs |
| `timezone_convert` | 62,6 µs | 12,5 µs |
| `date_info` | 52,3 µs | 11,1 µs |
| `date_add` | 42,7 µs | 10,3 µs |
| `countdown`, `unix_time`, `hijri_date`, `weton`, `pregnancy_dates` | 41 sampai 47 µs | 8,7 sampai 10,6 µs |
| `cron_next` (20 panggilan) | 37,2 µs | 16,8 µs |
| Taint, 5.835 langkah golden (2026-12-04, terbaik dari 5) | 6,54 ms | 4,60 ms |
| Policy engine, 24.567 panggilan golden (2026-12-04, terbaik dari 3) | 185 ms | 95 ms |

Overpass: Python lama hanya `json.loads`, jarak, dan urut. Rust juga menggabungkan tempat kembar, memberi label Indonesia, dan merapikan alamat serta masakan. Versi pertama Rust 0,735 ms, lebih lambat, karena tempat kembar dicari dengan membandingkan semua pasangan (200² haversine). Sekarang dicari lewat nama dan titik yang dibulatkan, dan label dicocokkan tanpa membuat string baru. Jaringan tetap jauh lebih lama (Overpass publik 1 sampai 10 detik).

Redaktor dan prompt shield: versi pertama di atas `pyre.rs` benar tapi 2,5 sampai 5 kali lebih lambat dari Python, karena tiap posisi percobaan mengalokasikan stack frame baru, `\w`/`\b`/`\s` dan lipatan huruf selalu lewat tabel Unicode, dan pola `assignment` (`[a-z0-9_\-]*(?:api…|secret|token…)`) mencoba tiap alternatif dan tiap titik mundur lewat frame. Diperbaiki dengan buffer kerja per thread yang dipakai ulang, jalur cepat ASCII, tabel ASCII per himpunan karakter, dan melewati percobaan yang pasti gagal di karakter pertamanya. Hasil tiap langkah diperiksa ulang terhadap semua golden dan fuzz.

Penjaga perintah shell: menilai saja di Rust sekitar 6 µs per perintah. Sisanya biaya mesin di Python (resolve home dan workspace). Untuk perintah yang menyebut path absolut, sekitar 20 `resolve()` path rahasia mendominasi (sekitar 370 µs); Python lama malah melakukannya sekali per token path absolut.

Hijriah dan weton nyaris tidak menghitung apa-apa; waktunya habis untuk membuat dict jawaban. Kunci dict kini dibuat sekali per nama dan disimpan (hash-nya ikut tersimpan), sehingga Rust 45,1 ms jadi 37,3 ms. Lewat alatnya sendiri, 99% waktu ada di `parse_date` (dateutil), yang belum pindah.

`index_text` awalnya lebih lambat (5,2 ms): Rust menghitung skor trigger di dalam pembanding sort, jadi n log n kali, sedangkan `sorted(key=...)` Python sekali per skill. Kuncinya sekarang dihitung sekali.

## Fase berikutnya: semua kerja berat yang masih di Python

Urutan menurut yang paling terasa bagi pengguna. Tiap fase: ukur dulu, hasil sama dengan Python (tes pembanding), cadangan Python tetap ada, satu commit per fase.

| Fase | Isi | Asal (Python) | Cara di Rust |
|---|---|---|---|
| 4c | Uji OCR CUDA di mesin NVIDIA sungguhan | kode sudah ada | `python -m brain.utils.hardware --install`, satu upload gambar |

### Fase 10: mesin Studio (selesai 2026-12-03)

**Hasil.** Ekspor, still, mix audio, dan blok video kode dikerjakan `squidwings studio ...` (`rust/src/studio/`), port `sqengine.c` dengan file adegan, opsi, pesan, dan kode keluar yang sama. `renderer.py` memakai Rust bila binary-nya sudah dibangun dari sumber terbaru, selain itu mesin C (`STUDIO_ENGINE=c` memaksa C). `sqengine.c` tetap ada sebagai cadangan sampai pagar di Windows juga lulus.

**Pagar piksel.** Empat proyek asli (Absensi, Demo efek gerak, Jedag-jedug, Letusan Toba): 12 lembar still (4 waktu masing-masing) dan seluruh 2.505 frame video sama byte demi byte dengan C. `tests/test_studio_rust_engine.py` mengulanginya pada adegan buatan yang memakai semua efek (3D, mask, LUT, chroma key, motion blur, bayangan, wiggle, transisi wipe dan iris, teks dengan stroke, gambar, grade) dengan 1 dan 3 thread, plus frame video mentah, batas memori, serta `blocks` dan `patch`.

| Ekspor (1080p, 11 thread, laptop Core 5 120U) | C: waktu / CPU / memori puncak | Rust: waktu / CPU / memori puncak |
|---|---|---|
| Absensi (28 s, 840 frame), mesin saja | 13,4 s / 25,8 s / 32 MB | 4,4 s / 18,9 s / 46 MB |
| Demo efek gerak (180 frame), mesin saja | 76,5 s / 708,6 s / 144 MB | 13,7 s / 95,9 s / 96 MB |
| Jedag-jedug (360 frame), mesin saja | 47,6 s / 355,1 s / 176 MB | 6,7 s / 49,1 s / 85 MB |
| Letusan Toba (1.125 frame, 16 klip video), mesin + decoder | 133,9 s / 779,3 s / 5.208 MB | 79,9 s / 710,1 s / 830 MB |
| Absensi, ekspor penuh (VAAPI) | 22,3 s / 49,1 s / 118 MB | 9,9 s / 48,9 s / 137 MB |
| Demo efek gerak, ekspor penuh | 81,8 s / 746,6 s / 242 MB | 15,0 s / 108,2 s / 194 MB |
| Jedag-jedug, ekspor penuh | 52,8 s / 383,8 s / 273 MB | 10,3 s / 75,6 s / 213 MB |
| Letusan Toba, ekspor penuh | 155,7 s / 879,6 s / 5.329 MB | 79,4 s / 705,9 s / 897 MB |

Memori puncak dihitung untuk seluruh pohon proses (mesin, decoder ffmpeg, encoder). Dari mana selisihnya:

- **Kerja per lapisan hanya di kotaknya.** Mesin C membersihkan, mem-blur, membayangi, merata-rata motion blur, memproyeksikan 3D, dan menimpa setiap lapisan ke seluruh frame. Rust melakukannya di kotak yang bisa dijangkau lapisan itu (blur menambah jangkauannya). Hasilnya sama karena di luar kotak itu pikselnya nol. Inilah yang memotong CPU Demo efek gerak dan Jedag-jedug 7 kali.
- **Frame yang sama tidak digambar ulang.** Bila keadaan semua lapisan (angka, warna, transisi, frame video yang diminta) sama dengan frame sebelumnya, byte frame sebelumnya dikirim lagi.
- **Decoder video.** Tiap klip dibaca di thread sendiri satu frame lebih dulu, dan ditutup begitu lapisannya selesai. Mesin C membiarkan 16 decoder Toba hidup sampai akhir ekspor (5,2 GB). Waktu Toba sekarang dibatasi decode ffmpeg, bukan menggambar.
- **Menulis sambil menggambar.** Konversi ke RGBA paralel, dan frame ditulis ke ffmpeg oleh thread lain sementara frame berikutnya digambar.

**Yang tidak dikerjakan, dan alasannya.** ffmpeg tidak ditulis ulang: codec H.264/HEVC, kode assembly-nya, dan encoder GPU (VAAPI, NVENC, Quick Sync, VideoToolbox, AMF) tidak punya pengganti Rust murni yang secepat itu; menulis ulang berarti lebih lambat dan tidak jalan di semua perangkat. Konversi RGBA ke YUV di Rust (supaya pipa ke ffmpeg 2,7 kali lebih kecil) juga belum: encode menambah 3 sampai 5 detik pada ekspor di atas, dan hasilnya harus dicocokkan dulu dengan swscale. Absensi memakai memori sedikit lebih banyak (46 MB lawan 32 MB) karena frame kedua untuk thread penulis.

### Fase 5: PDF dari A sampai Z (selesai 2026-12-02)

**Hasil.** Teks PDF sekarang dibaca seluruhnya oleh Rust (`rust/src/pdfread/`, op worker `pdf_text`), dari byte file sampai blok Markdown per halaman. Python menambahkan gambar halaman (pypdfium2), menandai teks rusak (`_garbled`), dan membaca halaman yang Rust serahkan. Jalur pdfium fase 3a (`pdf_native.py`, `pdf.rs`, `pdfspaces.rs`, crate `pdfium-render`) dicabut.

| Korpus | Halaman | Sama persis dengan pdfminer + pdfplumber | Beda | Ke Python |
|---|---|---|---|---|
| PDF asli 1 (Music, Downloads, workspace) | 683 | 682 | 1 | 0 |
| PDF asli 2 (sisa PDF di mesin ini) | 570 | 569 | 0 | 1 (PDF terenkripsi) |
| PDF buatan (Chrome: kolom, tabel, drop cap, Arab/Thai/CJK; LibreOffice: Word lanskap, Excel, PowerPoint; cairo) | 9 | 9 | 0 | 0 |

Satu halaman yang beda adalah PDF buatan tangan dengan `startxref` rusak: pdfminer gagal menemukan isinya dan membaca 0 huruf, sedangkan Rust membacanya; hasil Rust sama persis dengan keluaran produksi sebelumnya (jalur pdfium).

| Jalur teks, 1.253 halaman | Waktu |
|---|---|
| pdfminer + pdfplumber (Python murni) | 47,5 s |
| Produksi lama (huruf dari pdfium, lalu pdfplumber) | 36,3 s |
| Rust `pdf_text` | 6,6 s |

Dibanding produksi lama, 42 dari 1.252 halaman berubah, dan semuanya kembali sama dengan pdfminer: pdfium memecah kata ("Ap p Cash •Kelo m pok 6" jadi "AppCash • Kelompok 6"), membuang emoji, dan menggabungkan baris tabel berkolom.

Yang sengaja diserahkan ke Python (halaman `null`, atau seluruh dokumen): halaman berputar (`Rotate`), MediaBox terbalik, PDF terenkripsi, font CJK yang butuh file CMap bawaan pdfminer, filter stream yang tidak dibuka lopdf, dan semua keadaan yang membuat pdfminer atau pdfplumber melempar error (oktal di atas 255, kamus ganjil, potongan di luar halaman). Panic di satu halaman hanya mengorbankan halaman itu. `PDF_RUST=off` kembali ke jalur Python penuh.

### Rencana fase 5 (ditulis sebelum dikerjakan, 2026-12-02)

**Tujuan:** teks PDF dibaca seluruhnya oleh Rust, dari byte file sampai blok Markdown per halaman. Python hanya menambahkan gambar halaman (pypdfium2) dan menjadi cadangan.

**Selesai bila:** korpus PDF asli di mesin ini (Downloads, Documents, workspace, Music, unggahan; duplikat dibuang) memberi Markdown yang sama persis dengan jalur Python, halaman yang tidak bisa dibaca persis diserahkan ke Python, dan semua cek `scripts/check_all.sh` lulus.

**Pengguna dan alurnya:** siapa pun yang mengunggah PDF di web, terminal, atau Telegram (`brain/utils/intake.py` → `extract.extract`). Yang terasa: PDF terbaca lebih cepat, isi tidak berubah.

**Yang berubah:**

| Bagian | Asal Python | Rust (`rust/src/pdfread/`) |
|---|---|---|
| Tokenizer PostScript (content stream, CMap, header Type1) | `pdfminer/psparser.py`, `PDFContentParser` | `lex.rs` |
| Font: encoding, Differences, ToUnicode, lebar, descent, 26 font standar, cmap TrueType di font CID | `pdffont.py`, `cmapdb.py`, `encodingdb.py`, `glyphlist.py`, `latin_enc.py`, `fontmetrics.py` | `font.rs` + tabel di `data/` (dibuat dari pdfminer oleh `scripts/gen_pdf_tables.py`) |
| Interpreter: operator teks, path, form XObject, gambar inline dilewati | `pdfinterp.py`, `pdfdevice.py`, `converter.py`, `layout.py` | `interp.rs` |
| Kata, teks, potong halaman, tabel | `pdfplumber/page.py`, `utils/text.py`, `utils/geometry.py`, `utils/clustering.py`, `table.py` | `plumber.rs` |
| Blok per halaman: tabel di tempatnya, kolom, drop cap, teks rusak | `extract.py` (`_page_blocks` dan kawan-kawan), `reading_order.py` | `page.rs` + `reading_order.rs` yang sudah ada |

`extract_pdf` meminta blok semua halaman dari worker; halaman yang dijawab `null` (fitur yang belum ditiru persis, misalnya CMap CJK bawaan pdfminer, halaman berputar) dibaca pdfplumber seperti sekarang. `pdf_native.py`, `pdf.rs`, dan `pdfspaces.rs` (huruf dari pdfium) dicabut setelah pagar lulus.

**Enam aspek dan buktinya:** keamanan (PDF berbahaya: rekursi form dibatasi seperti pdfminer, batas kedalaman dan ukuran, panic per permintaan ditangkap worker; tes dengan PDF rusak), kualitas kode (fmt, clippy `-D warnings`, ruff, mypy), keandalan (tes pembanding Python lawan Rust per bagian, cadangan per halaman), performa (waktu korpus sebelum dan sesudah), maintainability (tiap file Rust menyebut file asal Python, README `rust/`), usability (isi Markdown sama, jadi tampilan tidak berubah).

**Risiko dan penangkal:** angka float harus sama sampai bit terakhir karena pdfplumber membandingkan posisi dengan `==` dan mengelompokkan dengan toleransi: rumus disalin dengan urutan operasi yang sama, `sum()` Python 3.12 (terkompensasi) ditiru, `round()` Python ditiru. Urutan stabil sort Python ditiru (sort stabil Rust). Perbedaan yang tidak bisa dihindari membuat halaman diserahkan ke Python, bukan ditebak.

**Urutan:** tabel data → tokenizer → font → interpreter (pagar: huruf dan garis sama dengan pdfminer pada korpus) → pdfplumber (pagar: kata, teks, tabel sama) → blok halaman (pagar: Markdown sama) → sambung ke `extract.py` → ukur → cabut jalur pdfium. **Mundur:** `PDF_RUST=off` kembali ke jalur Python penuh.

### Peta port fase 10 (mesin Studio)

Urutan modul, masing-masing dengan pagar sebelum lanjut:

1. **Dasar:** parse scene TSV (`load_scene`, `pct_decode`, `split_tabs`), ease dan bezier, track angka dan warna, matriks. Pagar: nilai track di 1.000 titik waktu sama dengan C.
2. **Geometri:** flatten quad/cubic/arc, parser path SVG, panjang dan trim poly, stroke, lingkaran, `sd_round_rect`. Pagar: titik poly sama (toleransi 1e-4).
3. **Rasterisasi:** `acc_line`/`acc_seg`/`fill_segs` (coverage anti-alias milik sendiri), mipmap dan `sample_level`, LUT `.cube`, `effect_pixel`, `color_ops`, transisi, wiggle. Pagar: still PNG tiap template (`addons/studio/templates`) sama per piksel dengan C, toleransi 1 tingkat.
4. **Teks:** outline glyph dari `ttf-parser` (pengganti `stb_truetype`, outline sama, rasterisasi tetap kode sendiri), `text_width`, `text_lines`, `text_shape`. Pagar: still berteks sama per piksel.
5. **Mode:** `info`, `blocks`, `patch` (`code_projects.py`), `still`, `frames`, `video` (pipa ffmpeg, video decoder, thread pool lewat rayon, batas memori). Pagar: video template sama frame demi frame dengan C, dan `render.js` tetap jadi rujukan matematika.
6. **Pindah:** `renderer.py` menjalankan binary Rust (sub-perintah `squidwings studio ...`), C tetap cadangan sampai semua pagar lulus di Linux dan Windows; setelah itu `sqengine.c`, `stb_*` dan pencarian compiler C (`ziglang`) dicabut.

Yang tetap program luar: `ffmpeg`, `yt-dlp`, Node (HyperFrames, Remotion). Semuanya sudah bukan Python. Mesin C Studio tinggal cadangan (lihat fase 10).

## Aturan selama pindah

- Satu fase satu commit atau beberapa; tiap commit lulus `bash scripts/check_all.sh` (termasuk `cargo fmt --check`, `cargo clippy -D warnings`, `cargo test`).
- Logika disalin, bukan dikarang ulang: tiap modul Rust menyebut file asalnya.
- Ukur sebelum dan sesudah. Bagian yang tidak menang di Rust tetap di tempatnya dan alasannya ditulis di sini.
- Keamanan tidak turun: permintaan dari luar komputer tetap dianggap jarak jauh.
- Storage: checkout di bawah 15 GB (`scripts/disk_budget.py`, dijalankan `check_all.sh`). Sisa disk sekitar 26 GB. Aplikasi membangun di folder sementara; `rust/target/` hanya terisi oleh build pengembang dan `check_all.sh` (sekitar 1,4 GB, git-ignored), dan `cargo clean` mengosongkannya.
