---
name: warna
description: Warna untuk semua karya - palet dari tujuan, color script antar-adegan, color grading video (Studio, LUT, ffmpeg), mewarnai ulang foto, warna cahaya adegan 3D, dan pengecekan kontras serta buta warna.
scope: contextual
triggers: warna, pewarnaan, mewarnai, warnai, warnai ulang, ganti warna, recolor, palet, palette, skema warna, color scheme, color, colour, color grading, colour grading, grading, grade, color correction, koreksi warna, lut, look film, look sinematik, tone warna, nuansa warna, mood warna, warna hangat, warna dingin, saturasi, saturation, white balance, temperatur warna, teal orange, skin tone, warna kulit, hitam putih, monokrom, monochrome, sepia, vintage, color script, gelap banget, terlalu gelap, terlalu terang, pucat, kusam
leads: studio, video-audio, motlab, animate, baca-gambar
tools: image_look
---
# Warna: putuskan dari tujuan, ukur, lalu lihat

Warna yang dipilih karena "kelihatan modern" berakhir sama seperti karya AI lainnya. Warna yang baik berangkat dari apa yang harus dirasakan dan dibaca orang, lalu dicek dengan angka dan mata.

## 1. Palet dari tujuan

* Mulai dari `style_pick(medium, subjek)`: paletnya sudah punya peran (latar, teks, aksen) dan lolos kontras. Pengguna menyebut warna merek atau contoh: pakai milik mereka.
* **Peran, bukan daftar warna:** satu warna dominan (sekitar 60%), satu pendukung (30%), satu aksen (10%) untuk satu hal terpenting per layar atau adegan. Dua aksen berarti tidak ada aksen.
* **Nilai (terang gelap) lebih penting daripada hue.** Ubah karya ke hitam putih di kepala: kalau fokusnya hilang, kontras terangnya kurang.
* Hindari jalan pintas yang terlihat otomatis: gradasi ungu ke biru, neon di navy gelap, teal-oranye di setiap adegan.

## 2. Color script (video dan cerita)

Tulis satu baris per bagian cerita sebelum membangun: warna dan suasana di awal, perubahan di titik balik, warna di akhir. Contoh: "masalah: biru kehijauan pucat, saturasi rendah; solusi: kuning hangat, kontras naik; penutup: warna merek penuh". Perubahan warna menandai perubahan cerita. Tanpa alasan cerita, warna tetap.

## 3. Grading video, urutannya selalu sama

1. **Koreksi dulu:** eksposur, white balance (putih benar-benar putih), kontras dasar. Semua klip disamakan sebelum diberi gaya.
2. **Baru gaya (look):** temperatur, saturasi, tint di bayangan dan sorotan, fade, vignette.
3. **Lindungi kulit:** warna kulit manusia jatuh di garis antara merah dan kuning. Kalau gaya membuatnya oranye, hijau, atau abu, kurangi kekuatan look.
4. **Satu look untuk satu video,** kecuali color script meminta perubahan.

**Di kanvas Studio** (`motion.json`): `"grade"` di dokumen untuk seluruh video, misalnya `{"preset": "Sinematik", "amount": 1, "contrast": 0.2, "saturation": -0.15, "temperature": 0.1, "fade": 0.1, "vignette": 0.45}`. Preset: Hangat, Dingin, Sinematik, Vintage, Senja, Cerah, Pastel, Pudar, Dramatis, Hitam putih, Noir. Per lapisan: `brightness`, `contrast`, `saturation`, `temperature` (-1 sampai 1), `hue` (derajat), `fade` di `props`, bisa dianimasikan lewat `keys`. LUT: `"lut": {"src": "assets/film.cube", "mix": 1}`.

**Di proyek HyperFrames:** setiap warna adalah variabel di `:root` (`--latar`, `--aksen`, ...) supaya pengguna bisa mengubahnya di Video kode. Untuk footage, `filter: saturate() contrast() sepia()` di CSS atau grading di file videonya.

**File video atau foto dengan ffmpeg** (lewat `execute_command`; filter ini tersedia: `eq`, `colorbalance`, `colortemperature`, `curves`, `vibrance`, `selectivecolor`, `colorlevels`, `lut3d`):

```bash
# koreksi dasar lalu sedikit hangat dan lebih kontras
ffmpeg -i in.mp4 -vf "eq=contrast=1.08:saturation=1.05:gamma=1.02,colortemperature=temperature=5600" -c:a copy out.mp4
# bayangan sedikit biru, sorotan sedikit hangat (look film)
ffmpeg -i in.mp4 -vf "colorbalance=bs=0.08:rh=0.05:bh=-0.05" -c:a copy out.mp4
# pakai LUT .cube
ffmpeg -i in.mp4 -vf "lut3d=film.cube" -c:a copy out.mp4
```

Render ulang lewat render hub kalau videonya panjang (aturan proyek); untuk mencoba, grading satu frame dulu: `ffmpeg -ss 5 -i in.mp4 -frames:v 1 -vf "..." cek.png`, lihat, baru seluruh video.

## 4. Mewarnai ulang foto

* Seluruh suasana (lebih hangat, lebih cerah, hitam putih): filter ffmpeg di atas pada gambar, atau Pillow (`ImageEnhance`, kurva per kanal).
* Satu warna benda saja (baju merah jadi biru): ffmpeg `selectivecolor`, atau Pillow/numpy dengan mask berdasarkan hue di ruang HSV, lalu geser hue hanya di mask itu dengan tepi yang dihaluskan. Jangan ubah warna kulit di sekitarnya.
* Simpan hasil sebagai file baru, tunjukkan sebelum dan sesudah berdampingan.

## 5. Warna di adegan 3D

* Warna cahaya membawa suasana lebih kuat daripada warna benda: key hangat dan fill dingin untuk kedalaman, satu sumber hangat di adegan malam.
* Benda putih jangan `#FFFFFF` murni dan hitam jangan `#000000` murni; sorotan butuh ruang. Pakai tone mapping ACES (panduan `adegan-3d`).

## 6. Ukur dan lihat

* Teks di atas latar: `contrast_check(fg, bg)`, minimal 4,5:1 (3:1 untuk teks besar). Teks di atas foto atau video: beri bayangan, pelat, atau gelapkan latar di belakangnya.
* Buta warna: jangan membedakan dua hal hanya dengan merah dan hijau; tambahkan label, bentuk, atau beda terang.
* Lihat hasilnya dengan angka: `image_look(path)` untuk gambar, `image_look(path, at=[...])` untuk video, atau `studio_still` (setiap frame diukur). Hasilnya: palet dengan hex dan letaknya, terang, kontras, saturasi, hangat atau dingin, dan kontras setiap teks. Bandingkan dengan color script: warna utama tiap adegan sesuai rencana, aksen ada di titik perhatian, teks `terbaca`. Sebutkan apa yang sudah diukur.
* Keluhan "gelap banget" atau "pucat": ukur dulu (`ffmpeg -i in.mp4 -vf signalstats,metadata=print:key=lavfi.signalstats.YAVG -f null -` mencetak rata-rata terang `YAVG` per frame, 0 sampai 255; di bawah sekitar 60 berarti gelap), koreksi eksposur, baru sentuh gaya.
