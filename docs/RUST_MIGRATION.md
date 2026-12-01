# Pembagian bahasa: Rust, Python, Go

Keputusan pemilik (2026-12-01, menggantikan rencana Go 2026-11-29):

| Bahasa | Mengerjakan | Contoh |
|---|---|---|
| **Rust** | semua logika berat | baca Excel/Word/PowerPoint, cari teks di file, ekstrak halaman web; berikutnya PDF |
| **Python** | logika machine learning | OCR (RapidOCR + OpenVINO), whisper, model candle trading (torch), router dan klien model AI, agent loop |
| **Go** | web | gateway (`go/`): file halaman dengan gzip, rute, WebSocket, tunnel; rute web berikutnya pindah ke Go mengikuti `docs/GO_MIGRATION.md` |

Rust tidak memakai garbage collector dan hasilnya satu binary kecil (worker: 2 MB). Python menyalakan worker Rust sebagai proses anak (stdin/stdout, tanpa port), jadi aplikasi tetap satu kali jalan.

## Yang diukur dulu, supaya tenaga dipakai di tempat yang benar

Diukur 2026-12-01 di laptop ini (Intel Core 5 120U: 2 P-core + 8 E-core, 12 thread, 13 GB RAM).

| Pekerjaan | Python | Ke mana waktunya |
|---|---|---|
| Workbook 3 sheet, 60.000 baris (4 MB) | 34,7 s | MarkItDown: pandas, lalu HTML, lalu markdownify. Python murni |
| Presentasi 80 slide, 20 gambar | 0,4 s baca, 31,6 s OCR | OCR: 97% di dalam ONNX Runtime (C++), 2% kode Python |
| Dokumen Word 400 bab + tabel 200 baris | 1,1 s | mammoth, lalu markdownify |

Kesimpulannya, tidak semua bagian menang kalau ditulis ulang:

- **Pembaca dokumen** menang besar di Rust, karena waktunya habis di kode Python.
- **OCR** tidak menang dengan menulis ulang ke Rust atau C: modelnya sudah jalan di C++. Yang menang adalah mesin inferensi yang lebih cocok dengan CPU Intel (OpenVINO), dengan file model yang sama.
- **Mesin luar** (`ffmpeg`, `yt-dlp`, `faster-whisper`, Node untuk HyperFrames dan Remotion, mesin C Studio, model candle trading) tetap program luar yang dipanggil, seperti sekarang.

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

## Fase berikutnya: logika berat yang masih di Python

Diukur dulu, dipindah hanya kalau Rust menang, dengan tes pembanding dan jalur Python sebagai cadangan.

| Fase | Isi | Ukuran sekarang |
|---|---|---|
| 3b | Tata letak PDF (menyusun baris, kata, tabel, urutan kolom) dari pdfplumber dan `reading_order.py` ke Rust | sisa 13 ms per halaman; perlu halaman uji sastra sebagai pagar karena akurasinya disetel di sana |
| 4 | Peringkat skill/tool dan ingatan antar-chat (BM25 di `relevance.py`, `chat_recall`) | belum diukur |
| 5 | Pemeriksaan ZIP upload (`file_scan.py`) dan rantai audit | belum diukur |

Tetap di Python (machine learning): OCR, whisper, TTS, model trading, klien dan router model. Tetap program luar: `ffmpeg`, `yt-dlp`, Node (HyperFrames, Remotion), mesin C Studio.

Yang masih bisa dipercepat di OCR: foto tanpa teks masih dibaca ulang 4 kali (sekitar 2 s per foto) karena aturan yang sama menyelamatkan scan buram; memisahkan foto dari scan perlu diuji dulu di halaman-halaman sulit. Lalu driver iGPU Intel (`intel-opencl-icd`, perlu sudo) supaya OpenVINO memakai GPU, dan membaca beberapa gambar sekaligus (mode throughput OpenVINO: 12 gambar 2,3 s, dibanding 3,2 s satu per satu).

## Aturan selama pindah

- Satu fase satu commit atau beberapa; tiap commit lulus `bash scripts/check_all.sh` (termasuk `cargo fmt --check`, `cargo clippy -D warnings`, `cargo test`).
- Logika disalin, bukan dikarang ulang: tiap modul Rust menyebut file asalnya.
- Ukur sebelum dan sesudah. Bagian yang tidak menang di Rust tetap di tempatnya dan alasannya ditulis di sini.
- Keamanan tidak turun: permintaan dari luar komputer tetap dianggap jarak jauh.
- Storage: sisa disk sekitar 26 GB. Folder build `rust/target/` sekitar 130 MB (git-ignored); `cargo clean` mengosongkannya.
