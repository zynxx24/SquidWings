# addons/game/

**Riso Range**, game tembak 3D (Three.js) yang dimainkan di HP (landscape) atau laptop. Mati bawaan, seperti add-on lain.

```bash
python main.py addon install game   # nyalakan (tidak ada paket atau program tambahan)
python main.py web                  # lalu buka menu Game, atau tekan Alt+7
```

Game tampil di dalam aplikasi, di frame seperti IDE dan Studio. Tombol **buka di tab baru** (atau alamat `/game/play`) membuka game di tab sendiri: layar penuh di HP, dan gyro untuk membidik. Di dalam frame, gyro mati karena server tidak meneruskan sensor ke frame. Selama kamu ada di halaman lain (chat, tim agent), game berhenti menggambar supaya laptop atau HP tidak panas.

## Mabar
Server gamenya ada di gateway Go (`go/internal/mabar`), jadi mabar jalan selama aplikasi dibuka lewat `./linux.sh` (bukan `python main.py web` saja). Tanpa server, game dan room tetap bisa dimainkan lawan bot. Setelah SquidWings diperbarui, restart dulu (`systemctl --user restart squidwings-web` kalau dipasang sebagai service): halaman game langsung versi baru, tetapi server yang sudah jalan masih versi lama.

- **Otomatis:** dua orang yang membuka game dan menekan mode yang sama masuk ke ruang yang sama, sebagai musuh. Tiap orang yang masuk menggantikan satu bot; kalau keluar dari Tarung Kill, bot masuk lagi.
- **Room sendiri:** menu **ROOM**, pilih mode dan jumlah pemain (Tarung Kill 2 sampai 16, Battle Royale 2 sampai 50), lalu BUAT ROOM. Sisanya diisi bot. Orang lain melihat room itu di daftar dan menekan GABUNG. Di Battle Royale, orang yang masuk bisa diatur **jadi musuh** atau **satu tim** (paling banyak 4 orang per tim). Paling banyak 16 orang per room.
- **Battle Royale** menunggu 15 detik di ruang tunggu, atau langsung mulai kalau semua menekan MULAI SEKARANG. Setelah pesawat berangkat room terkunci.
- **Main lagi** memasukkan satu rombongan ke jenis room yang sama.

Link untuk teman: gateway membuka port khusus game (`--game-port`, bawaan 8095, hanya di komputer ini) yang isinya cuma game, tanpa chat dan data lain. Buat link publiknya dengan

```bash
python main.py tunnel --port 8095
```

Bagikan link itu, bukan link utama SquidWings: link utama membuka seluruh aplikasi.

Server yang menentukan: gerak, tembakan, damage, barang, dan zona dihitung di server; browser hanya mengirim input. Tembakan dinilai dari apa yang dilihat penembak saat itu (paling jauh 0,5 detik ke belakang), jadi orang dengan sambungan lambat tetap bisa kena sasaran. Gerak yang mustahil (teleport, terbang, tembus dinding) ditolak.

## Mode
- **Battle Royale:** pulau radius 420 m, 50 pemain (49 bot kalau sendirian). Naik pesawat, LOMPAT saat di atas pulau, zona menyusut 7 fase,
  paket suplai jatuh 4 kali (rompi + helm LV3, AMR, medkit) dan diperebutkan bot juga. Menang = terakhir hidup.
- **Tarung Kill:** arena padat radius 82 m, 16 pemain, semua muncul lagi 4 detik setelah tumbang. Pertama mencapai target
  (bawaan 100, bisa 25/50 di PENGATURAN) menang. Papan mini di HUD, papan skor penuh: ketuk papan mini atau tahan Tab.
- **90 Detik / Latihan:** lapangan tembak berskor.
- **Rompi & helm LV1-3:** memotong 30/40/55% damage badan/kepala sampai daya tahannya habis. Dipakai bot juga.
- **Layar akhir:** peringkat atau podium 3 besar, angka menghitung naik, medali dari statistik, confetti saat menang.

## Peta dan barang
- **Peta baru tiap pertandingan.** Battle Royale sekitar 190 sampai 200 bangunan, Tarung Kill 26 sampai 29: rumah 1 sampai 3 lantai dan gedung 3 sampai 5 lantai. Tangganya bisa dinaiki, dan atap gedung bisa dipijak.
- **Terjun dengan tangan kosong**, bot juga. Tiap bangunan punya satu titik senjata yang terisi sekitar 6 dari 10 kali, sisanya perlengkapan. Rata-rata sekitar 1,5 barang per bangunan. AMR hanya ada di paket suplai, dan bot tidak pernah mendapatkannya.
- **Delapan senjata:** pistol, AR, shotgun, AMR, SMG, revolver, DMR, dan tinju. Senjata yang lebih berguna langsung dipegang saat dipungut.
- **Pintu** terbuka saat didorong badan, menutup sendiri sekitar 3 detik setelah kosong, dan daun yang terbuka bisa didorong tutup. Pintu tertutup menahan peluru dan pandangan bot.
- **Tembakan dari 110 m atau lebih** memunculkan kabar di atas layar: panah, jarak, arah, dan senjatanya. Kill sejauh itu juga ditulis jaraknya di daftar kill.
- **Bot menembak sejauh yang tergambar** (232 m paling jauh di simulasi), sesuai jangkauan senjatanya.

