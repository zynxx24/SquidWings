# addons/game/

**Riso Range**, game tembak 3D (Three.js) yang dimainkan di HP (landscape) atau laptop. Mati bawaan, seperti add-on lain.

```bash
python main.py addon install game   # nyalakan (tidak ada paket atau program tambahan)
python main.py web                  # lalu buka menu Game, atau tekan Alt+7
```

Game tampil di dalam aplikasi, di frame seperti IDE dan Studio. Tombol **buka di tab baru** (atau alamat `/game/play`) membuka game di tab sendiri: layar penuh di HP, dan gyro untuk membidik. Di dalam frame, gyro mati karena server tidak meneruskan sensor ke frame. Selama kamu ada di halaman lain (chat, tim agent), game berhenti menggambar supaya laptop atau HP tidak panas.

## Mode
- **Battle Royale:** pulau radius 420 m, 50 pemain (49 bot). Naik pesawat, LOMPAT saat di atas pulau, zona menyusut 7 fase,
  paket suplai jatuh 4 kali (rompi + helm LV3, AMR, medkit) dan diperebutkan bot juga. Menang = terakhir hidup.
- **Tarung Kill:** arena padat radius 82 m, 16 pemain, semua muncul lagi 4 detik setelah tumbang. Pertama mencapai target
  (bawaan 100, bisa 25/50 di PENGATURAN) menang. Papan mini di HUD, papan skor penuh: ketuk papan mini atau tahan Tab.
- **90 Detik / Latihan:** lapangan tembak berskor.
- **Rompi & helm LV1-3:** memotong 30/40/55% damage badan/kepala sampai daya tahannya habis. Dipakai bot juga.
- **Layar akhir:** peringkat atau podium 3 besar, angka menghitung naik, medali dari statistik, confetti saat menang.

## Kontrol
- **HP:** jempol kiri = joystick, geser layar kanan = bidik, tombol ungu = tembak, gyro opsional.
- **Laptop/PC:** klik MULAI langsung mengunci kursor. Gerak mouse = bidik, klik kiri = tembak, klik kanan tahan = zoom,
  roda = ganti senjata, WASD = jalan, R = isi ulang, 1-4 = senjata, Z = level zoom, H/E = medkit, C = jongkok,
  M = peta, Esc atau P = jeda (kursor lepas). Klik layar lagi kalau kursor sempat lepas.

## Isinya

| Bagian | File |
|---|---|
| Halaman yang dilayani server (`/game`, `/game/play`, `/static/game/`) | `web/static/index.html`, `web/static/game.js` (hasil build, ikut di repo) |
| Sumber game | `source/src/` |
| Penghubung ke aplikasi (`sq-ready`, berhenti saat tersembunyi) | `source/src/embed.js` |
| Rute dan header | `web/server.py` (`serve_game`, `serve_game_page`, `GAME_PERMISSIONS`) |

CSP server hanya menjalankan skrip dari file (`script-src 'self'`), jadi build untuk add-on menulis JS ke `game.js`, bukan ke dalam HTML.

## Bangun ulang dari sumber

```bash
cd addons/game/source
npm install
npm run build          # menulis ../web/static/index.html dan game.js
npm run build:file     # satu file HTML mandiri: dist/index.html (dan riso-range.html), bisa dibuka langsung
npm run build:debug    # tanpa minify: dist/debug.html
```

## Tes (puppeteer-core + Chrome headless, SwiftShader)

Tes yang membuka halaman menerima path file (`$PWD/dist/index.html`) atau alamat server (`http://127.0.0.1:8080/game/play`).

```bash
cd addons/game/source
node tests/arena_test.mjs                       # ray grid = ray brute force di semua ukuran peta, pintu bebas
node tests/sim_big.mjs                          # AI 49 bot di peta besar + 15 bot respawn, tidak tembus dinding
node tests/modes_test.mjs $PWD/dist/index.html  # pesawat, lompat, rompi/helm, paket suplai, tarung kill, layar akhir
node tests/touch_test.mjs $PWD/dist/index.html  # kontrol sentuh: joystick, bidik, tembak, multi-jari, ukuran tombol
node tests/gov_test.mjs   $PWD/dist/index.html  # pengatur kualitas, hemat render saat jeda dan menu
node tests/mouse_test.mjs $PWD/dist/index.html  # mouse ala FPS (butuh layar, bukan headless)
node tests/gpu_bench.mjs  $PWD/dist/index.html  # biaya render satu frame di layar HP
node tests/perf_profile.mjs                     # profil JS per frame (pakai dist/debug.html)
node tests/shots.mjs $PWD/dist/index.html <folder>  # screenshot semua layar di 740x360, 892x411, 1280x720
```

Rute dan aturan CSP-nya dites di `tests/test_edition.py` (pytest).

## Performa di HP
- HP terdeteksi lewat `pointer: coarse`. Resolusi dibatasi 1,25x (AUTO), antialias dipegang render target pasca-proses (2x), bukan canvas.
- Pengatur kualitas di `main.js` (`gov`): layar 120 Hz yang tidak sanggup 120 fps dikunci ke 60 fps rata dulu, lalu resolusi turun, lalu shader pasca-proses mati. Kalau sudah lama lega, kualitas naik lagi.
- Saat jeda tidak ada render; menu dibatasi 30 fps supaya HP tidak panas.
- Tambahkan `#fps` di akhir URL untuk melihat fps, refresh layar, skala resolusi, dan draw call.

- Peta besar: sinar tembak/pandangan memakai grid DDA (`arena.js`, ~100x lebih cepat dari cek semua objek),
  geometri dipecah per petak 96 m dan petak di balik kabut tidak digambar (`battle.js` `cullTiles`).

## Tampilan
Arah g04-6b3d54 "Playful" dari `style_pick` SquidWings: Fraunces (judul, angka) dan Plus Jakarta Sans (label), palet lavender `#D6E1FF`/`#F4F7FF`, tinta `#1E212B`, ungu `#8C55C1`, biru `#627ACF`. Merah `#B3364A` hanya untuk sinyal kena tembak dan HP rendah. Tema 3D bawaan LILA; SENJA, SIANG, MALAM tetap ada.

## Struktur sumber (`source/src/`)
- `main.js`: alur game, input, gyro, bantuan bidik, tembak otomatis, HUD, pengatur kualitas
- `finale.js`, `board.js`: layar akhir (judul, medali, podium) dan leaderboard tarung kill
- `battle.js`, `ai.js`, `arena.js`: mode BR dan tarung kill, bot AI + rompi/helm, peta (ukuran per mode di `MAP`)
- `weapons.js`, `targets.js`, `world.js`: senjata, target, dunia Range dan tema
- `gyro.js`, `input.js`, `audio.js`, `fx.js`, `shaders.js`, `tex.js`
- `embed.js`: penghubung ke aplikasi SquidWings saat tampil di frame
- `index.template.html`, `style.css`: antarmuka
