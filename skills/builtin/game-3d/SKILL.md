---
name: game-3d
description: Game 3D di browser yang langsung bisa dimainkan - kerangka three.js lengkap (kontrol keyboard dan sentuh, kamera ikut, skor, nyawa, waktu, mulai, jeda, menang dan kalah) dengan aset 3D buatan Forma, tinggal diubah aturannya.
triggers: game-3d, game 3d, 3d game, game three.js, game threejs, threejs game, three.js game, game browser 3d, game web 3d, bikin game 3d, buat game 3d, game 3 dimensi
scope: contextual
tasks: code, activity
tools: load_skill, model_3d, model_3d_spec, file_write, file_patch, read_file, execute_command, terminal_run, preview_url, share_file
---
# Game 3D di browser

Kit ini berisi satu game kecil yang sudah lengkap dan teruji: `templates/game.html` (three.js) dan `templates/assets.forma` (aset 3D). Ubah game itu sesuai permintaan, jangan mulai dari halaman kosong. Kerangkanya sudah menangani loop 60 langkah per detik, keyboard (panah, WASD, P, Esc, R, Enter), stik sentuh di HP, kamera yang mengikuti pemain, layar mulai, jeda, menang, kalah, dan main lagi.

## Langkah

1. **Pasang kit ke chat ini:** `load_skill(name="game-3d", install_files=true)`. Hasilnya `installed_at`, di bawah ditulis `$KIT`.
2. **Salin ke folder game:** `$KIT/templates/game.html` jadi `<folder>/index.html`, dan baca `$KIT/templates/assets.forma`.
3. **Buat asetnya** dengan `model_3d(script=<isi assets.forma yang sudah diubah>, name="<folder>/models/assets")`. Setiap part bernama jadi satu objek di game: `player`, `gem`, `rock`. Nama part harus tetap sama dengan yang dicari `game.html`, atau ubah nama di keduanya. Kalau Forma belum terpasang, game tetap jalan dengan bentuk sederhana.
4. **Ubah game-nya** di dua tempat saja:
   - `CONFIG`: ukuran arena, jumlah kristal, nyawa, waktu, kecepatan, warna, dan semua teks layar (bahasa pengguna);
   - tiga fungsi aturan: `collect` (menyentuh kristal), `hit` (tertabrak batu), dan `finished` (cek tiap langkah, misalnya waktu habis).
   Objek baru: tambahkan part bernama di `assets.forma`, buat ulang dengan `model_3d`, lalu pakai `models.<nama>()` seperti `models.gem()`. Setiap part di `assets.glb` otomatis tersedia.
5. **Jalankan dan beri link:** `terminal_run("cd <folder> && python3 -m http.server 8090")`, tunggu sampai tertulis listening, lalu `preview_url(8090)`. three.js diambil dari CDN, jadi browser butuh internet saat pertama dibuka.
6. **Cek sebelum bilang selesai:** buka halamannya, mainkan sebentar, dan pastikan tidak ada error di console. `window.gameState()` memberi `state`, skor, nyawa, waktu, dan posisi pemain untuk tes otomatis (misalnya dengan skill `webapp-testing`).

## Contoh perubahan

| Permintaan | Yang diubah |
|---|---|
| "Kumpulkan koin, hindari musuh" | Bentuk `gem` dan `rock` di `assets.forma`, teks di `CONFIG.text` |
| "Lebih susah tiap level" | Di `collect`, saat `game.got` mencapai target: naikkan `CONFIG.rockSpeed`, lalu `newGame()` |
| "Ada skor tertinggi" | Simpan di `localStorage` saat `finish`, tampilkan di `#ringkasan` |
| "Pemainnya robot" | Ubah part `player` di `assets.forma` (beberapa bentuk digabung dengan `add`, tetap satu part) |

## Aturan

- Teks di layar pakai bahasa pengguna. Tombol tetap `<button>` asli, minimal 48 px, kontras teks minimal 4.5:1 (template sudah 10:1 ke atas).
- Gerak memakai `dt` dari loop, jangan `setInterval`. Nilai acak boleh, tapi posisi awal tidak boleh menimpa pemain (pakai `randomSpot`).
- Aset game harus ringan: bentuk low poly, `decimate(ratio=...)` untuk part yang poligonnya banyak. Satu file `assets.glb` untuk semua part.
- Ikuti `aislop` untuk tampilan: warna dan huruf yang dipilih, bukan bawaan.