## Kontrol
- **HP:** jempol kiri = joystick, geser layar kanan = bidik, tombol ungu = tembak, gyro opsional.
- **Laptop/PC:** klik MULAI langsung mengunci kursor. Gerak mouse = bidik, klik kiri = tembak, klik kanan atau F = bidik,
  roda = ganti senjata, WASD = jalan, Shift = jalan pelan, Space = lompat, R = isi ulang, 1-8 = senjata, Z = level zoom,
  H/E = medkit, C = jongkok, V = kamera orang pertama atau ketiga, Y = lihat senjata, Tab = papan skor, M = peta,
  Esc atau P = jeda (kursor lepas; pertandingan online tetap jalan). Klik layar lagi kalau kursor sempat lepas.

## Aturan senjata
Semua keadaan senjata dipegang `source/src/gun.js`, jadi kombinasi tombol apa pun tunduk pada aturan yang sama:

- Peluru hanya keluar saat laras sudah lurus. Klik saat lari mengangkat laras dulu (0,11 detik), lalu menembak.
- Menembak, membidik, dan isi ulang menghentikan lari. Selama menembak jalannya lebih lambat (AR 72%, AMR 60% dari kecepatan jalan).
- Isi ulang menurunkan bidikan. Kalau klik kanan masih ditahan, bidikan naik lagi setelah selesai.
- Recoil mengangkat bidikan sungguhan, dengan pola yang sama tiap kali supaya bisa dilawan dengan menarik mouse. Di HP 25% lebih ringan.
- Bergerak dan terutama melompat membuat tembakan menyebar, juga saat membidik.

Aturan baru atau senjata baru: ubah di `gun.js`, lalu jalankan `gun_test.mjs` dan `combo_test.mjs`.

## Isinya

| Bagian | File |
|---|---|
| Halaman yang dilayani server (`/game`, `/game/play`, `/static/game/`) | `web/static/index.html`, `web/static/game.js` (hasil build, ikut di repo) |
| Sumber game | `source/src/` |
| Penghubung ke aplikasi (`sq-ready`, berhenti saat tersembunyi) | `source/src/embed.js` |
| Server mabar | `go/internal/mabar/` (aturan, bot, peta), `go/internal/gateway/game.go` (`/game/ws`, port khusus game) |
| Model 3D (senjata, tangan, karakter) | `source/assets/*.forma`, dipanggang ke `source/src/models.data.js` dengan skill Forma |
| Rute dan header | `web/server.py` (`serve_game`, `serve_game_page`, `GAME_PERMISSIONS`) |

CSP server hanya menjalankan skrip dari file (`script-src 'self'`), jadi build untuk add-on menulis JS ke `game.js`, bukan ke dalam HTML.

## Bangun ulang dari sumber

```bash
cd addons/game/source
npm install
npm run build          # menulis ../web/static/index.html dan game.js
npm run build:file     # satu file HTML mandiri: dist/index.html (dan riso-range.html), bisa dibuka langsung
npm run build:debug    # tanpa minify: dist/debug.html
npm run models         # panggang ulang model setelah mengubah assets/*.forma
npm run golden         # setelah mengubah arena.js: tulis ulang data uji, lalu samakan go/internal/mabar/arena.go
```

## Tes (puppeteer-core + Chrome headless, SwiftShader)

Tes yang membuka halaman menerima path file (`$PWD/dist/index.html`) atau alamat server (`http://127.0.0.1:8080/game/play`).

