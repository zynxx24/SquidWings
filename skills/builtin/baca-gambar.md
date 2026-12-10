---
name: baca-gambar
description: Membaca gambar, foto, screenshot, poster, frame video, dan hasil render - warna apa di mana, tulisan apa di mana, kontras, ruang kosong, titik perhatian - lewat image_look, lalu memakai angkanya untuk memperbaiki karya atau menjawab pengguna dengan jujur.
scope: contextual
triggers: lihat gambar, liat gambar, baca gambar, isi gambar, gambar ini, foto ini, screenshot ini, ss ini, tangkapan layar, poster ini, thumbnail ini, cek gambar, cek foto, cek frame, cek render, cek hasil render, hasil render, posisi teks, letak teks, posisi tulisan, letak tulisan, tulisan di gambar, teks di gambar, teks di foto, baca tulisan, ocr, warna di gambar, warna apa, posisi warna, tata letak, layout gambar, komposisi gambar, kontras teks, teks terbaca, teks kepotong, safe area, frame video
tools: image_look
leads: studio
---
# Baca gambar: ukur dulu, baru bicara

Hasil tool selalu berupa teks, dan banyak model tidak menerima gambar. Jadi render, still, pratinjau 3D, dan foto yang kamu buat tidak terlihat olehmu kecuali diukur. `image_look` mengukurnya di Rust dan menjawab dengan kata dan angka. Model yang bisa melihat gambar juga menerima gambarnya langsung setelah hasil tool.

## 1. Kapan dipanggil

* Sebelum menyerahkan poster, slide, thumbnail, frame video, atau render 3D: `image_look(path)`.
* Video: `image_look(path="renders/x.mp4", at=[0.5, 3, 7.5])`, di detik saat teks muncul dan saat gerak selesai. `video_render` sudah mengukur awal, tengah, dan akhir; `studio_still` mengukur setiap detik yang diminta.
* Pengguna mengirim foto atau screenshot dan bertanya isinya, letak tulisannya, atau warnanya.
* Cuma butuh warna dan tempat (tanpa tulisan): `text=false`, lebih cepat.

## 2. Cara membaca hasilnya

* **Bidang dibagi sembilan:** kiri atas, tengah atas, kanan atas, kiri tengah, tengah, kanan tengah, kiri bawah, tengah bawah, kanan bawah.
* **Palet:** huruf A, B, C dan seterusnya, dengan hex, nama, bagian gambar (%), dan bagian bidang yang ditutupnya. Huruf yang sama dipakai di sketsa.
* **Teks:** per baris ada isi, kotak dalam persen (x0-x1, y0-y1) dan piksel (`box_px` = x, y, lebar, tinggi), tinggi huruf terhadap gambar, warna tinta dan latar, kontras WCAG, `readable`, dan `near_edge`.
* **Titik perhatian:** bagian yang paling beda dari sekitarnya, yaitu yang akan dilihat mata pertama kali.
* **Ruang kosong:** bagian polos tanpa teks, tempat aman untuk judul atau caption.
* **Sketsa:** gambar dari huruf palet, `#` untuk teks. Satu karakter mewakili satu sel, dan sel dua kali lebih tinggi dari lebarnya, jadi bentuk gambarnya tetap.

## 3. Memperbaiki dari angkanya

| Temuan | Perbaikan |
|---|---|
| `KURANG KONTRAS` | Ganti warna teks ke ujung terang atau gelap lawan latarnya, beri pelat atau bayangan, atau gelapkan latar di belakangnya. Target 4,5:1 (3:1 untuk teks besar). |
| `terlalu dekat tepi` | Geser ke dalam. Untuk 9:16, jauhkan teks penting dari 15% atas dan 20% bawah. |
| Teks yang direncanakan tidak muncul | Tertutup layer lain, keluar bingkai, belum tampil di detik itu, atau terlalu kecil. Cek urutan layer dan waktunya. |
| Titik perhatian bukan subjeknya | Kurangi kontras atau warna jenuh di tempat lain, atau beri subjek warna aksen. |
| Hampir semua bagian "ramai" | Tidak ada tempat untuk mata beristirahat. Sederhanakan latar atau beri ruang kosong. |
| Terang di bawah 30, atau "putih pecah" lebih dari 2% | Koreksi eksposur dulu (panduan `warna`), baru gaya. |

Posisi untuk Studio diambil dari `box_px`: titik tengah layer = x + lebar/2, y + tinggi/2. Ukur lagi setelah mengubah.

## 4. Jujur soal batasnya

* `image_look` mengukur piksel. Ia tidak mengenali benda, wajah, merek, atau orang. "Bentuk oranye bulat di kanan atas" bisa matahari, bisa logo. Kalau isinya penting, tanya pengguna atau pakai model yang bisa melihat gambar. Jangan mengarang isinya.
* OCR-nya bacaan lengkap: teks kecil dibaca di ukuran dua kali, dan baris yang ragu atau sangat pendek dibaca ulang dari potongannya sendiri yang diperbesar. Tulisan melengkung, miring tajam, atau tertutup benda lain tetap bisa salah; kalau satu kata penting, sebut ragunya. Untuk dokumen panjang, pakai teks unggahan atau `read_file`.
* Sebut apa yang sudah diukur dan apa yang belum ("frame detik 0,5 dan 3 sudah dicek, sisanya belum").
