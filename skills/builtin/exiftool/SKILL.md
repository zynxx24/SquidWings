---
name: exiftool
description: Baca, hapus, dan perbaiki metadata foto, video, PDF, dan dokumen Office dengan ExifTool - lokasi GPS dan kamera dari foto, bersihkan metadata sebelum dibagikan, geser tanggal yang salah, ganti nama dan susun file per tanggal, ekspor metadata ke CSV atau JSON.
triggers: exiftool, exif, metadata, meta data, metadata foto, data foto, info foto, lokasi foto, gps foto, koordinat foto, foto diambil di mana, kapan foto diambil, kamera apa, hapus metadata, bersihkan metadata, hapus lokasi foto, hapus gps, strip metadata, privasi foto, tanggal foto salah, ubah tanggal foto, geser tanggal, rename foto, ganti nama foto per tanggal, susun foto per tanggal, metadata pdf, penulis pdf, author dokumen, metadata video
scope: contextual
context: foto, gambar, image, jpg, jpeg, png, heic, raw, video, mp4, mov, pdf, docx, metadata, exif, gps, lokasi, tanggal, kamera, privasi, osint
tasks: code, activity
tools: execute_command, terminal_run, read_file, file_search, load_skill
---
# ExifTool: metadata file

ExifTool membaca dan menulis metadata hampir semua jenis file: foto (JPG, HEIC, PNG, RAW), video (MP4, MOV),
PDF, dan dokumen Office. Satu program, perintahnya sama di Windows, Linux, dan macOS.

## Pasang dulu

Cek: `exiftool -ver`. Kalau belum ada:

| OS | Perintah |
|---|---|
| Linux (Debian, Ubuntu) | `sudo apt install libimage-exiftool-perl` |
| Fedora | `sudo dnf install perl-Image-ExifTool` |
| macOS | `brew install exiftool` |
| Windows | `winget install OliverBetz.ExifTool` |

Perintah `sudo` butuh persetujuan pengguna; minta dia menjalankannya kalau perlu kata sandi.

## Aturan aman

- **Kerjakan salinan atau biarkan cadangan.** Tanpa `-overwrite_original`, ExifTool menyimpan file asli sebagai
  `nama.jpg_original`. Pakai `-overwrite_original` hanya kalau pengguna sudah setuju file aslinya diganti.
- **Baca ulang setelah menulis** dan tunjukkan buktinya ke pengguna (perintah baca di bawah).
- Folder berisi banyak file: coba dulu di satu file, baru jalankan untuk semua.
- Di Windows `cmd`, pakai tanda kutip ganda `"..."`; di Linux dan macOS, kutip tunggal `'...'` aman untuk `<` dan `%`.

## Membaca

```bash
exiftool foto.jpg                          # semua tag, nama yang mudah dibaca
exiftool -G1 -a -s foto.jpg                # dengan grup, tag ganda, dan nama tag asli (dipakai untuk menulis)
exiftool -DateTimeOriginal -Make -Model -LensModel -GPSPosition foto.jpg
exiftool -j foto.jpg                       # JSON, untuk diolah lebih lanjut
exiftool -csv -r -ext jpg folder/ > metadata.csv   # satu baris per file, semua subfolder
```

**Lokasi foto:** `exiftool -n -GPSLatitude -GPSLongitude foto.jpg` memberi derajat desimal bertanda (selatan dan barat
negatif). Peta: `https://www.openstreetmap.org/?mlat=<lat>&mlon=<lon>#map=17/<lat>/<lon>`. Tidak ada tag GPS berarti
kamera tidak menyimpannya atau sudah dihapus. Banyak aplikasi chat dan media sosial menghapusnya saat mengunggah.

Video: `exiftool -api QuickTimeUTC -CreateDate -GPSCoordinates video.mp4` (waktu video disimpan dalam UTC).

Dokumen: `exiftool dokumen.pdf` atau `laporan.docx` menunjukkan `Author`, `Creator`, `Producer`, `CreateDate`,
`ModifyDate`, dan untuk Office juga `LastModifiedBy` dan `Company`.

## Menghapus metadata sebelum dibagikan

```bash
exiftool -all= -tagsfromfile @ -Orientation foto.jpg      # semua dibuang, arah putar foto tetap
exiftool -gps:all= -xmp:geotag= foto.jpg                  # hanya lokasi
exiftool -all= -r -ext jpg -ext heic folder/              # satu folder, semua subfolder
```

PDF: `exiftool -all:all= dokumen.pdf` hanya menambah pembaruan di akhir file, jadi metadata lama masih bisa dipulihkan.
Tulis ulang filenya sesudahnya: `qpdf --linearize dokumen.pdf bersih.pdf`. Cek hasilnya dengan `exiftool bersih.pdf`.

## Memperbaiki tanggal

```bash
exiftool "-AllDates+=0:0:0 1:0:0" folder/        # semua tanggal maju 1 jam (jam kamera salah)
exiftool "-AllDates-=0:0:1 0:0:0" foto.jpg       # mundur 1 hari
exiftool "-AllDates=2026:12:04 08:30:00" foto.jpg
exiftool "-AllDates<filename" IMG_20261204_083000.jpg   # tanggal dari nama file
```

`AllDates` mengubah `DateTimeOriginal`, `CreateDate`, dan `ModifyDate` sekaligus.

## Ganti nama dan susun per tanggal

```bash
exiftool -d "%Y-%m-%d_%H%M%S%%-c.%%e" "-FileName<DateTimeOriginal" folder/   # 2026-12-04_083000.jpg
exiftool -d "%Y/%m" "-Directory<DateTimeOriginal" folder/                     # pindah ke 2026/12/
```

`%%-c` menambah nomor kalau dua foto punya detik yang sama, jadi tidak ada yang tertimpa. Coba dulu dengan
`-testname` di tempat `-FileName` untuk melihat nama barunya tanpa mengubah apa pun.

## Memilih file

- `-r`: semua subfolder; `-ext jpg`: hanya ekstensi itu (bisa diulang).
- `-if '$Model =~ /iPhone/'`: hanya file yang memenuhi syarat.
- `-if 'not $GPSLatitude'`: file tanpa lokasi.

## Saat menjawab

Sebutkan perintah yang dijalankan dan tunjukkan hasilnya (tag sebelum dan sesudah). Untuk lokasi, beri koordinat dan
link peta, dan ingatkan bahwa metadata bisa diubah orang, jadi bukan bukti mutlak.
