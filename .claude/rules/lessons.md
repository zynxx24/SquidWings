<!-- prompt: Lessons: TTS reads every word of its prompt, so style direction goes in Director's notes; check each voice line with whisper; long jobs run in the background; quote laws from the official text. -->
# Pelajaran dari proyek sebelumnya

## Video "Hikayat Antrean" (2026-11-27)

- **Narasi ditulis setelah video jadi, jadi isinya beda dengan teks di layar.** Sejak itu berlaku aturan `video-script-first.md`.
- **Model TTS membacakan semua teks prompt**, termasuk instruksi gaya ("bacakan dengan hangat ..."). Arahan gaya harus di bagian `## Director's notes`, di atas `## Transcript:`. Itu format AI Studio yang dipakai `brain/utils/gemini_tts.py`.
- **Model TTS kadang mengucapkan satu baris dua kali.** Setiap baris dicek dengan whisper sebelum dicampur.
- **Kuota gratis Gemini TTS dihitung per key dan per model** (sekitar 10 permintaan per hari). Pakai router di `gemini_tts.py` dengan beberapa key. Jangan menunggu `retryDelay` harian (bisa belasan jam).
- **Lyria (musik Gemini) tertutup di paket gratis** (limit 0). Katalog musik HeyGen perlu login. Rencanakan sumber musik sejak awal: lagu milik pengguna, katalog, atau sintesis lokal.
- **Jeda antar-kalimat terasa kosong tanpa backsound.** Video bernarasi direncanakan dengan musik yang mengecil (ducking) saat narasi bicara.
- **Pekerjaan panjang (render, batch TTS) dijalankan di background.** Jangan memblokir sesi dengan loop menunggu.
- **Konten hukum:** kutip pasal dari teks resmi (JDIH, peraturan.go.id), tulis apa adanya, dan beri tanda `[...]` untuk bagian yang dipotong.

## Video "Sejarah Selat Bali" (2026-12-03)

- **Arahan gaya tetap bisa ikut dibacakan Gemini TTS**, walaupun sudah di bagian `## Director's notes`: sekitar sepertiga percobaan, baik arahan berbahasa Indonesia maupun Inggris. Untuk narasi per baris, kirim tanpa arahan dan pilih gaya lewat suara. Cek whisper per baris wajib: arahan yang terbaca membuat hasilnya 3 sampai 5 kali lebih panjang dari naskah.
- **Bandingkan hasil whisper per huruf, bukan per kata.** Whisper memecah kata ("prasejarah" jadi "perah sejarah"), jadi pembanding per kata menolak baris yang sebenarnya benar.
- **Narasi Gemini lebih lambat dari 2,5 kata per detik** untuk kalimat berangka dan nama tempat (sekitar 1,6 sampai 2,2). Ukur klip yang jadi, lalu lebarkan rentang adegan di naskah.
- **Data elevasi Mapzen (terrarium) tidak punya dasar laut di perairan Indonesia** (laut = 0 m). Kedalaman diambil dari GEBCO 2020 lewat Open Topo Data (100 titik per permintaan, satu per detik), lalu digabung dengan daratan SRTM.