```bash
cd addons/game/source
node tests/gun_test.mjs                         # aturan senjata dengan tombol acak di 20 sampai 240 fps, angka sama dengan server (ikut scripts/check_all.sh)
node tests/combo_test.mjs $PWD/dist/index.html  # kombinasi lari, lompat, bidik, tembak, isi ulang di game sungguhan, tiap frame diperiksa
node tests/loot_test.mjs                        # barang di tanah: tabel sama dengan server, jumlahnya sedikit, aturan mengambil (ikut scripts/check_all.sh)
node tests/world_test.mjs $PWD/dist/index.html  # terjun tanpa senjata, tinju, pintu, tangga sampai atap, kabar tembakan jauh, memori GPU
node tests/audio_test.mjs $PWD/dist/index.html  # semua suara berbunyi, beban audio tidak menumpuk, menyambung sendiri setelah terhenti
node tests/arena_test.mjs                       # ray grid = ray brute force di semua ukuran peta, pintu bebas
node tests/sim_big.mjs                          # AI 49 bot di peta besar + 15 bot respawn, tidak tembus dinding
node tests/modes_test.mjs $PWD/dist/index.html  # pesawat, lompat, rompi/helm, paket suplai, tarung kill, layar akhir
node tests/touch_test.mjs $PWD/dist/index.html  # kontrol sentuh: joystick, bidik, tembak, multi-jari, ukuran tombol
node tests/gov_test.mjs   $PWD/dist/index.html  # pengatur kualitas, hemat render saat jeda dan menu
node tests/mouse_test.mjs $PWD/dist/index.html  # mouse ala FPS (butuh layar, bukan headless)
node tests/mabar_test.mjs [folder screenshot]   # dua browser + gateway Go asli: bertemu, pintu, room, lawan, satu tim, putus (membangun gamenya sendiri)
node tests/lag_test.mjs [lag] [jitter]          # mabar lewat jaringan jelek: tidak ditarik balik, tembakan kena, gerak mulus
node tests/attack_test.mjs                      # menyerang port game: path liar, spam room, banjir sambungan
node tests/bench.mjs      $PWD/dist/index.html  # waktu render 720p sampai 4K
node tests/gpu_bench.mjs  $PWD/dist/index.html  # biaya render satu frame di layar HP
node tests/perf_profile.mjs                     # profil JS per frame (pakai dist/debug.html)
node tests/shots.mjs $PWD/dist/index.html <folder>  # screenshot semua layar di 740x360, 892x411, 1280x720
```

Rute dan aturan CSP-nya dites di `tests/test_edition.py` (pytest).

## Performa di HP
- HP terdeteksi lewat `pointer: coarse`. Resolusi dibatasi 1,25x (AUTO), antialias dipegang render target pasca-proses (2x), bukan canvas.
- Pengatur kualitas di `main.js` (`gov`): layar 120 Hz yang tidak sanggup 120 fps dikunci ke 60 fps rata dulu, lalu resolusi internal turun (tampilan tetap tajam lewat pembesaran), lalu shader pasca-proses mati, lalu resolusi kanvas. Kalau sudah lama lega, kualitas naik lagi.
- Saat jeda tidak ada render; menu dibatasi 30 fps supaya HP tidak panas.
- Tambahkan `#fps` di akhir URL untuk melihat fps, refresh layar, skala resolusi, dan draw call.

- Peta besar: sinar tembak/pandangan memakai grid DDA (`arena.js`, ~100x lebih cepat dari cek semua objek),
  geometri dipecah per petak 96 m dan petak di balik kabut tidak digambar (`battle.js` `cullTiles`).
- Perabot, pagar, kusen, dan hiasan ada di petak 48 m sendiri yang hanya digambar dalam 105 m (HP 62 m).
- Tekstur dinding, lantai, dan genteng dibuat saat halaman dibuka (`surface.js`), satu tekstur berlapis untuk seluruh kota.

## Tampilan
Arah g04-6b3d54 "Playful" dari `style_pick` SquidWings: Fraunces (judul, angka) dan Plus Jakarta Sans (label), palet lavender `#D6E1FF`/`#F4F7FF`, tinta `#1E212B`, ungu `#8C55C1`, biru `#627ACF`. Merah `#B3364A` hanya untuk sinyal kena tembak dan HP rendah. Tema 3D bawaan LILA; SENJA, SIANG, MALAM tetap ada.

## Struktur sumber (`source/src/`)
- `main.js`: alur game, input, gyro, bantuan bidik, tembak otomatis, HUD, pengatur kualitas
- `finale.js`, `board.js`: layar akhir (judul, medali, podium) dan leaderboard tarung kill
- `battle.js`, `ai.js`, `arena.js`: mode BR dan tarung kill, bot AI + rompi/helm, peta (ukuran per mode di `MAP`)
- `net.js`: sambungan mabar, ruang, interpolasi pemain lain
- `houses.js`, `doors.js`, `surface.js`: rumah dan gedung dari data `arena.js`, daun pintu, tekstur dan bahan benda diam
- `loot.js`: barang yang muncul dan aturan mengambilnya, sama dengan `go/internal/mabar/items.go`, tanpa Three.js
- `ground.js`, `scenery.js`, `items.js`, `characters.js`, `models.js`: tanah dan laut, pohon dan benda di luar, barang di tanah, karakter, bahan model
- `gun.js`: keadaan dan aturan senjata pemain (lari, bidik, isi ulang, recoil, sebaran), tanpa Three.js
- `weapons.js`, `targets.js`, `world.js`: senjata, target, dunia Range dan tema
- `audio.js`: suara sintetis, dibuat sekali di awal lalu diputar. Suara baru: tambah di `RECIPES`, putar dengan `play()`
- `gyro.js`, `input.js`, `fx.js`, `shaders.js`, `tex.js`
- `embed.js`: penghubung ke aplikasi SquidWings saat tampil di frame
- `index.template.html`, `style.css`: antarmuka
