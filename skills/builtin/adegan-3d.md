---
name: adegan-3d
description: Adegan 3D yang enak dilihat - memilih jalur (objek Forma, adegan three.js untuk video, game, layer 3D Studio), menata objek, cahaya, kamera, material, dan render, lalu melihat hasilnya sendiri. Memimpin panduan Forma dan warna untuk pekerjaan 3D; game 3D tetap dipimpin kit game-3d.
scope: contextual
triggers: 3d, tiga dimensi, 3 dimensi, adegan 3d, scene 3d, 3d scene, render 3d, rendering 3d, render adegan, model 3d, objek 3d, benda 3d, animasi 3d, video 3d, logo 3d, teks 3d, tulisan 3d, huruf 3d, produk 3d, mockup 3d, three.js, threejs, webgl, glb, gltf, pencahayaan, lighting, cahaya studio, three point lighting, material, tekstur, texture, pbr, hdri, kamera orbit, orbit, low poly, isometrik, isometric, diorama
leads: forma, motlab-assets, warna, gerak, baca-gambar
tools: image_look, model_3d
---
# Adegan 3D: objek, cahaya, kamera, lalu lihat

3D yang terlihat murahan hampir selalu gagal di tiga tempat: cahaya rata dari depan, kamera diam lurus di tengah, dan material plastik abu-abu. Perbaiki ketiganya dan objek sederhana pun terlihat mahal.

## 1. Pilih jalur dulu

| Hasil yang diminta | Jalur |
|---|---|
| Benda: produk, perabot, komponen, aset game, file cetak 3D | `model_3d` (Forma): satu skrip, keluar pratinjau 4 sisi dan `.glb`, `.stl`, `.3mf`, `.obj`, atau `.step`. Bahasa skripnya: `model_3d_spec`. Panduan `forma` |
| Video dengan adegan 3D (logo berputar, judul 3D, dunia, kamera terbang) | three.js di dalam proyek HyperFrames (Studio > Video kode), objek dari Forma (`.glb`) bila perlu |
| Kartu atau teks yang miring, membalik, punya kedalaman | Layer 3D kanvas Studio: `rotateX`, `rotateY`, `z`, dan `perspective` di dokumen. Panduan `studio` |
| Game yang bisa dimainkan | Panduan `game-3d` (kerangka three.js siap pakai) |
| Satu gambar diam dari adegan 3D | Render adegan three.js atau pratinjau Forma, lalu ambil satu frame |

Kalau `forma` belum terpasang, alatnya menjawab `program_install(name='forma')`. Jalankan, jangan pura-pura sudah membuat model.

## 2. Tata adegan

* **Skala nyata.** Tentukan satuan (meter) dan ukuran benda sebenarnya. Kursi sekitar 0,45 m tinggi dudukan; kamera dan cahaya mengikuti skala itu.
* **Lantai dan latar.** Benda yang melayang di ruang hitam terlihat seperti tes. Beri lantai yang menerima bayangan, atau latar gradasi halus dari palet.
* **Satu titik fokus.** Objek utama paling terang dan paling tajam; sisanya mendukung.

## 3. Cahaya (bagian terpenting)

* **Tiga titik:** key light dari samping atas sekitar 45 derajat (paling terang, memberi bentuk), fill dari sisi lain sekitar sepertiga kekuatannya (melunakkan bayangan), rim dari belakang (memisahkan objek dari latar). Ditambah `HemisphereLight` lemah untuk langit dan pantulan tanah.
* **Warna cahaya bercerita:** key hangat dengan fill atau rim dingin memberi kedalaman. Sore: key oranye rendah, bayangan panjang kebiruan. Malam: key biru pucat, satu sumber hangat (lampu, layar). Pilih bersama panduan `warna`.
* **Bayangan wajib** untuk benda di atas lantai. Bayangan lembut (`PCFSoftShadowMap`) untuk produk, tegas untuk siang terik.
* **Kabut tipis** (`Fog` atau kabut di shader) memberi jarak pada adegan luas.

## 4. Kamera

* **Lensa:** sudut pandang (fov) 30 sampai 40 derajat untuk produk (tidak cembung), 50 sampai 60 untuk ruang dan dunia. fov besar di dekat objek membuat bentuk melengkung.
* **Posisi:** sedikit di atas objek dan tidak lurus di depannya (tiga perempat). Lurus di depan membuat objek rata.
* **Gerak:** orbit pelan untuk pamer objek, dolly in untuk membangun perhatian, terbang lewat untuk dunia. Selalu dengan easing, tidak linear. Gerak kamera mengikuti shot list sutradara kalau ini video.

## 5. Material

* PBR (`MeshStandardMaterial` atau `MeshPhysicalMaterial`): atur `roughness` dan `metalness` sesuai benda nyata. Kayu kasar sekitar 0,8; plastik mengilap 0,3; logam metalness 1, roughness 0,2 sampai 0,4.
* Pantulan butuh sesuatu untuk dipantulkan: environment map (`RoomEnvironment` dengan `PMREMGenerator`, atau HDRI).
* Variasi kecil (tekstur, noise di roughness) menghilangkan kesan plastik.

## 6. Render yang benar (three.js)

* `renderer.outputColorSpace = THREE.SRGBColorSpace`, tekstur warna diberi `colorSpace = THREE.SRGBColorSpace`, data (normal, roughness) tidak.
* `renderer.toneMapping = THREE.ACESFilmicToneMapping`, `toneMappingExposure` sekitar 1. Tanpa tone mapping, sorotan terang terpotong jadi putih rata.
* Bloom (`UnrealBloomPass`) hanya untuk sumber yang memang bercahaya (api, lampu, layar), bukan seluruh adegan.

## 7. 3D di video HyperFrames (cara video Letusan Toba)

* Bundel three.js dengan esbuild ke `assets/js/scene.js`; halaman memuatnya biasa.
* Gambar frame hanya dari waktu: satu fungsi `render(t)` yang menggambar seluruh frame untuk detik `t`, tanpa `requestAnimationFrame` dan tanpa angka acak yang berubah tiap pemutaran (pakai seed). Dengarkan `hf-seek` (`event.detail.time`) dan daftarkan kesiapan di `window.__hf.buildReady`.
* `preserveDrawingBuffer: true` di renderer supaya frame bisa diambil.
* Teks dan detik dibaca dari halaman (id di `index.html`) supaya pengguna tetap bisa mengedit di Video kode.
* Adegan berat: render 3D sebagai klip terpisah (latar dan judul), lalu susun di Studio.

## 8. Lihat hasilmu sebelum menjawab

* Forma: baca temuan `--critique` dari `model_3d` dan `preview_look` (warna pratinjau 4 sisinya; abu-abu semua berarti material belum diberi). Perbaiki bagian yang tidak sehat (tidak tertutup, tipis, melayang).
* Video: `image_look(path, at=[...])` pada render, atau `studio_still`, di detik penting. Cek dari angkanya: titik perhatian jatuh di objek (bukan di latar), terang tidak di bawah 30, putih pecah tidak lebih dari 2%, objek tidak terpotong bingkai, judul `terbaca` dan tidak terlalu dekat tepi. Gerak kamera ada di panduan `gerak`.
* Sebutkan apa yang sudah dilihat dan apa yang belum.
