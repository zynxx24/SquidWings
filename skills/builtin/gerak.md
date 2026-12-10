---
name: gerak
description: Gerak yang terasa diputuskan - timing, easing, masuk dan keluar, stagger, transisi, gerak kamera 2D dan 3D, tipografi kinetik - di Studio (keyframe motion.json), HyperFrames (GSAP), Remotion, dan three.js, lalu dicek frame demi frame.
scope: contextual
triggers: gerak, gerakan, animasikan, animasiin, dianimasikan, animasi masuk, animasi keluar, animasi teks, teks bergerak, teks muncul, tulisan bergerak, tipografi kinetik, kinetic typography, keyframe, key frame, easing, ease in, ease out, motion, motion design, transisi, transition, slide in, fade in, fade out, zoom in, zoom out, pan, panning, parallax, dolly, kamera gerak, kamera bergerak, bounce, mantul, memantul, pop up, stagger, timing animasi, gerakannya kaku, terlalu cepat, terlalu lambat, motion blur, speed ramp, jedag jedug
tools: image_look
leads: studio, animate, motlab, gsap-core, gsap-timeline, remotion-best-practices, remotion-elements, baca-gambar
---
# Gerak: setiap gerakan punya alasan, awal, dan akhir yang jelas

Gerak ala AI: semua elemen masuk bersamaan dengan fade dan zoom yang sama, melayang tanpa henti, lalu dipotong sebelum terbaca. Gerak yang baik mengarahkan mata ke satu hal pada satu waktu, lalu diam supaya hal itu terbaca.

## 1. Putuskan dulu, per elemen

Tulis satu baris per elemen sebelum membuat keyframe: apa, masuk di detik berapa, dari mana, berapa lama, ease apa, kapan diam, dan kapan keluar. Detik diambil dari naskah (aturan video-script), bukan ditebak di timeline.

## 2. Timing

| Gerak | Durasi |
|---|---|
| Umpan balik kecil (tombol, ikon) | 0,15-0,3 dtk |
| Elemen masuk | 0,4-0,8 dtk |
| Elemen keluar | 60-70% dari durasi masuknya |
| Transisi antar-adegan | 0,3-0,6 dtk |
| Gerak kamera (dolly, pan, orbit) | 2-6 dtk, sepanjang shot |
| Tahan sebelum keluar | minimal 1 dtk, teks sekitar 3 kata per detik |

* **Stagger:** elemen sejenis masuk bergantian 0,08-0,15 dtk, jangan bersamaan.
* **Ritme:** ganti adegan di ketukan musik (120 BPM = 0,5 dtk per ketukan).
* Gerak yang lebih jauh atau benda yang lebih besar butuh waktu sedikit lebih lama.

## 3. Easing

| Maksud | Studio (`ease`) | GSAP (HyperFrames) | CSS |
|---|---|---|---|
| Masuk, mendarat lembut | `out` | `power2.out` / `expo.out` | `cubic-bezier(0.2,0.8,0.2,1)` |
| Keluar, mempercepat pergi | `in` | `power2.in` | `cubic-bezier(0.4,0,1,1)` |
| Pindah tempat di layar | `inOut` | `power2.inOut` | `cubic-bezier(0.65,0,0.35,1)` |
| Pop yang sedikit melewati | `outBack` | `back.out(1.7)` | `cubic-bezier(0.34,1.56,0.64,1)` |
| Ancang-ancang | `inBack` | `back.in(1.7)` | |
| Jatuh memantul | `outBounce` | `bounce.out` | |
| Jalur dengan banyak titik | `smooth` | MotionPathPlugin | |
| Potong keras, tanpa transisi | `hold` | `steps(1)` | `steps(1)` |

`linear` hanya untuk putaran terus-menerus atau gerak mekanis; pada elemen yang masuk ia terasa kaku. `outElastic` hanya untuk benda yang memang kenyal, tidak untuk teks.

## 4. Prinsip yang paling terasa

* **Satu fokus:** pada satu saat, hanya satu hal yang bergerak besar. Yang lain diam atau bergerak kecil.
* **Ancang-ancang dan susulan:** gerak besar diawali tarikan kecil berlawanan (`inBack`), dan bagian yang menempel (bayangan, garis bawah) berhenti sedikit setelah benda utamanya.
* **Melengkung:** benda hidup bergerak dalam busur. Gerak lurus hanya untuk UI dan mesin.
* **Lewati sedikit:** overshoot pop maksimal sekitar 10% ukuran akhir.
* **Kabur gerak:** di Studio `"motionBlur": {"samples": 8, "shutter": 180}` untuk slide, whip, dan putaran cepat. Tidak untuk teks yang sedang dibaca.
* **Parallax:** latar belakang bergerak 0,2-0,5 kali kecepatan latar depan untuk kesan dalam.

## 5. Kamera

* **Dolly in** 5-10% sepanjang shot untuk membangun perhatian. **Pan** atau **tilt** untuk mengungkap. **Orbit** untuk memamerkan objek 3D. **Whip** hanya untuk transisi.
* Di Studio tidak ada objek kamera dan tidak ada grup layer: beri semua layer adegan keyframe yang sama (`scale` naik pelan untuk dolly, `x`/`y` untuk pan), atau pakai 3D dengan `rotateX`, `rotateY`, `z`, dan `perspective` 1000-2000.
* three.js (panduan `adegan-3d`): posisi kamera dihitung dari waktu di `render(t)` dengan fungsi ease yang sama, misalnya `const k = t * t * (3 - 2 * t)` untuk inOut. Jangan memakai `requestAnimationFrame` atau `Date.now()`, karena render frame demi frame harus sama setiap kali.
* Kamera tidak boleh menembus objek, dan horizon tidak miring kecuali disengaja.

## 6. Tipografi kinetik dan jedag-jedug

* Satu kata atau frasa per ketukan. Kata kunci lebih besar atau berwarna aksen, dan masuk dengan `outBack`.
* Teks yang harus dibaca tidak goyang (`wiggle`) dan tidak berputar. Goyang hanya untuk logo atau kesan kamera genggam.
* Teks tetap di area aman: untuk 9:16, jauh dari 15% atas dan 20% bawah.

## 7. Periksa gerakmu

* `studio_check` untuk layer yang keluar bingkai atau teks terpotong.
* `studio_still(name, times=[...])` di detik akhir setiap gerak masuk (saat elemen sudah diam). Setiap frame diukur: teks di mana, kontrasnya, dan apakah terlalu dekat tepi.
* Video kode atau Remotion: render, lalu `image_look(path, at=[...])` di detik yang sama.
* Bandingkan dengan rencana di langkah 1: elemen di tempat yang direncanakan, terbaca, dan tidak ada dua gerak besar bersamaan. Sebut detik mana saja yang sudah dicek.
