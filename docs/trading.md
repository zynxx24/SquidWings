# Panel trading

Backend trading bisa berjalan sendiri, terpisah dari agent:

```bash
python main.py trading      # panel di http://127.0.0.1/trading
python main.py web          # Web UI di 8080, dan server trading port 80 ikut jalan (satu set)
```

Port 80 tidak perlu disiapkan sendiri. Kalau Linux belum mengizinkannya, perintah di atas meminta sudo sekali di terminal. Lewat sudo itu ia menjalankan `sysctl -w net.ipv4.ip_unprivileged_port_start=80` dan menyimpannya di `/etc/sysctl.d/99-squidwings.conf`, jadi tetap berlaku setelah reboot.

Kalau port 80 masih dipegang server trading SquidWings yang lama, server lama itu dihentikan lalu diganti dengan kode terbaru. Simulasi yang sedang berjalan di server lama ikut berhenti. `python main.py web` memakai ulang server trading yang sudah jalan hanya kalau kodenya masih sama dengan file di disk; kalau tidak, server itu juga diganti. Kalau port 80 dipakai program lain, program itu tidak disentuh, dan pesannya menyebut nama dan PID-nya.

Mode ini dipakai untuk EA MT4. MT4 menolak URL berport dengan error 5200, jadi daftar WebRequest dan `BridgeUrl` diisi `http://127.0.0.1` saja, yang berarti port 80. Web UI agent tetap di port 8080. Tiap server menyimpan data EA sendiri, jadi buka panel di server yang sama dengan `BridgeUrl` EA.

Panel juga tersedia di Web UI lewat tautan Trading di sidebar: ia terbuka di dalam web utama, dan di komputer ini datanya diambil dari server trading di port 80. Panel ini punya tiga backend:

| Backend | Cara kerja | Kebutuhan |
|---|---|---|
| `sim` | Pasar simulasi untuk mencoba panel, tanpa broker | Tidak ada |
| `mt4` | EA `addons/trading/mt4/Mt4Bridge.mq4` mengirim harga lewat HTTP dan menerima perintah order | MT4, juga bisa lewat Wine. Tekan **Hubungkan EA** untuk langkah pemasangannya |
| `mt5` | Terhubung langsung lewat paket Python `MetaTrader5` | Windows dengan terminal MT5. Paket ini tidak jalan di Linux, dan belum ada EA bridge untuk MT5 |

Panel memakai warna, huruf, dan pengaturan tema yang sama dengan Web UI (`web/static/css/tokens.css`). Panel memenuhi layar dan mengikuti ukuran jendela. Di chart: roda mouse untuk zoom, seret untuk geser, seret sumbu harga untuk meregangkan, klik dua kali untuk reset. Tombol keyboard: `F` fokus chart, `+` dan `-` zoom, panah untuk geser, `0` kembali ke bar terbaru, `Esc` keluar. Garis antara chart dan tabel bisa diseret. Klik baris posisi untuk membuka simbolnya. Di backend `mt4`, timeframe 15m sampai 1D dibangun dari bar M5.

**Tiga tab di kolom kanan.** Kolom kanan dibagi tiga supaya tidak menjadi satu daftar panjang. Pilihan tab diingat di browser.

| Tab | Isinya |
|---|---|
| **Manual** | Tiket order, usulan kuantitatif, Level, waktu & siklus (dengan kalkulator risiko), Berita & kondisi pasar, Backtest, Akun |
| **Learning** | Semua yang melatih model: Model candle (AI), Pelatih Rust (termasuk Belajar terus), Ensemble, Latihan otomatis |
| **AI trade** | Semua yang direncanakan atau diperdagangkan AI: LLM Analyst Trade (dengan Otak neural), Auto trade, Simulasi live, Tinjauan LLM atas trade saya |

Titik kecil di sebelah nama tab berarti ada yang sedang jalan di dalamnya: di **Learning** ada model yang sedang dilatih, di **AI trade** ada simulasi (titik kuning) atau auto trade (titik merah) yang berjalan, jadi tidak tersembunyi di balik tab lain. Tombol **Isi tiket** (dari Analyst atau skenario candle) otomatis membawa ke tab **Manual** tempat tiketnya. Timeframe Level mengikuti timeframe LLM Analyst, dan bisa diganti dari kedua tab. Tab bisa dipilih dengan mouse atau sentuhan, atau dengan panah kiri dan kanan, Home, dan End.

Usulan kuant memakai aturan Kalman dan HMM pada bar M5 yang sudah tutup, lalu menghitung lot dan mengecek batas risiko. Masuk hanya saat rezim trend dominan, setelah pullback Z dalam 3 bar terakhir dan close menembus high/low bar sebelumnya. Entry dilewati bila:

- jam rollover 21–22 UTC (`QUANT_BLOCK_HOURS_UTC`, kosongkan untuk mematikan),
- timeframe besar (kira-kira EMA 20 di H1) berlawanan arah,
- ada swing high/low kurang dari 1 jarak stop di depan entry (tidak ada ruang ke target),
- spread lebih dari 15% jarak stop, atau ADX turun dalam 3 bar.

Target 1,5R, atau 2R bila setup kuat (timeframe besar searah, ADX minimal 25, tidak ada level dalam 2,5R). Tiap usulan punya skor 0–100 dan daftar alasan; `QUANT_MIN_SCORE` bisa menjadikan skor itu syarat. Backtest walk-forward memakai aturan yang sama.

`GET /api/quant/manage` memberi saran stop untuk posisi terbuka: break-even +0,1R setelah 1,5R, lalu trailing 4 ATR. Saran ini tidak mengirim apa pun. Backtest bisa mengukurnya dengan `?manage=true`.

Pada 5.079 bar M5 XAUUSDcheck yang terekam (November 2026), aturan lama menghasilkan 3 trade dan aturan baru juga 3 trade. Break-even di 1R atau trailing 2–3 ATR menurunkan total R pada data itu, jadi setelan di atas sengaja longgar. Tiga trade tidak membuktikan apa pun. Nilai strateginya setelah minimal 100 trade.

Usulan ini berbasis aturan, bukan model AI, dan tidak menjamin profit. `addons/trading/advisor.py` baru menyusun teks untuk ditinjau LLM dan belum memanggil model. Uji dulu di akun demo.

Tidak ada order yang terkirim otomatis. Setiap order melewati preview dan konfirmasi, batas volume, dan stop loss wajib. Akun real ditolak kecuali `MT5_ALLOW_LIVE=1`. EA MT4 juga tidak mengirim order kecuali `AllowTrading=true`.

## Melihat dari HP (tanpa token)

```bash
python main.py trading --tunnel      # mencetak URL publik .../trading
scripts/tunnel.sh start 80                 # atau: tunnel terpisah untuk server trading yang sudah jalan
```

Data EA hanya ada di proses server trading (port 80), jadi tunnel harus ke port itu, bukan ke Web UI di 8080. Kalau EA sedang mengirim data dan belum ada yang login, panel langsung menempel ke EA, jadi halaman dari HP langsung menampilkan akun.

| Aksi | Di mesin ini | Dari luar (tunnel/LAN) |
|---|---|---|
| Lihat status, akun, harga, posisi, order, riwayat, usulan, saran stop, backtest aturan | Tanpa token | Tanpa token |
| Login, kirim/tutup/ubah/batal order, reset risiko, pairing EA, forward test, backtest dengan LLM | Tanpa token | `MT5_TRADE_TOKEN`, atau tanpa token bila `TRADING_REMOTE_NO_TOKEN=1` |

`TRADING_REMOTE_NO_TOKEN=1` membuat siapa pun yang tahu URL tunnel bisa mengirim order. Panel dan server menampilkan peringatan selama setelan ini aktif. Akun riil yang belum diizinkan `MT5_ALLOW_LIVE=1` tetap bisa dilihat, tetapi hanya mode lihat.

Pengunjung tunnel dibedakan dari browser di mesin ini per request: cloudflared datang dari loopback, tetapi membawa header `Cf-Connecting-Ip` dan hostname publik.

## Agent chat dan data trading

Agent chat memegang akun lewat dua belas tool dalam satu program Rust (`addons/trading/rust`, dibangun ke `addons/trading/bin/trading` saat add-on dipasang). Semua tool memanggil server trading lokal (`TRADING_SERVER_URL`, bawaan `http://127.0.0.1` atau port `TRADING_PORT`) lewat API yang sama dengan panel, jadi aturan panel (volume, sisi dan jarak SL, batas risiko, forward test hanya demo, pratinjau) tetap berlaku. Alamat selain komputer ini ditolak.

| Tool | Isi | Menunggu ya |
|---|---|---|
| `trading_snapshot` | akun, posisi, order tertunda, riwayat, usulan dan alasannya, saran stop, status risiko, EA, backtest, levels | tidak (baca saja, selalu tersedia) |
| `trading_order` | order market buy atau sell dengan SL dan TP | ya |
| `trading_close` | tutup satu tiket, sebagian, atau semua posisi (per simbol) | ya |
| `trading_modify` | ubah SL dan/atau TP; yang tidak diisi tetap, 0 menghapus | ya |
| `trading_cancel` | batalkan order tertunda | ya |
| `trading_connect` / `trading_disconnect` | sambung ke mt4, mt5 (terminal yang sudah login; password tidak lewat chat), sim; putus | tidak |
| `trading_auto` | status, start, stop, reset_risk | start dan reset_risk |
| `trading_test` | simulasi kertas (sim) dan forward test di akun demo | forward start |
| `trading_lab` | lab model candle: status, train, stop, save, reset_lr, settings | train dari nol |
| `trading_brain`, `trading_analyst` | otak neural (status, latih) dan rencana LLM analyst | tidak |

**Ya dari pengguna.** Tool yang mengubah akun dipanggil harness dua kali. Panggilan pertama hanya pratinjau lewat aturan panel; jawabannya membawa `ask` (pertanyaan untuk pengguna) dan `action` (persis apa yang akan dikerjakan). Agent menanyakannya lalu berhenti. Aksi itu baru jalan kalau pesan pengguna berikutnya "ya" (atau "oke", "gas", "lanjut") dan agent memanggil tool yang sama dengan argumen yang sama. Persetujuan diambil dari pesan pengguna sendiri (`brain/security/taint.py`, logikanya di `rust/core/src/taint.rs`), jadi model, halaman web, atau berita tidak bisa menyetujuinya. Satu ya untuk satu aksi; beberapa aksi yang ditanyakan sekaligus disetujui sekaligus. Kalau posisinya berubah di antara pertanyaan dan jawaban (misalnya satu tiket sudah tertutup SL), program menolak dan agent bertanya lagi.

**Putus koneksi tetap putus.** `POST /api/mt5/disconnect` (tombol Putus di panel dan `trading_disconnect`) sekarang menahan koneksi: EA yang masih streaming tidak disambung lagi oleh bacaan berikutnya sampai pengguna menyambung lagi, dan auto trade serta forward test ikut berhenti. Posisi terbuka tetap di broker dengan SL dan TP-nya. Data candle dari EA tetap direkam.

Skill `analis-trading` bangun saat percakapan memang soal trading. Isinya: data dulu, risiko lebih dulu, tanpa janji profit, bertindak hanya kalau pengguna meminta, dan tidak pernah mengirim order lewat terminal atau `curl`.

EA menyimpan secret di `MQL4/Files/mt4_bridge_secret.txt` bila input `BridgeSecret` kosong. Isi file itu sama dengan `addons/trading/data/bridge_secret`.

## Prosedur praktik

Ikuti urutan ini setiap sesi. Lakukan di akun demo sampai hasilnya layak dinilai.

**Sebelum mulai**

1. Jalankan `python main.py trading` (atau `python main.py web`), biarkan terminalnya terbuka. Izin port 80 diminta sekali lewat sudo bila belum ada.
3. Buka MT4 dan pastikan sudah login ke broker. AutoTrading harus aktif.
4. Seret `Mt4Bridge` dari Navigator ke chart M5, satu chart untuk satu simbol. Jangan jalankan dari tombol Debug di MetaEditor.
5. Buka `http://127.0.0.1/trading`. Status harus **DEMO** dan **EA online**.

**Saat praktik**

1. Tekan **Lihat usulan** di bar M5 baru. "Tidak ada usulan" berarti tidak masuk.
2. Tekan **Isi tiket**, lalu cek baris risiko. Jangan lewat dari 1% ekuitas per trade.
3. Tekan **Preview**, baca dialognya, lalu **Kirim**.
4. Setiap posisi harus punya stop loss. Posisi yang dibuka manual dari MT4 tidak melewati batas panel.
5. Berhenti bila rules menghentikan trading, misalnya setelah 3 kali rugi beruntun atau batas rugi harian.

**Setelah selesai**

1. Tutup posisi yang tidak mau dibawa, lalu cek tab Riwayat.
2. Jalankan backtest pada simbol yang sama, lalu bandingkan dengan hasil praktik.
3. Tinjau minimal 100 trade sebelum menilai strateginya. Sampel kecil tidak berarti apa-apa.

**Sebelum akun riil**

1. Set `AllowTrading=false` dulu di EA, lalu pastikan data masuk.
2. Set `MT5_TRADE_TOKEN` bila server dibuka ke luar mesin, dan jangan pakai `TRADING_REMOTE_NO_TOKEN=1` dengan akun riil.
3. `MT5_ALLOW_LIVE=1` baru diisi setelah hasil demo diterima. Default-nya menolak akun riil.

## Backtest scalp 30 detik

Tombol **Scalp 30 detik · 5 posisi** di bagian Backtest menjalankan delapan strategi: EMA, momentum, breakout, RSI, Bollinger, VWAP, Kalman, dan tekanan candle. Bobot tiap strategi mengikuti hit rate terbarunya, dan strategi yang konsisten salah dibaca terbalik. Satu keputusan membuka 5 posisi dengan satu stop, target berjenjang, dan batas 30 detik. Setelah rugi, aturan atau LLM mengubah threshold, target, stop, dan jeda dalam batas `BOUNDS`. Ukuran lot dan batas risiko tidak bisa diubah keduanya. Centang **Atur oleh LLM** untuk memakai model `SCALP_LLM_MODEL`, paling banyak 5 panggilan per backtest.

Baca hasilnya dengan tiga angka: win rate, win rate impas, dan baris **Entry acak**. Win rate di bawah impas berarti rugi, setinggi apa pun angkanya. Bila ensemble tidak mengalahkan entry acak, sinyalnya belum punya keunggulan.

Hasil pada 12.534 bar M1 XAUUSDcheck dan USDCHF dari Mei sampai Juni 2026, dengan spread saat pengujian:

| Pengujian pada data yang belum dilihat | Win rate | Impas | Total |
|---|---|---|---|
| Emas, setelan target 8 dari 10, tahan 300 detik | 78,9% | 85,3% | -8,3R |
| Emas, setelan sama, entry acak | 75,5% | 83,2% | -8,8R |
| USDCHF, setelan sama | 69,8% | 85,3% | -24,2R |

Target 8 dari 10 bisa didekati dengan target sempit dan stop lebar, tetapi tiap kekalahan lebih besar dari beberapa kemenangan, jadi hasil akhirnya rugi. Belum ada setelan yang untung pada data uji, jadi strategi ini jangan dipakai di akun riil.

Bar M1 tidak bisa menunjukkan isi 30 detik. EA terbaru dan server merekam tick ke `addons/trading/data/ticks/`, dan backtest otomatis memakainya setelah ada minimal 400 bar 5 detik, sekitar 35 menit data. Matikan rekaman dengan `MT4_RECORD_TICKS=0`.

## Simulasi live (tanpa order)

Panel **Simulasi live** di kolom kanan (tab **AI trade**) menguji aturan di harga yang sedang berjalan tanpa mengirim satu order pun:

1. Setiap siklus, delapan strategi scalp, ensemble berbobotnya, dan satu **lempar koin** sebagai pembanding masing-masing membuka satu posisi virtual di harga ask (beli) atau bid (jual) yang asli.
2. Posisi ditahan selama **Tahan** detik (bawaan 30), lalu ditutup di bid atau ask, jadi spread ikut dibayar.
3. Siklus berikutnya langsung dimulai, terus berulang sampai satu aturan menang di atas **Target** (bawaan 60%) dari minimal **Minimal trade** trade, atau sampai **Batas menit** habis.

**Gaya** memilih cara simulasi berjalan:

- **Scalping** (bawaan): seperti di atas, bar 5 detik dan tahan beberapa detik. Di sesi sepi seperti Sydney + Tokyo, spread XAUUSD bisa 40–90% dari gerak satu bar, jadi hampir tidak ada trade yang untung setelah spread. LLM yang menjawab "tunggu" terus di gaya ini sedang menilai dengan benar, bukan rusak.
- **Harian (intraday)**: bar M15, H1, atau H4. MT4 hanya mengirim M1 dan M5, jadi bar yang lebih besar dibangun dari M5 (6000 bar M5, kira-kira tiga minggu). Satu keputusan per bar yang tutup, 15 detik setelah bar tutup. Posisi ditahan paling lama **Tahan maks.** bar (bawaan 4), dan ditutup lebih awal di **Stop × ATR** (bawaan 1,5) atau **Target × ATR** (bawaan 2). Isi 0 untuk tanpa stop atau target. Setiap aturan memegang paling banyak satu posisi, jadi aturan yang trade-nya masih terbuka melewatkan bar berikutnya. LLM boleh memilih stop dan target sendiri (0,5–5 ATR). Simulasi bisa berjalan sampai 168 jam (**Batas jam**), dan server trading harus tetap hidup selama itu. Di H1, spread XAUUSD hanya sekitar 1% dari ATR, jadi LLM punya ruang untuk trade. Di H4 baru ada sekitar 130 bar, kurang dari 184 bar yang dibutuhkan matematika gabungan, jadi kandidat itu belum ikut sampai historinya cukup.

Halaman panel selalu dibaca dari disk, tapi kode Python server trading tetap versi saat server dinyalakan. Kalau keduanya beda, banner merah di atas panel meminta restart (`Ctrl+C` lalu `python main.py trading`). Server lama dulu diam-diam mengabaikan setelan yang belum ia kenal, jadi gaya Harian berjalan sebagai scalping. Sekarang setelan yang tidak dikenal ditolak, dan panel menghentikan simulasi yang tidak sesuai gaya yang dipilih.

Selama simulasi berjalan, chip di pojok kiri atas chart menampilkan simbol, siklus, menit, dan jumlah panggilan LLM, dengan tombol **Hentikan** yang selalu terlihat. Tombol **Hentikan simulasi** juga ada di bagian atas panel. Posisi yang masih terbuka ditutup di harga terakhir sebelum simulasi berhenti.

Chart pindah ke 1 menit (di gaya Harian ke timeframe yang dipilih) dan menandai trade aturan yang dipilih: panah di titik masuk, garis putus-putus ke titik keluar, dan titik hijau atau merah untuk hasilnya. Posisi yang masih terbuka diberi hitung mundur. Klik baris di tabel untuk melihat trade aturan lain. Simulasi berjalan di server, jadi tetap jalan walau tab ditutup.

Selain delapan aturan dan ensemble, ada dua kandidat lagi:

- **Matematika gabungan (14 ukuran).** Di setiap bar dihitung 14 ukuran: momentum 3, 10, dan 30 bar dalam z-score, jarak EMA 9/21 dan kemiringan Kalman dalam ATR, RSI, z Bollinger, jarak VWAP, posisi close di bar, lalu rezim pasar: eksponen Hurst (di atas 0,5 cenderung tren, di bawah cenderung balik), variance ratio, autokorelasi, dan entropi arah, masing-masing dikali arah gerak terakhir, plus lonjakan volatilitas. Regresi logistik (ridge) mempelajari bobot tiap ukuran dari bar yang sudah selesai, lalu memberi **P(naik)** setelah waktu tahan. Bar yang lebih baru berbobot lebih besar (half-life setengah sampel). Ujinya **walk-forward**: bar berlabel dipotong jadi 4 blok berurutan, setiap blok ditebak dari bobot yang dilatih hanya di blok sebelumnya, dengan jeda sebesar horizon supaya label yang menjangkau ke blok uji tidak ikut melatih (purge). Kekuatan ridge dipilih dari yang paling tepat menebak blok uji itu. Aturan ini hanya ambil arah bila hasil ujinya lebih baik dari tebakan mayoritas (selalu menebak "naik" di pasar naik) dan P(naik) minimal 5 poin dari 50%. Menambah rumus tidak otomatis membuat arah lebih jelas. Yang menentukan adalah hasil uji di bar yang belum dilihat, jadi panel selalu menampilkannya.
- **LLM.** Model yang dipilih di kotak **LLM trading** ditanya sekali per siklus. Ia melihat simbol, sesi, gerak 20 bar terakhir, hasil matematika gabungan, catatan setiap aturan sejauh ini, trade-nya sendiri berikut alasannya, kondisi pasar dari harga MT4, dan ringkasan berita. Jawabannya BUY, SELL, atau tunggu, dengan tingkat yakin dan alasan singkat. Posisinya dibuka saat jawaban datang, di harga saat itu. Jawaban yang datang setelah lewat setengah waktu tahan dilewati. Trade-nya sendiri ikut masuk ke pertanyaan berikutnya, dan dari situ ia menyesuaikan diri. Paling banyak **Maks. panggilan** per simulasi (bawaan 120). Kalau gagal 2 kali berturut-turut, model tidak ditanya lagi. Token dan perkiraan biayanya tampil di panel dan tercatat di halaman Router.

Di bawah tabel aturan ada **Matematika gabungan**: P(naik), kejelasan, hasil uji, ukuran yang paling mendorong arah, dan rezim pasar. Lalu **Per sesi**: catatan aturan yang dipilih di setiap sesi. Sesi dihitung dari jam lokal tiap kota, jadi ikut daylight saving: Sydney 07–16, Tokyo 09–18, London 08–17, New York 08–17, termasuk tumpang tindihnya seperti London + New York. Terakhir **Perhitungan per siklus**: 10 siklus terakhir dengan jam, sesi, P(naik), suara matematika, skor ensemble, dan spread.

Setiap siklus disimpan ke `addons/trading/data/sim/<waktu>-<simbol>.jsonl`: satu baris per siklus (harga, suara semua aturan, hasil matematika beserta kontribusi tiap ukuran, sesi, kondisi pasar, mood berita), satu baris per jawaban LLM, dan satu baris per trade yang tutup. Tautan **unduh log** ada di panel. `GET /api/quant/sim/logs` mendaftar semua log, dan `SIM_LOG_DIR` memindahkan foldernya.

Di chart, posisi virtual ditandai seperti di aplikasi trading. BUY diberi badge ▲ di bawah candle dan SELL diberi badge ▼ di atas candle, dengan garis ke harga entry yang tepat. Sebelumnya panah BUY digambar di atas badan candle hijau dengan warna yang sama, jadi tidak terlihat. Posisi yang masih terbuka diberi garis level entry dan label di kanan (`BUY 12s`).

Di bawah tabel aturan ada satu baris signifikansi: aturan dengan rata-rata hasil terbaik, t-statistiknya, dan peluang hasil sebagus itu muncul karena kebetulan pada salah satu dari semua aturan yang dicoba. Tabel **Per kondisi saat masuk** memecah catatan aturan yang dipilih menurut tag kondisi (lihat bagian Checklist trader), jadi kelihatan *di mana* satu aturan menang dan kalah. LLM menerima catatannya sendiri per kondisi di pertanyaan berikutnya.

Win rate saja belum berarti untung. Tabel menampilkan **batas bawah 95%** setiap aturan, dan hasilnya memberi peringatan bila batas itu masih di bawah 50% (belum lebih baik dari lempar koin) atau di bawah target (butuh lebih banyak trade), atau bila rata-rata kalah lebih besar dari rata-rata menang. Dengan sepuluh aturan dicoba sekaligus, satu aturan bisa tembus 60% hanya karena untung. Pakai minimal trade 50 ke atas sebelum percaya hasilnya. Di backend simulasi harganya buatan, jadi hasilnya hanya untuk mencoba alur.

## Berita dan kondisi pasar

Bagian **Berita & kondisi pasar** di kolom kanan (tab **Manual**, dan `GET /api/quant/news?symbol=...`) mengumpulkan data dari sumber gratis tanpa API key:

| Sumber | Isi | Disimpan |
|---|---|---|
| Kalender ekonomi minggu ini (feed JSON ForexFactory) | Jam, mata uang, dampak, perkiraan, angka sebelumnya | 30 menit |
| CoinGecko | Perubahan market cap kripto 24 jam, dominasi BTC, koin trending, BTC dan ETH 24 jam | 5 menit |
| Crypto Fear & Greed (alternative.me) | Indeks 0–100 | 30 menit |
| RSS CoinDesk, Cointelegraph, Decrypt, FXStreet, dan Google News (makro, teknologi & AI) | Judul berita | 10 menit |

Setiap judul diberi topik dari daftar kata kunci: **influencer & tokoh**, **teknologi**, **AI**, **blockchain & kripto**, **regulasi**, **bank sentral & suku bunga**, **makro**, **geopolitik**, dan **komoditas**. Nadanya diberi -1 sampai +1 dari daftar kata positif dan negatif. Topik yang relevan dengan simbol diberi garis tepi: emas membaca komoditas, bank sentral, makro, dan geopolitik, sedangkan BTC membaca blockchain, influencer, dan regulasi. Mood keseluruhan (risk-on, netral, atau risk-off) diambil dari Fear & Greed, market cap kripto, dan nada berita. Daftar kata tidak paham sindiran atau konteks, jadi nada hanya petunjuk, bukan sinyal. LLM membaca judulnya langsung.

MT4 tidak bisa mengirim berita: MQL4 tidak punya akses ke tab News atau kalender terminal. Yang diambil dari MT4 adalah **kondisi pasar** dari harganya: ramai, normal, atau sepi (range 10 bar terakhir dibanding sebelumnya), gerak 30 bar, dan spread dibanding range bar. Ada peringatan bila spread lebih dari separuh gerak bar.

Kalender ini juga dipakai filter berita pada **Usulan kuantitatif**: entry dilewati 30 menit sebelum dan sesudah berita berdampak besar untuk mata uang simbol. Ini berlaku otomatis bila `TRADE_NEWS_FILE` kosong. Matikan dengan `TRADE_NEWS_AUTO=0`. Sumber yang gagal tetap memakai salinan terakhirnya, dan cache di `addons/trading/data/news/` bertahan setelah restart. Tombol **Muat ulang** memaksa semua sumber diambil lagi, dan dari luar mesin ini tombol itu butuh token.

## LLM trading

Satu model dipakai untuk semua bagian trading. Pilih model di kotak **LLM trading** pada Simulasi live. Daftarnya berisi model yang sedang dilayani setiap provider di halaman Router, dikelompokkan per provider, dengan model yang baru dipakai di atas. Daftar ini disimpan 5 menit, dan tombol **Muat ulang daftar** mengambilnya lagi. Pilihan **Default Router** memakai model default halaman Router atau `DEFAULT_MODEL`, tapi hanya bila model itu masih dilayani. Model yang tidak ada di daftar ditolak saat simulasi atau forward test dimulai, jadi id lama di `.env` tidak lagi gagal di tengah jalan dengan "not found". Setelan disimpan di `addons/trading/data/llm.json`, dan `TRADING_LLM_MODEL` bisa mengisinya dari `.env`.

| Dipakai di | Cara kerja |
|---|---|
| Simulasi live | Aturan **LLM**: posisi virtual sendiri tiap siklus |
| Forward test (bot demo) | **LLM menyetujui**: basket hanya dibuka bila LLM memilih sisi yang sama dengan ensemble. **LLM memutuskan**: LLM yang memilih BUY, SELL, atau lewati |

Di forward test, LLM hanya memilih sisi. Lot, stop, target, penolakan akun riil, batas rugi 2%, dan batas waktu tetap berlaku. Kalau LLM tidak tersedia, basket dilewati, tidak dibuka tanpa LLM. Alasan LLM tercatat di setiap basket. Setelannya ada di `GET`/`POST /api/quant/llm` (`model`, `sim_enabled`, `max_calls`, `forward_mode`). `POST /api/quant/forward/start` juga menerima `llm_mode`.

Semua panggilan lewat klien yang sama dengan chat, jadi rotasi akun Router berlaku. Tokennya tercatat di halaman Router dengan sesi `trading-sim` atau `trading-forward`. Satu siklus 30 detik berarti sampai 120 panggilan per jam, jadi pilih model murah dan pasang harganya di Router supaya biayanya terlihat. Belum ada bukti LLM ini punya keunggulan. Bandingkan barisnya dengan lempar koin dan matematika gabungan, minimal 100 trade.

## Otak trading dan LLM Analyst Trade

**Jam server.** MT4 mencap harga dan batang dengan jam server (MetaQuotes-Demo: UTC+2, UTC+3 saat musim panas Eropa), sedangkan jam komputer dalam UTC. Selisihnya diukur dari harga terakhir EA (`memory.clock_offset`): EA mengirim harga hanya saat berubah, dicap jam server saat itu, dan bridge mencatat kapan harga itu tiba, jadi selisihnya tepat bahkan saat pasar tutup. Tanpa EA, aturan jam yang ditemukan saat menyejajarkan riwayat PAXG yang dipakai. Otak, analis, auto trade, dan simulasi membaca batang pada "sekarang" di jam server. Label untuk LLM (`time_utc`, waktu lilin, sesi, jam New York di tabel musiman) tetap UTC. Sebelum 15 Desember 2026, "sekarang" diambil dari jam komputer, sehingga dua jam batang terakhir dianggap belum tutup dan setiap keputusan langsung membaca masa lalu. Rencana lama di jurnal analis juga dinilai di batang dua jam sebelum rencana dibuat, jadi rencana itu diikuti ulang sekali di batang yang benar.

Panel **LLM Analyst Trade** di kolom kanan (tab **AI trade**) memberi rencana trade lengkap dengan entry, **SL**, dan **TP**. Rencana ini **tidak dieksekusi**. **Isi tiket** menyalinnya ke tiket order (lot dihitung dari setelan risiko), lalu Preview dan konfirmasi tetap berlaku seperti biasa. Di chart, rencana yang masih berjalan digambar sebagai garis Analyst entry, SL, dan TP.

Di belakangnya ada tiga lapis:

1. **Memori** (`addons/trading/quant/memory.py`). Setiap bar M15, M30, H1, atau H4 yang sudah tutup disimpan bersama 109 ukuran:
   - tiga candle terakhir (badan, sumbu, range dalam ATR);
   - gerak 1 sampai 55 bar, jarak ke EMA 9 sampai 200 dan kemiringannya, RSI, stochastic, Bollinger, perubahan volatilitas;
   - high/low 20, 50, dan 100 bar, open/high/low hari ini dan kemarin;
   - 14 ukuran matematika gabungan, volume tick, jam, hari, sesi yang buka;
   - berita high-impact untuk mata uang simbol itu (berapa jam ke rilis berikutnya, berapa jam sejak rilis terakhir, berapa banyak yang dekat);
   - spread dan mood berita kalau direkam simulasi live;
   - stochastic %D dan histogram MACD;
   - **level harga** (10 ukuran): jarak ke pivot harian, posisi di pita Camarilla, berapa bagian leg terakhir yang sudah terkoreksi, arah dan besar leg itu, jarak ke level Fibonacci terdekat, umur swing, ruang ke zona confluence di atas dan di bawah, dan kekuatan zona tempat harga berdiri;
   - **jam pasar dan kalender** (9 ukuran): jam New York, jam ke berapa sejak London dan New York buka, kedekatan ke rollover, posisi dalam bulan, akhir bulan, fase bulan;
   - **musiman dan siklus** (5 ukuran): apa yang dilakukan jam berikutnya di hari-hari sebelumnya (arah dan lebar), dan fase serta kekuatan siklus terkuat di 128 bar terakhir.

   Untuk setiap bar dicatat juga apa yang terjadi pada **24 rencana**: BUY atau SELL, SL 1, 1,5, atau 2 ATR, TP 1, 1,5, 2, atau 3 ATR. Rencana dibuka di harga close (ask untuk BUY, bid untuk SELL), dan dicatat mana yang kena duluan, TP atau SL, dibaca dari bar M5 di dalamnya. Kalau keduanya kena di satu bar M5, yang dihitung SL, jadi memori tidak pernah memoles hasil. Sumbernya semua bar M5 yang pernah dikirim EA (`addons/trading/data/bars/`), jadi memori bertambah sendiri setiap hari selama server trading dan EA hidup.
2. **Jaringan saraf** (`addons/trading/quant/neural.py`, numpy murni).
   - Lima jaringan dengan dua lapis tersembunyi. Ukurannya ikut tumbuh bersama memori: 64-32 neuron di bawah 3.000 bar, 128-64 di bawah 20.000, lalu 256-128.
   - Setiap jaringan menebak, untuk ke-24 rencana sekaligus, peluang kena TP dulu, kena SL dulu, atau habis waktu. Dari situ dihitung nilai harapannya dalam ATR setelah spread.
   - Urutan waktu tidak pernah diacak. 70% bar terlama untuk belajar, 15% berikutnya untuk menghentikan belajar sebelum ia menghafal, mengkalibrasi peluang, dan memilih **ambang masuk**. 15% bar terbaru adalah **ujian** yang tidak pernah dipakai memilih apa pun.
   - Bar yang lebih baru berbobot lebih besar saat belajar (half-life 35% memori, bar tertua tetap berbobot minimal 0,15), jadi otak mengikuti pasar sekarang tanpa melupakan yang lama. Bobot tiap jaringan dirata-ratakan sepanjang pelatihan (Polyak averaging) dan rata-rata itulah yang dipakai menjawab: lebih stabil dari langkah terakhir yang berisik. Learning rate naik perlahan lalu turun mengikuti kosinus, gradien dipotong, dan label dihaluskan sedikit supaya jaringan tidak pernah 100% yakin.
   - Kalibrasi peluang memakai temperatur yang dicari kontinu (golden section) di data validasi. Ujian juga melaporkan **Brier** dan **ECE** (seberapa jujur p_target) serta **t-stat** dan batas bawah rata-rata hasil.
   - Ambang masuk perlu dipilih karena memilih yang terbaik dari 24 rencana selalu terlihat bagus. Ambang diambil di titik yang memaksimalkan **batas bawah total profit** pilihan otak di data validasi (jumlah trade × (rata-rata − 1 standar error)), bukan rata-rata semata: ambang dengan sedikit trade yang kebetulan untung punya batas lebar dan tidak menang.
   - Otak **lulus** hanya kalau di ujian ia untung, mengalahkan "selalu rencana yang sama" (rencana terbaik di data latih, yang menangkap tren yang kebetulan berlanjut), mengalahkan acak, dan peluangnya lebih tepat dari frekuensi dasar.
   - Tiga kelompok ukuran baru (level harga, jam pasar, musiman dan siklus) bersifat pilihan. Menambah rumus di memori yang pendek kebanyakan menambah cara untuk salah, jadi otak dilatih lima kali dengan susunan berbeda dan memakai yang paling tepat menebak data validasi. Susunan yang lebih kaya harus mengalahkan ukuran dasar dengan selisih log loss minimal 0,002. Ujian diambil sesudah pilihan itu, di bar yang tidak ikut memilih. Panel **Otak neural** menampilkan kelompok mana yang dipakai.
   - Sesudah ujian, jaringan dilatih ulang di seluruh memori.
3. **Pembanding** (`addons/trading/quant/brain.py`):
   - 40 momen paling mirip di masa lalu, beserta hasil rencana BUY dan SELL terbaik setelahnya (juga khusus di sesi yang sama). Jaraknya menimbang tiap ukuran menurut seberapa besar jaringan mengandalkannya (norma bobot lapis pertama), dan hasilnya juga dirata-ratakan dengan kernel Gaussian pada jarak, jadi momen yang paling mirip paling berbicara (`weighted_p_target`, `weighted_avg_r_atr`);
   - tabel kondisi untuk rencana acuan SL 1,5 / TP 2 ATR: per sesi, per jam, per hari, dan dekat atau jauh dari berita besar.

**LLM Analyst** (`addons/trading/quant/analyst.py`) membaca semua itu, ditambah candle terakhir, berita, dan **jurnal rencananya sendiri**. Jurnal itu yang membuatnya belajar lintas run dan restart:
- Setiap rencana diikuti di bar M5 sampai kena TP, kena SL, atau habis waktu.
- Saat ia memilih tunggu, rencana terbaik otak di momen itu juga diikuti, jadi kelihatan kapan menunggu itu benar dan kapan ia melewatkan yang menang.
- Aturannya: ambil arah hanya kalau minimal dua dari tiga (EV otak, situasi mirip, kondisi sekarang) condong ke arah yang sama, dan jangan masuk 30 menit sebelum rilis high-impact.
- Prompt-nya juga membawa **kalibrasi kepercayaannya sendiri** (`my_calibration`): tingkat kena TP per pita confidence, skor Brier, dan vonis seperti "terbalik" bila rencana paling yakin justru paling sering gagal, plus target rate yang disusutkan (posterior Beta(2,2)) supaya rekor 2 dari 2 tidak dibaca 100%.

Cara melatihnya lewat simulasi live:
1. Pilih **Gaya: Harian** (H1 atau M15), centang **Otak neural ikut**, nyalakan LLM, lalu mulai.
2. Setiap bar tutup:
   - kandidat **Jaringan saraf (otak)** ikut trade dengan SL/TP pilihannya;
   - LLM menulis rencana ke kartu Analyst, dan posisinya memakai SL/TP rencana itu;
   - spread dan mood bar itu disimpan untuk pelatihan.
3. Otak dilatih ulang otomatis di latar setiap 3 jam kalau ada bar baru yang sudah punya hasil.
4. Tombol **Latih ulang sekarang** melatih di luar jadwal itu.
5. **Belajar dari waktu ke waktu** menunjukkan hasil ujian setiap pelatihan, jadi kelihatan apakah otak membaik seiring memori bertambah.

Yang perlu diketahui:
- **Kalender berita.** Kalender ForexFactory hanya memberi minggu ini, jadi setiap minggu yang diambil disimpan ke `addons/trading/data/news/calendar-archive.json`. Ukuran berita baru dipakai jaringan setelah arsip menutup minimal 30% memori. Sebelum itu baris "sekarang", yang punya data berita, terlihat sangat beda dari semua baris yang dipelajari, dan tebakannya jadi liar. Selama itu berita tetap dibaca LLM langsung.
- **Ukuran memori.** Dengan history M5 sekitar 3 minggu, H1 baru punya sekitar 370 bar dengan hasil. H4 belum cukup (butuh 300).
- **Hasil di data asli (10 November 2026).** M15 belum lulus. Ia untung di ujian, tapi peluangnya belum lebih tepat dari frekuensi dasar. H1 tidak menemukan ambang yang untung, jadi sangat pemilih.
- **Dengan ukuran baru (11 November 2026, 29 hari data XAUUSDcheck).** Di M15 otak memilih level harga dan jam pasar (log loss validasi 0,967 lawan 0,984 dengan ukuran dasar) dan membuang musiman dan siklus. Di H1 ia memilih level harga saja (1,047 lawan 1,052). Ujiannya tetap belum lulus di kedua timeframe: tebakan validasi membaik, bukti untung belum ada.
- **Otak lama dilatih ulang sendiri.** Otak yang dilatih sebelum ukuran ini ada tidak bisa menjawab untuk memori yang baru. Begitu ditanya, ia melatih ulang di latar (M15 sekitar 20 detik) dan panel mengatakannya.
- **Hasil di data buatan.** Di data buatan yang naik setiap pagi London, otak lulus dengan +0,3 sampai +1,6 ATR per trade, dan hanya mau BUY di jam itu. Artinya otak bisa menemukan pola kalau polanya memang ada. Apakah XAUUSD punya pola seperti itu, hanya ujian yang bisa menjawab.
- **Lokasi data.** Semua ada di `addons/trading/data/brain/`: model `<simbol>-<tf>.npz`, ringkasan `<simbol>-<tf>.json`, konteks live, dan jurnal `analyst-<simbol>.json`. `TRADING_BRAIN_DIR` memindahkannya.

API: `GET /api/quant/brain?symbol=&timeframe=`, `POST /api/quant/brain/train`, `GET /api/quant/analyst?symbol=`, `POST /api/quant/analyst/run` (satu panggilan model).

## Checklist trader: level, waktu, siklus, dan matematika risiko

Sebelum memilih arah, LLM trading (di simulasi live, di Analyst, dan di auto trade) membaca checklist yang sama dengan yang digambar di panel **Level, waktu & siklus**. Semua dihitung dari bar yang sudah tutup, jadi tidak ada yang mengintip ke depan. Level adalah zona untuk bertindak, bukan ramalan.

**Level harga** (`addons/trading/quant/levels.py`)

- **Fibonacci** dari leg swing terakhir yang sudah selesai. Retracement uptrend `High − (High − Low) × rasio` untuk 0,236, 0,382, 0,5, 0,618, 0,786. Ekstensi `Low + (High − Low) × rasio` untuk 1,272, 1,618, 2,618. Downtrend dicerminkan. Swing baru diakui setelah harga berbalik 3 ATR darinya (zigzag), jadi puncak tidak pernah ditebak.
- **Pivot** dari high, low, dan close hari trading sebelumnya, empat jenis: Klasik (`P = (H+L+C)/3`, `R1 = 2P − L`, `S1 = 2P − H`, `R2 = P + (H−L)`, `S2 = P − (H−L)`, `R3 = H + 2(P−L)`, `S3 = L − 2(H−P)`), Fibonacci (`P ± 0,382 / 0,618 / 1,0 × (H−L)`), Camarilla (`C ± (H−L) × 1,1/4` dan `× 1,1/2`), dan Woodie (`P = (H+L+2C)/4`).
- **Hari trading** dihitung dari 17:00 ke 17:00 New York, bukan hari UTC. Itu high, low, dan close yang dipakai pasar, dan batasnya ikut bergeser saat daylight saving.
- **Zona confluence.** Level yang berjarak kurang dari 0,25 ATR digabung jadi satu zona. Kekuatannya 1 sampai 4: berapa *jenis* level yang bertemu di situ (pivot, Fibonacci swing, range kemarin dan minggu lalu, angka bulat). Empat rumus pivot berasal dari tiga angka yang sama, jadi dua pivot yang berimpit dihitung satu. Zona kuat berarti 2 jenis atau lebih, misalnya Fibo 61,8% berimpit dengan S1.

**Waktu** (`addons/trading/quant/cycles.py`)

- **Jam pasar** dibaca dari jam tiap kota: pembukaan Sydney, Tokyo, London, New York, menit rilis data AS (08:30 New York), pembukaan bursa saham AS (09:30), fix emas LBMA (10:30 dan 15:00 London), fix London 16:00, dan rollover 17:00 New York. London buka 07:00 UTC di musim panas dan 08:00 UTC di musim dingin. Beberapa minggu tiap Maret dan musim gugur, London dan New York terpaut 4 jam, bukan 5, dan panel menyebutnya.
- **Kebiasaan tiap jam.** Bar dikelompokkan per jam New York. Tiap jam punya rata-rata gerak dalam ATR, t-statistik, p-value, dan lebar bar dibanding rata-rata. Dua puluh empat jam berarti dua puluh empat percobaan, jadi p-value dikoreksi (Benjamini-Hochberg) dan satu jam baru dihitung sebagai temuan bila q di bawah 0,10. Lebar bar per jam itu nyata dan stabil. Arahnya jarang lolos uji, dan panel mengatakannya.
- **Siklus.** Periodogram dari return 128 bar terakhir. Yang dipakai return, bukan harga: spektrum harga random walk selalu memuncak di periode terpanjang dan terlihat seperti siklus padahal bukan. Siklus baru dipakai kalau lolos uji Fisher g dan uji acak-ulang (199 kali mengacak urutan return), dua-duanya di bawah 5%. Kalau lolos, fasenya memberi arah sekarang dan jarak ke puncak dan lembah berikutnya.
- **Waktu Fibonacci.** Jumlah bar sejak swing terakhir dan hitungan Fibonacci terdekat (8, 13, 21, 34, ...). Hitungan ini ditampilkan tapi tidak diuji sendiri; otak menilainya lewat umur swing.
- **Kalender lambat.** Posisi dalam bulan, akhir bulan, dan fase bulan ikut diukur, tapi otak baru membacanya setelah memori mencakup 90 hari. Di bawah itu "tanggal" hanya jam yang terus naik dan akan mengajari otak tren beberapa minggu itu.

**Matematika risiko** (`addons/trading/quant/riskmath.py`)

- Dasar: ukuran posisi `(modal × %risiko) / (jarak SL × nilai per poin)` yang dibulatkan ke bawah, R:R, win rate impas `1/(1+RR)` dan `(1+biaya)/(1+RR)` dengan spread, expectancy, Kelly, drawdown dan `Recovery = DD/(1−DD)`, nilai pip, margin, compounding.
- Yang membuat akun bertahan: win rate dari sedikit trade diganti angka hati-hati (posterior Beta, rata-rata dikurangi satu simpangan), Kelly dihitung setengah dari angka hati-hati itu dan dibatasi 2%, peluang rugi beruntun dihitung eksak, dan risk of ruin diselesaikan dari persamaan gambler's ruin untuk menang dan kalah yang tidak sama besar.
- Rata-rata hasil diuji dengan t-test. Kalau beberapa aturan dicoba sekaligus, p-value dikoreksi (Šidák), jadi "terbaik dari 12" dinilai sebagai terbaik dari 12.
- `GET /api/quant/riskmath?win_rate=0.45&rr=2&risk_pct=1&trades=100` memberi semua angka itu. Panel punya **Kalkulator risiko** yang memakainya.

**Cara LLM belajar dari checklist** (`addons/trading/quant/playbook.py`)

1. Prompt membawa blok `levels` (zona di atas dan di bawah harga, ruang ke zona kuat, leg Fibonacci, pivot), `time` (jam, event berikutnya, kebiasaan jam ini, siklus bila lolos uji), dan `plan_math` (R:R, tingkat TP yang baru impas, selisih peluang otak dari titik itu).
2. Setiap rencana dan setiap posisi simulasi diberi **tag kondisi**: bagian hari, masuk "dari zona" atau "menuju zona dekat" atau di "ruang terbuka", searah atau melawan pivot, searah atau melawan leg dan sedalam apa koreksinya, searah atau melawan siklus.
3. Prompt berikutnya membawa `my_record_like_now`: hasil rencana lama yang dibuat di kondisi yang sama dengan sekarang, misalnya "sell menuju zona dekat: 0 dari 4 kena TP". `my_math` memberi catatannya dalam R berikut t-test, jadi beberapa kemenangan tidak dibaca sebagai keahlian.
4. Setiap rencana dibaca ulang dan diberi **peringatan** di kartu Analyst: spread lebih dari 15% jarak stop, P(TP) otak tidak di atas titik impas, zona kuat menghalang sebelum target, stop tepat di depan zona, jam rollover, menit data AS, atau posisi menginap akhir pekan. Peringatan tidak memblokir apa pun. Kodenya ikut jadi tag, jadi jurnal menunjukkan berapa harga mengabaikannya.

Di panel: tombol **Level** di atas chart menggambar zona (pita untuk zona kuat, garis tipis untuk level tunggal) dan empat pita sesi di tepi atas chart. Panel **Level, waktu & siklus** memakai timeframe yang dipilih di kartu Analyst. Kartu Analyst menampilkan TP impas, selisih dari impas, EV dalam R, setengah Kelly, peringatan, dan tag. Di bawahnya ada catatan per kondisi. Simulasi live menampilkan tabel **Per kondisi saat masuk** untuk aturan yang dipilih dan satu baris signifikansi.

API: `GET /api/quant/considerations?symbol=&timeframe=` (M5 sampai H4). Agent chat membacanya lewat `trading_snapshot(symbol=..., sections=["levels"])`.

## Laporan walk-forward di data harian

```bash
python -m addons.trading.quant.wf_report --symbol XAUUSD      # sekitar 5 detik, hanya paper
```

Membaca `addons/trading/data/bars/XAUUSD1440.csv` dan menguji jaringan harian (`forecast.oos_predictions`): tiap prediksi dibuat oleh jaringan yang dilatih hanya dengan hari yang hasilnya sudah diketahui saat itu. Laporannya (`reports/trading/walkforward-XAUUSD-D1-<tanggal>.md` dan `.json`) berisi, per horizon 1 dan 5 hari:

- hit rate melawan tebakan konstan terbaik, dengan interval 99% dan p-value binomial eksak;
- skor Brier melawan "selalu tebak base rate", dan hit rate per refit, supaya satu periode beruntung tidak membawa rata-ratanya;
- untuk horizon 1 hari, P&L dari memperdagangkan sinyalnya (long di atas 0,52, short di bawah 0,48) dengan biaya 2 bps tiap ganti posisi, dibanding buy-and-hold dan dua aturan sederhana (arah kemarin, momentum 20 hari). Sharpe diberi interval block-bootstrap, dan uji permutasi mengocok sinyal ke hari acak untuk bertanya seberapa sering kebetulan saja sebaik itu.

Vonisnya **EDGE** hanya bila hit rate, interval Sharpe, dan uji permutasi sepakat. Dua horizon diuji, jadi satu lolos adalah petunjuk untuk dikonfirmasi di data baru, bukan bukti. Hasil 2026-11-12 pada 2048 hari: **tidak ada edge** (1 hari: 51,9% melawan tebakan konstan 53,3%; Sharpe long/short 0,25 melawan buy-and-hold 0,82; Brier lebih buruk 8,5% dari base rate, jadi jaringan terlalu yakin). Itu cocok dengan yang dikatakan prompt analis.

## Kartu bagikan

Tombol **Bagikan** di setiap posisi terbuka dan riwayat trade, **Bagikan portofolio** di atas tabel, dan **Bagikan hasil** di simulasi membuat kartu PNG 1080×1350 seperti di exchange: simbol, LONG/SHORT, profit besar, grafik harga atau kurva P/L, dan rinciannya. Ada tiga gaya (Gelap, Neon, Terang) dan pilihan **Sembunyikan nominal**, yang menyembunyikan angka uang dan hanya menampilkan persen atau hasil. Kartu dibuat di browser dan baru keluar dari halaman saat kamu menekan Unduh, Salin, atau Bagikan.

## Forward test demo

`POST /api/quant/forward/start` dengan `{"symbol": "...", "minutes": 30}` menjalankan ensemble scalp dengan posisi sungguhan: 5 posisi 0,01 lot tiap 30 detik, dengan SL dan TP. Status ada di `GET /api/quant/forward/status`, dan `POST /api/quant/forward/stop` menghentikannya. Tiap basket dicatat di `addons/trading/data/forward/`.

Runner ini mengirim order tanpa konfirmasi, jadi ia menolak akun riil, berhenti sendiri di batas waktu (paling lama 120 menit), saat rugi 2% ekuitas awal, atau setelah 3 kali gagal berturut-turut. Posisi lain tidak disentuh.

## Auto trade: otak dan LLM mengirim order, trailing stop sebagai jalan keluar

Panel **Auto trade** (`addons/trading/quant/autotrade.py`) membuat otak neural, atau LLM Analyst, membuka order sungguhan di akun yang terhubung. Satu simbol, satu timeframe intraday (M15 sampai H4), satu posisi sekaligus.

Cara kerjanya:
- Di setiap bar yang tutup, otak ditanya (`brain.analyse`). Mode **Otak neural** mengambil rencana terbaik otak bila otak mau masuk. Mode **LLM Analyst** menanyai LLM dengan bukti yang sama seperti tombol Analisa sekarang, dan memakai sisi, stop, target, dan `trail_atr` jawabannya. Mode **Otak & LLM sepakat** hanya masuk bila keduanya memilih sisi yang sama. Mode **Model Rust** memakai rencana yang dipilih pohon Rust, dan hanya bila model itu sudah lulus ujiannya (lihat Pelatih Rust di bawah); tanpa itu start ditolak dengan alasannya. Ia membaca memori bar yang baru tutup dan membawa ATR-nya sendiri, jadi tidak butuh otak numpy yang sudah dilatih. Mode **Model Rust & LLM sepakat** menanyai LLM hanya saat model Rust mau masuk, dan masuk hanya bila LLM menyebut sisi yang sama; stop dan targetnya tetap rencana Rust (peluang menangnya milik rencana itu) dan LLM diberi tahu peluang terkalibrasi dan batas bawahnya. Mode ini butuh model Rust yang lulus dan otak numpy yang sudah dilatih (bahan bacaan LLM). Mode **Dewan 12 analis** memakai putusan ronde dewan di bar itu dengan SL 1,5 ATR dan level target 2 ATR, dan hanya setelah rekor simulasi dewan lolos 10/3 (lihat bagian Dewan 12 analis LLM di bawah). Mode ini tidak butuh otak numpy yang sudah dilatih.
- Order dikirim dengan **SL asli di terminal dan tanpa TP**. Level target hanya mempersenjatai trailing: begitu harga menyentuhnya, SL dikunci `lock_atr` ATR di belakang target (bawaan 0,3), lalu mengikuti harga terbaik sejauh `trail_atr` ATR (bawaan 1,0) dan tidak pernah dilonggarkan. Tiap pergeseran dikirim ke terminal lewat `modify`. Posisi ditutup oleh SL saat harga berbalik, atau oleh runner saat waktu tahan habis.
- Matematika trailing ada di `addons/trading/quant/trail.py`, dan dipakai sama persis di simulasi live (isian **Trailing × ATR** di gaya Harian, untuk posisi otak dan LLM) dan di jurnal Analyst: rencana dengan `exit_style: trail` diikuti di bar M5 dengan aturan yang sama, dan selesai dengan status `trail`. Jadi yang dipelajari LLM dari jurnalnya adalah gaya keluar yang benar-benar dipakai.
- Batas yang tidak bisa dilepas: akun live ditolak kecuali **izinkan akun live** dicentang saat mulai; lot paling besar 1; berhenti sendiri di batas jam, saat rugi hari ini menyentuh **rugi harian maks. %** dari ekuitas awal hari, saat lebih dari **rugi maks. dari 10 transaksi** (bawaan 3, 0 mematikannya) dari 10 transaksi terakhir run itu rugi (10 transaksi, paling banyak 3 rugi; posisi yang masih terbuka diurus sampai tutup dulu, dan run yang dimulai lagi menghitung dari nol), atau setelah 3 order ditolak berturut-turut. Keputusan otak dibaca dari memori bar yang baru tutup (`fresh`), bukan dari memori bar sebelumnya yang masih dipakai panel selagi yang baru dibangun. Posisi yang bukan dibukanya tidak disentuh, dan posisinya sendiri ditutup saat run berhenti.
- API: `POST /api/quant/auto/start` (`symbol`, `timeframe`, `mode`, `lots`, `trail_atr`, `lock_atr`, `max_daily_loss_pct`, `max_losses_of_10`, `max_hours`, `allow_live`), `POST /api/quant/auto/stop`, `GET /api/quant/auto/status`. Log per run di `addons/trading/data/autotrade/`, dan tiap order serta penutupan masuk jurnal trade dengan `source: auto`.

Otak harus sudah dilatih untuk simbol dan timeframe itu; kalau belum, start memulai pelatihan di latar dan minta coba lagi. Mulai dari akun demo dan lot kecil: ujian otak di data asli belum lulus, dan trailing di akun sungguhan menanggung slippage yang tidak ada di simulasi.

## Dewan 12 analis LLM, guru Claude

Kartu **Dewan 12 analis, guru Claude** di tab **AI trade** (`addons/trading/quant/council.py`) menanyai dua belas kursi LLM setiap kali bar tutup. Semua kursi memakai model LLM trading yang sama (yang dipilih di kotak LLM pada Simulasi live), tetapi tiap kursi hanya membaca satu bagian bukti. Dengan begitu dua belas panggilan memberi dua belas sudut pandang, bukan satu jawaban yang diulang.

| Kursi | Yang dibaca |
|---|---|
| Tren | 24 candle terakhir, gambaran harian (D1), momentum |
| Pembalikan | 12 candle, level harga, gambaran harian |
| Level harga | pivot, Fibonacci, rentang kemarin, angka bulat, 6 candle |
| Waktu dan sesi | jam, hari, sesi, musiman yang lolos uji, 6 candle |
| Berita | suasana berita dan rilis berdampak tinggi |
| Makro | real yield, breakeven, dolar, VIX, S&P 500, posisi COT (emas dan perak saja), gambaran harian |
| Kuant | peluang dan nilai harapan tiap rencana dari otak neural, beserta ujiannya |
| Model candle | prakiraan satu jam ke depan dari model candle, beserta ujiannya |
| Momentum | gerak 1 sampai 24 bar dalam ATR, RSI 14, jarak ke EMA 20 dan 50 |
| Sejarah mirip | hasil setelah situasi paling mirip, kondisi sesi, rezim |
| Manajer risiko | level harga, matematika rencana, rilis berdampak tinggi |
| Pembantah | 6 candle, rencana terbaik otak, suasana berita, gambaran harian |

Kursi yang bagiannya kosong (misalnya belum ada model candle, atau otak belum dilatih) tidak ditanya dan tidak memakai panggilan.

### Claude sebagai guru

Di ronde yang sama Claude ikut menganalisa, lewat Claude Code yang dijalankan tanpa layar di laptop ini (`claude -p`, `ClaudeCliTrader` di `quant/claude_bridge.py`). Panggilan ini tanpa tool, tanpa MCP, tanpa sesi tersimpan, dan tanpa variabel `CLAUDE*` milik sesi yang menyalakan server. Claude membaca semua bukti yang dibaca kursi-kursi, baik data grafik maupun berita gratis, termasuk jadwal rilis besar saat berita kosong. Jawabannya berisi empat bagian:

1. **Putusannya sendiri.** Claude memberi peluang beli dan peluang jual, menghitung nilai harapan tiap sisi (peluang × TP/SL dikurangi peluang kalah dan spread), lalu mengambil sisi hanya bila nilai harapannya di atas 0,05 R dan peluangnya di atas titik impas. Claude juga menyimpan aturannya sendiri (paling banyak 6) dan mengubahnya bila putusannya rugi.
2. **Kunci jawaban.** Untuk tiap kursi: jawaban yang seharusnya keluar dari fakta yang dibaca kursi itu saja, kalau dibaca seperti Claude membacanya. Claude diberi tahu fakta apa saja yang dibaca tiap kursi (`seat_lenses.<kursi>.reads`, misalnya kursi level hanya melihat 6 candle terakhir), dan kuncinya memakai aturan yang sama dengan kursi: tingkat yakin adalah peluang target kena sebelum stop, dan sisi hanya diambil bila peluang itu di atas titik impas (`exits.break_even_win_rate`). Claude juga melihat aturan tiap kursi (`seat_lenses.<kursi>.rules`) dan kuncinya tidak boleh melawan aturan yang ia biarkan berlaku: bila ia membaca bukti sebuah kursi berbeda dari aturannya, aturan itu yang diperbaiki, lalu kunci mengikuti aturan yang sudah diperbaiki. Sebelumnya kunci di tepi titik impas sering melawan aturan yang Claude tulis sendiri (misalnya aturan makro "paling tinggi 0,43" lalu kunci jual 0,45), sehingga kursi yang patuh justru dihitung beda.
3. **Pelatihan.** Claude meninjau ronde-ronde terakhir yang kursinya berbeda dari kunci, dan menulis atau memperbaiki satu aturan umum untuk tiap kursi yang berbeda. Kursi yang paling jarang sama didahulukan. Aturan itu masuk ke prompt kursi di bar berikutnya (`coach_notes`). Tiap kursi menyimpan paling banyak 3 aturan, satu aturan paling panjang 300 huruf (yang lebih panjang dipotong di batas kata dan diberi tanda … supaya Claude menulisnya ulang), paling banyak 6 perubahan per ronde, dan semua perubahan dicatat. Buku aturan berlaku untuk satu simbol di semua timeframe: aturan membaca sebuah sudut pandang tidak bergantung pada timeframe, jadi aturan yang diajarkan di M15 tetap dipakai di H1.
4. **Suara Claude tidak dihitung.** Dewan harus sampai ke putusan Claude dengan sendirinya. Kalau suara Claude ikut dihitung, dewan otomatis terlihat mirip, dan di versi final tanpa Claude cara memutuskannya akan berubah.

Tiap ronde langsung dibandingkan dengan Claude: putusan dewan dengan putusan Claude, dan tiap kursi dengan kunci untuk kursinya. Kursi grafik (sepuluh kursi) dan kursi berita dan makro dihitung terpisah. Kartu menampilkan kemiripan 24 ronde terakhir. Dewan disebut **mirip 100%** bila putusannya sama dengan Claude di 24 dari 24 ronde terakhir (sehari penuh di H1). Selama belum, perulangannya jalan terus setiap bar, berapa hari pun. Bila lebih dari 3 dari 10 ronde terakhir berbeda, bobot dipercepat (lihat di bawah) dan Claude diminta mengubah lebih banyak kursi. Ronde yang kursinya kurang dari kuorum tidak dibandingkan. Putusan dewan dibandingkan dengan **kunci Claude yang dihitung dengan cara dewan**: suara bersih berbobot dari kunci kursi-kursi yang menjawab, dengan ambang 0,2 dan kuorum yang sama. Dewan yang semua kursinya memberi jawaban sesuai kunci pasti sampai ke putusan itu, jadi mirip 100% memang bisa dicapai. Putusan Claude sendiri tetap dicatat di sebelahnya dan dinilai dengan hasil pasar. Sebelum 2026-12-16 dewan dibandingkan dengan putusan Claude sendiri. Di 6 dari 37 latihan, Claude memilih jual dengan peluang tipis padahal kuncinya sendiri hanya berjumlah -0,10 sampai -0,16, putusan yang tidak mungkin dicapai dewan mana pun, dan pilihan tipis Claude secara keseluruhan benar 2 dari 8. Bila putusan Claude sendiri berbeda dengan hitungan kuncinya, kartu menampilkan keduanya dan ronde itu masuk tinjauan Claude: kuncinya terlalu lemah, atau putusannya lebih tipis dari buktinya. Ambang dewan tidak diubah.

Ini versi sekarang. Di versi final Claude dimatikan (centang **Claude jadi guru**, atau `TRADING_COUNCIL_CLAUDE=off`), dan otak serta LLM bekerja sendiri: aturan dari guru tetap dipakai, dan bobot dinilai dari hasil pasar. Kursi Claude butuh Claude Code yang terpasang dan masih login di laptop ini. Satu ronde memakai satu panggilan Claude (batas 180 detik). Biaya yang dilaporkan CLI adalah perkiraan dalam dolar: sekitar $0,04 untuk pesan kecil, lebih besar untuk prompt penuh. Panggilan ini memakai kuota akun Claude yang sama dengan sesi Claude Code lain. `TRADING_COUNCIL_CLAUDE_MODEL` memilih model lain untuk kursi ini.

Cara memutuskan:
- Tiap kursi menjawab beli, jual, atau tunggu, dengan tingkat yakin dan alasan singkat. Suara bersih adalah jumlah bobot × arah × yakin, dibagi jumlah bobot kursi yang menjawab. Dewan membeli bila suara bersih paling sedikit +0,20 dan menjual bila paling banyak −0,20. Di antara itu dewan menunggu, begitu juga bila kurang dari 8 kursi menjawab.
- Tiap ronde diikuti di batang M5 sebagai beli virtual di ask dan jual virtual di bid, dengan SL 1,5 ATR, TP 2 ATR, dan batas tahan timeframe itu (H1: 8 bar). Tiap kursi mendapat hasil sisi yang dipilihnya dalam R. Tunggu bernilai 0.
- Bobot belajar (Hedge): bobot dikali exp(learning rate × nilai), nilainya dibatasi ±2 dan rugi bisa dihitung dua kali, lalu dikembalikan ke rata-rata 1, dan 2% ditarik ke rata-rata supaya kursi yang sempat kalah masih bisa kembali. Kursi yang tidak menjawab tidak diubah. Di setiap ronde tiap kursi juga membaca rekornya sendiri.
- Tidak ada satu learning rate yang dipercaya begitu saja. Ada 24 buku bobot: empat learning rate (0,05; 0,15; 0,4; 1,0) × rugi dihitung sekali atau dua kali × tiga sumber belajar. Sumbernya: kunci Claude (+1 bila kursi sama dengan kuncinya, -1 bila beda), putusan Claude (+1 atau -1), dan hasil pasar (R sisi yang dipilih). Semua buku diputar ulang atas ronde yang tersimpan sesuai urutan waktu. Tiap ronde diputuskan dengan bobot yang dimiliki buku itu sebelum ronde tersebut, dan hasil pasar baru dipelajari setelah kedua transaksi virtualnya selesai. Jadi tidak ada buku yang dinilai dengan informasi yang belum ia punya saat itu.
- Selama Claude menjadi guru, buku dinilai dari berapa kali putusannya sama dengan Claude di 60 ronde terakhir. Tanpa Claude, buku dinilai dari R putusannya di 60 ronde selesai terakhir. Bobot yang dipakai adalah campuran semua buku, exp(0,5 × skor). Bila lebih dari 3 dari 10 ronde terakhir meleset (beda dari Claude, atau rugi tanpa Claude), campurannya bergerak dua kali lebih cepat (1,0). Tabel **Belajar: bobot dan learning rate** di kartu menampilkan buku dengan bagian terbesar.
- Rekornya jujur: di samping hasil dewan ada tiga pembanding di ronde yang sama, yaitu arah acak (rata-rata beli dan jual), selalu beli, dan selalu jual. Selama dewan belum mengalahkan ketiganya, keunggulannya belum terbukti.
- Gerbang order asli: auto trade mode **Dewan 12 analis** baru bisa dimulai setelah dewan punya minimal 10 transaksi simulasi selesai dengan paling banyak 3 rugi di 10 terakhir. Gerbang ini dicek lagi sebelum setiap order. Batas 10/3 milik run auto trade itu sendiri tetap berlaku untuk order aslinya.
- Tidak ada uji mundur LLM di data lama, karena model bisa saja sudah tahu harga lama. Hanya ronde yang ditanya langsung yang dihitung.

Jadwal dan biaya: satu ronde paling banyak 12 panggilan LLM trading, 6 sekaligus, dan satu panggilan Claude yang jalan sejak awal di thread sendiri, jadi Claude tidak menunggu kursi mana pun selesai. Biaya di judul ronde hanya biaya kursi LLM; biaya Claude ditulis terpisah di kartunya sebagai perkiraan dari CLI. Tiap kursi menunggu jawaban paling lama 150 detik, atau batas di setelan LLM bila lebih panjang. Model yang berpikir dulu memang selambat itu: `gemini-4-hydrogen` diukur 21 sampai 101 detik per jawaban (2026-12-15), dan empat panggilan sekaligus tidak lebih lambat dari satu. Dengan batas 25 detik milik simulasi, ronde pertama hanya mendapat 1 jawaban dari 12. Karena itu satu ronde bisa makan beberapa menit, dan beli serta jual virtual masuk di harga saat semua suara sudah terkumpul, seperti order yang baru bisa dikirim setelah itu. Sidang berjalan di latar (thread `trading-council`) setelah **Sidang tiap bar tutup** dicentang, 10 detik setelah bar tutup menurut jam server. Satu bar hanya disidangkan sekali, dan auto trade memakai ronde yang sama. Auto trade tidak menunggu ronde: selama dewan bersidang ia tetap mengurus posisinya dan membaca lagi setiap siklus, lalu masuk di harga saat putusan ada. Bila sidang belum dimulai (misalnya centang sidang dimatikan), auto trade memulainya di latar. Putusan yang belum ada 10 menit setelah bar tutup membuat bar itu dilewati. Bar yang sudah lewat lebih dari 10 menit saat dewan dinyalakan dilewati, begitu juga saat pasar tutup (tidak ada harga baru selama 10 menit). Batas panggilan per hari (bawaan 360; H1 butuh 312 dengan Claude, 288 tanpa Claude) menahan ronde baru sampai hari berikutnya (UTC).

API: `GET /api/quant/council?symbol=&timeframe=`, `POST /api/quant/council/run` (satu ronde sekarang di latar; 409 bila bar itu sudah disidangkan, dewan sedang bersidang, atau anggaran habis), `POST /api/quant/council/config` (`enabled`, `symbol`, `timeframe`, `max_calls_day`, `claude`). Data ada di `addons/trading/data/council/`: `config.json` dan `rounds-<simbol>-<timeframe>.json` (500 ronde terakhir beserta bobot dan ringkasan belajar), `rules-<simbol>.json` (buku aturan dari guru dan catatan perubahannya), dan `facts/<simbol>-<timeframe>/<ronde>.json` (fakta yang dibaca tiap kursi di 200 ronde terakhir). Dari fakta itu `council.replay()` menanyai ulang kursi dengan prompt dan aturan yang berlaku sekarang, lalu menghitung berapa yang sama dengan kunci Claude dulu dan sekarang. Dengan begitu perubahan prompt diuji pada bukti yang sama sebelum dipasang. `TRADING_COUNCIL=off` mematikan sidang di latar, `TRADING_COUNCIL_CLAUDE=off` mendudukkan dewan tanpa Claude. Bila tidak satu pun kursi menjawab di ronde sebelumnya (model kursi sedang habis kuota atau mati), ronde berikutnya mencoba satu kursi dulu; selama kursi itu masih gagal, kursi lain dan Claude tidak ditanya (ditulis "tidak ditanya: model kursi masih gagal"), karena panggilan Claude memakai kuota akun pemilik dan tidak mengajarkan apa pun tanpa kursi.

**Latihan pada momen lampau.** Bar live yang tenang jarang memberi kasus sulit, jadi `quant/council_drill.py` mendudukkan dewan dan Claude di momen masa lalu: pembalikan, lanjutan tren, rilis besar, dan data aneh (spike, judul palsu, perintah yang diselipkan di judul berita, berita basi, tanpa berita). Satu latihan membaca momen itu persis seperti ronde live saat itu: hanya bar M5 yang sudah tutup, gambaran harian dari hari-hari yang sudah tutup (model rezim dicocokkan pada masa lalu saja), dan berita yang diberikan bersama latihan (judul yang sudah terbit sebelum momen itu). Otak dan model candle tidak ikut, karena keduanya dilatih dengan hari-hari itu dan tahu apa yang terjadi sesudahnya. Beli dan jual virtual langsung diikuti pada bar sesudahnya, jadi tiap latihan langsung dinilai dari apa yang benar-benar terjadi. Latihan disimpan terpisah dari catatan live (`drills-<simbol>.json` dan `facts/<simbol>-latihan/`, di luar batas panggilan harian), tetapi aturan yang Claude ajarkan di latihan masuk ke buku aturan yang sama. Buku itu hanya ditulis di bawah kunci antarproses (`rules_held`), jadi latihan di proses lain tidak menimpa aturan yang ditulis server. Pilih momen sesudah batas pengetahuan Claude, supaya kuncinya hasil membaca bukti, bukan ingatan.

## Lab latihan: data gratis, suara berbobot, uji mundur, latihan otomatis

Bagian ini membuat pelatihan lebih cepat dan lebih rakus data, menjaga bobot yang untung, dan membiarkan bobot tiap pertimbangan terus berubah. Panelnya ada di kolom kanan, tab **Learning**: **Ensemble**, **Latihan otomatis**, dan **Tinjauan LLM atas trade saya**. Angka waktu di bawah diukur sekali di laptop ini (XAUUSD M15), jadi baca sebagai bukti awal. Belum ada bukti bahwa semua ini menghasilkan untung di data live.

**Data gratis, tanpa kunci API.** `quant/freedata.py` hanya menghubungi lima host yang tertulis di kode: riwayat PAXG M5 dari Binance Vision, deret harian Yahoo (dolar DXY, imbal hasil 10 tahun, VIX, S&P 500, emas berjangka, perak, minyak), posisi trader di CFTC (COT emas), dan imbal hasil riil Treasury AS. Tidak ada yang melewati blokir atau tantangan bot. Kolom makro di memori otak (`mc_*`) memakai angka yang sudah diketahui pada saat bar itu: deret harian dianggap baru dipakai dua hari setelah dicap, dan laporan COT hari Selasa baru dipakai setelah terbit hari Jumat. Deret Yahoo diminta dengan tanggal mulai dan akhir, tidak pernah `range=max`: untuk rentang itu Yahoo mengirim batang per kuartal (VIX per bulan), dan jawaban yang bukan harian ditolak. File lama yang isinya batang kasar diambil ulang dari 2000. Pengambilan jalan sendiri di latar saat server trading hidup (`TRADING_FREE_DATA=off` mematikannya) atau lewat tombol **Sinkron data gratis**. `TRADING_MACRO=off` mengeluarkan kolom makro dari memori.

**Riwayat proxy.** PAXG bisa disambung di depan bar XAUUSD nyata (jam server MT4 dan tingkat harga disesuaikan) supaya model punya riwayat lebih panjang. Diukur di ujian yang sama, pohon Rust `cepat` dengan proxy justru lebih buruk: kesalahannya 99,101% dari tebakan tanpa otak, lawan 98,612% tanpa proxy (makin kecil makin baik), jadi model itu otomatis dibuang. Karena itu proxy mati bawaan (`proxy_bars` 0). Menghidupkannya lewat kotak **Uji riwayat proxy** tetap aman: hasilnya selalu diadu dulu dengan model yang tersimpan.

**Pelatihan otak: turnamen.** `quant/tournament.py` melatih banyak kandidat jaringan sekaligus, satu thread per proses dan berprioritas rendah. Tiap putaran membuang dua pertiga yang terburuk (successive halving), dan dua kandidat pertama adalah setelan lama, jadi hasilnya tidak bisa di bawah setelan itu menurut rancangan. Sekali ukur di XAUUSD M15 asli: sekitar 80 detik, lawan 792 detik untuk jalur lama. `TRADING_BRAIN_ENGINE=classic` mengembalikan jalur lama, `TRADING_TRAIN_WORKERS` mengatur jumlah proses (bawaan setengah inti, paling banyak enam).

**Uji mundur (rollback).** `quant/rollback.py` memutar data ke satu tanggal lampau: jaringan dilatih hanya dengan baris yang hasilnya sudah selesai sebelum tanggal itu, lalu dipakai berdagang pada minggu sesudahnya dengan aturan rencana yang sungguhan (satu posisi sekaligus, hasil tiap rencana setelah spread). Bobotnya disimpan hanya bila uji itu untung dan punya cukup trade (paling sedikit 8). Yang rugi dibuang. Yang disimpan ada di `addons/trading/data/weights/<simbol>-<tf>/`: delapan yang paling untung, paling lama 90 hari. Baris setelah tanggal ujian akhir tidak pernah dilihat uji mundur, jadi ujian akhir tetap jujur. `TRADING_ROLLBACK=off` mematikannya. Dari baris perintah: `.venv/bin/python -m addons.trading.quant.rollback run --symbol XAUUSD --timeframe M15`.

**Ensemble: bobot yang terus berubah.** `quant/ensemble.py` menjadikan tiap pertimbangan satu pemilih dengan skor -1 sampai 1: 15 pemilih aturan (tren, momentum, MACD, RSI dan stochastic dibaca terbalik, open hari ini, rezim harian, musiman, imbal hasil riil, dolar, posisi COT, dan lainnya), tiap bobot uji mundur yang untung, serta otak neural dan model candle yang suaranya hanya dikenal dari catatan panggilannya selama berjalan. Bobotnya tidak ditulis tangan. Regresi logistik ridge menghitung ulang bobot dari panggilan yang hasilnya sudah matang (paling banyak 2500 baris, baris tua makin ringan, separuh bobot tiap 1200 baris), dan dihitung ulang di latar tiap kali sudah lebih dari satu jam. Pemilih yang bobotnya masih dalam satu galat baku dari nol **dibisukan**, yang bobotnya negatif **dibaca terbalik**.

Ensemble **menahan diri** bila suara aktifnya kurang dari tiga, peluang naiknya di dalam 4 poin persen dari 50%, atau uji mundurnya sendiri belum meyakinkan. Uji mundur itu berjalan maju: tiap langkah bobotnya dihitung hanya dari baris yang hasilnya sudah diketahui saat itu, lalu dibandingkan dengan selalu buy, selalu sell, dan suara rata. Ia dipercaya bila punya paling sedikit 20 trade dan untungnya paling sedikit satu galat baku di atas nol. Kartu Ensemble menampilkan ini apa adanya, termasuk saat ia belum mengalahkan selalu buy atau selalu sell. Mode **Ensemble suara berbobot** ada di pilihan "Yang memutuskan" pada Auto trade: ia memakai SL dan TP acuan (1,5 dan 2 ATR) dan tidak butuh LLM.

**Pelatih Rust: dipilih dari untung uji mundur.** Otak numpy belajar menebak apakah sebuah rencana kena target (log loss), dan model candle meramal harga. Tidak satu pun dinilai dari uang saat belajar. `quant/rust_trader.py` menjalankan `squidwings trade` (`rust/src/trade`): pohon Rust yang belajar langsung dari hasil uang tiap rencana dari 24 rencana (dalam ATR, setelah spread). Satu struktur pohon memberi 24 nilai di tiap daun, berhenti lebih awal di bar-bar terbaru, dan beberapa pohon dirata-rata. Nilai sebuah rencana dikurangi 0,5 kali selisih antar pohon adalah **edge**-nya, dan model masuk hanya bila edge terbaik melewati batas yang dipilih dari bar-bar sebelum tanggal ujinya.

Pencarian mencoba sebelas setelan pohon (kedalaman 2 sampai 4, baris baru lebih berat atau tidak, himpunan kolom), masing-masing dengan lima batas peluang menang (lihat di bawah), jadi 55 percobaan, pada enam tanggal uji mundur: sebelum tiap tanggal pohon dilatih hanya dengan baris yang hasilnya sudah selesai, lalu minggu sesudahnya didagangkan, satu posisi sekali, memakai hasil sungguhan tiap rencana. Setelan dipilih dari jumlah transaksi dikali batas bawah rata-ratanya (rata-rata dikurangi satu galat baku), bukan dari total yang bisa kebetulan. **Ujian akhir** (15% baris terbaru) tidak pernah ikut memilih dan dijalankan sekali. Model yang berdagang dilatih ulang dengan semua baris.

**Rasio menang: 10 transaksi, paling banyak 3 rugi.** Permintaan ini dituntut dari model, tidak diandaikan. Pohon yang sama punya kepala kedua yang belajar apakah sebuah rencana menang (hasilnya setelah spread di atas nol), dan peluang itu **dikalibrasi** (regresi isotonik) pada bagian validasi sebelum tiap tanggal uji, yaitu baris yang tidak ikut melatih pohon. Di tiap bar model memilih, di antara rencana yang peluang menang terkalibrasinya (sisi bawah: rata-rata dikurangi 0,5 kali selisih antar pohon) di atas **batas peluang**, rencana dengan edge terbaik; batas peluang yang dicoba 0, 0,65, 0,70, 0,75 dan 0,80, dan batas edge dipilih per tanggal dengan syarat pangsa menang di validasi sedikitnya 70%. Juara dipilih bertingkat: yang memenuhi syarat dan pangsa menang gabungan uji mundurnya sedikitnya 70% dan untung, lalu yang untung, lalu yang memenuhi syarat, lalu total terbaik. Ujian akhir melaporkan menang dan rugi, batas bawah menang dengan keyakinan 95% (Wilson), berapa blok 10 transaksi yang berisi paling banyak 3 rugi, 10 berturut-turut yang terburuk, rugi beruntun terpanjang, dan **peluang yang dikatakan model lawan yang terjadi** (rata-rata `p` pada transaksi yang diambil, juga tabel dan galat kalibrasi di seluruh baris ujian). Itulah arti "belajar mendekati data asli" di sini: peluang yang dikatakan harus sama dengan yang terjadi di baris yang tidak dilihat model.

Satu catatan hitungan. Dengan peluang menang sebenarnya 70%, sekitar 35% dari semua blok 10 transaksi tetap berisi 4 rugi atau lebih; supaya 90% blok bertahan di 3 rugi, peluang menang sebenarnya harus sekitar 79%. Jadi 10 per 3 itu target laju menang, bukan jaminan tiap 10 transaksi. Karena itu Auto trade mengukurnya pada 10 transaksi terakhir dan berhenti, bukan menganggapnya tidak akan terjadi.

**Prakiraan candle AI sebagai kolom.** `quant/candle_features.py` memberi pohon 22 kolom dari model candle (pohon `candle_boost`): per cakrawala 15 menit, 30 menit dan 1 jam, peluang naik, tebakan tengah, lebar pita 10 sampai 90%, tertinggi 90% dan terendah 10%, serta tertinggi dan terendah tebakan tengah, ditambah skala ATR M5 terhadap ATR baris. Tebakan tengahnya tidak punya keunggulan arah (ujiannya sendiri bilang begitu); yang berguna pitanya, yaitu seberapa jauh harga mungkin pergi, dan stop serta target bergantung padanya. Bar yang dipakai melatih model candle memakai tebakan out-of-fold (tiap bar ditebak pohon yang tidak melihatnya), bar terbaru memakai tebakan model sendiri. Satu himpunan kolom ("tanpa candle") dicoba berdampingan, jadi uang uji mundur yang memutuskan mana yang lebih baik, bukan idenya. Model yang berubah (tanda tangan model dan berkas out-of-fold-nya) membuat model Rust basi dan dilatih ulang; tabelnya disimpan di samping model dan tumbuh dengan bar baru. Tanpa tebakan out-of-fold untuk model candle yang tersimpan, kolom ini tidak ada sama sekali, jadi Latihan otomatis membuatnya lebih dulu begitu model candle baru tersimpan (lihat di bawah). `TRADING_RUST_CANDLE=off` mematikannya.

Dua hal supaya pohon tidak belajar hal yang salah. Kolom `pay_buy_*` dan `pay_sell_*` memberi tahu rata-rata hasil rencana acuan beli dan jual di 100, 400, dan 1500 baris terakhir yang hasilnya sudah selesai sebelum baris itu (tidak ada data masa depan di dalamnya), jadi pohon tahu sisi mana yang sedang dibayar pasar. Kolom yang hanya menyebut kapan (`tm_month_pos`, fase bulan, siklus harian 128 dan 256 hari) dibuang sampai datanya tiga tahun: dengan sebelas bulan pohon hanya menghafal minggu mana yang naik.

**Lulus ujian** butuh semuanya: sedikitnya 20 transaksi di ujian, total positif, t sedikitnya 1, masih positif dengan tambahan biaya 0,05 ATR per transaksi, separuh lipatan uji mundur yang berdagang untung, rata-rata per transaksi di atas masuk acak, dan **total di atas satu rencana tetap** yang dipilih dari data latih, dan **rasio menang ujian** sedikitnya yang diminta (70%, `TRADING_RUST_WIN_RATIO`; 0 menghapus syarat ini). Jadi di pasar yang turun, model harus mengalahkan "selalu jual" versi itu; untung saja tidak cukup. Auto trade mode **Model Rust** menolak jalan dengan model yang belum lulus, dan panel menulis alasannya beserta pembandingnya (selalu beli, selalu jual, rencana tetap, masuk acak).

**Untung sejak dilatih.** Model yang tersimpan didagangkan pada baris yang baru ada setelah latihannya selesai. Itu satu-satunya angka di luar sampel yang tumbuh sendiri selagi EA mengirim harga. Tiap kali model diganti, hasil model lama disimpan sebagai satu segmen dan segmen baru mulai dari nol, jadi jumlahnya tidak pernah menghitung satu baris dua kali. Bila penilaian bar baru gagal (misalnya server berjalan dengan kode yang tidak bisa membaca modelnya), panel menulis "Penilaian bar baru gagal" dengan alasannya, dan angka di tabel adalah yang terakhir berhasil. Pandangan terbaru yang gagal juga menampilkan alasannya (dicoba lagi tiap 30 detik) dan tidak berhenti di "menghitung".

**Kapan jalan.** Latihan otomatis menjalankannya paling dulu untuk M15 dan H1: pencarian penuh bila belum ada model, sudah seminggu, atau model lama rugi di baris baru (model lama dipertahankan bila yang baru gagal dan yang lama belum rugi, asalkan yang lama masih bisa membaca memori: model yang belajar dari tebakan model candle lain, atau dari kolom candle yang sudah tidak ada, tidak bisa berdagang lagi, jadi selalu diganti); latihan ulang ringan bila 12 bar baru sudah tutup dan enam jam sejak percobaan terakhir, yang mewarisi status lulus pencarian terakhir selama model belum rugi. Satu putaran (21 setelan, enam tanggal uji mundur, tiga thread) memakan sekitar 9 detik (H1) sampai 29 detik (M15) saat laptop juga melatih GPT, dan memorinya disusun dalam 2,4 sampai 4 detik (diukur 2026-12-15; sebelum mesin pohon baru 26 dan 165 detik, dengan memori yang dibangun dua kali). Hanya satu pencarian atau latihan ulang yang jalan sekali, siapa pun yang memintanya (tombol atau pelatih otomatis): yang kedua menunggu giliran. Uang dihitung pada 0,01 lot dengan ukuran kontrak dari EA (`TRADING_RUST_LOTS`). `TRADING_RUST_PNL=off` mematikannya dan `TRADING_RUST_SET=XAUUSD:M15` memilih pasangannya. Bila pasar tutup dan tidak ada harga, spread terakhir yang pernah terlihat dipakai supaya biayanya tidak nol.

**Belajar terus.** Pencarian tidak menunggu seminggu lagi. Selama server trading hidup, tiap 15 menit satu putaran (juga saat model GPT candle dilatih: putarannya bergiliran, lihat Latihan otomatis) memanggil `squidwings trade fit --explore 12 --incumbent model.json`: sembilan sampai sebelas setelan baku, **dua belas setelan acak** yang diundi baru di tiap putaran (kedalaman, laju, ukuran daun, peredam, jumlah ronde, bobot baru, kehati-hatian, kumpulan kolom), dan **setelan yang sedang dipakai**, semuanya diuji mundur pada tanggal yang sama. Setelan yang sedang dipakai dipertahankan kecuali juara baru unggul lebih dari 15% skornya di tingkat yang sama (menang dan menjaga rasio, hanya untung, hanya cukup transaksi), jadi satu putaran yang beruntung tidak mengganti model. Selama setelan itu menang lagi, modelnya hanya dilatih ulang pada baris terbaru tiap dua jam, tanpa pencarian. Bila ada juara baru yang jelas, modelnya diganti lewat aturan yang sama dengan pencarian biasa: yang lama yang sudah lulus dan belum rugi tetap dipertahankan bila yang baru gagal. Putaran yang gagal tetap dihitung supaya undian berikutnya berbeda. Bila barisnya tidak berubah (pasar tutup), setelah delapan putaran jedanya jadi empat jam. Kartu **Belajar terus** di panel Pelatih Rust menampilkan putaran ke berapa, berapa setelan sudah dicoba, setelan yang paling sering menang, tiap putaran terakhir (juaranya, ujiannya, diganti atau tetap), dan tombol **Jeda** (disimpan di `data/rust_trader/always.json`, bertahan setelah restart). `TRADING_RUST_EXPLORE=N` mengatur berapa setelan acak tiap putaran (0 sampai 64, bawaan 12; lebih sedikit lebih ringan untuk laptop). `TRADING_RUST_ALWAYS=off` mematikannya sama sekali; tanpa itu aturan lama berlaku (pencarian penuh seminggu sekali atau saat model rugi di data baru, latihan ulang tiap enam jam).

Mencoba lebih banyak membuat satu hasil bagus karena kebetulan makin mudah, jadi ada dua penjaga. Pertama, seed latihan tetap satu: seed lain hanya mengundi setelan, sehingga ujian satu setelan pada baris yang sama selalu sama dan tidak bisa diundi ulang sampai lulus. Kedua, **t yang dituntut ujian naik** menurut jumlah setelan berbeda yang sudah menang pada ujian yang hampir sama (ujiannya tumpang tindih sedikitnya separuh): satu setelan butuh t 1,0 seperti dulu; dua butuh 1,6; sepuluh 2,5; dua puluh 2,9. Angkanya 1,0 ditambah perkiraan Blom untuk yang terbesar dari n undian murni acak: yang kira-kira dicapai model tanpa kemampuan bila ada n yang dicoba. Setelan yang sama menang berkali-kali dihitung satu, jadi pencarian yang stabil tidak dihukum dan yang berganti juara tiap putaran dihukum. Ini penjaga kasar, bukan bukti. Bukti tetap **Untung sejak dilatih**, satu-satunya angka di luar sampel. Pencarian yang tak berhenti tidak bisa membuat keuntungan yang tidak ada di datanya: ia mencari setelan terbaik dari yang ada, dan ujian serta data baru yang menentukan apakah itu nyata.

**Latihan otomatis.** Selama server trading hidup, satu utas (`quant/autotrain.py`) bangun tiap lima menit dan, bila mesin sepi, menjalankan paling banyak satu pekerjaan yang jatuh tempo, di prioritas terendah: pelatih Rust (paling dulu), otak numpy (turnamen, lalu uji mundur; jatuh tempo bila sudah tiga jam dan ada bar baru berhasil), bobot ensemble (lebih dari satu jam), pohon Rust `cepat` (sekitar satu menit; model baru menggantikan yang tersimpan hanya bila lebih baik di ujian yang sama), dan tebakan out-of-fold untuk model candle yang belum punya (beberapa menit; jalan paling dulu karena kolom candle Pelatih Rust dibuat darinya; percobaan yang gagal menunggu satu jam). Simbol yang dilatih: yang EA kirimi tick, otak yang sudah tersimpan, dan `TRADING_AUTO_TRAIN_SET` (misalnya `XAUUSD:M15,XAUUSD:H1`). `TRADING_AUTO_TRAIN=off` mematikannya. Tidak ada yang mulai bila pekerjaan Anda sendiri membuat inti sibuk (waktu CPU yang tidak di-nice di atas 60%, dibaca dari `/proc/stat`; di luar Linux beban rata-rata) atau memori bebas di bawah 700 MB. Latihan berprioritas rendah seperti GPT candle tidak dihitung sebagai sibuk, karena ia sudah mengalah sendiri. Saat model GPT candle dilatih atau prosedur latih berjalan, putaran Pelatih Rust tetap jalan bergiliran (puluhan detik di prioritas terendah), sedangkan otak, ensemble, pohon candle, dan tebakan out-of-fold menunggu sampai selesai. Status per pekerjaan dan alasan menunggu ada di kartu **Latihan otomatis**.

**Prosedur latih sampai GPT.** `quant/pipeline.py` merangkai langkah dari data sampai model candle, dan dijalankan dari kartu yang sama atau dengan `POST /api/quant/pipeline/run`. Langkahnya: `data` (gudang M5 dan sumber gratis), `boost` (pohon Rust; proxy bila diminta, diadu di ujian yang sama), `oof` (tebakan out-of-fold sebagai titik awal GPT), `gpt` (pelatih GPT di latar, berbatas jam), dan `verdict` (membandingkan ujian pohon, hasil proxy, dan GPT). Prasetnya: **Cepat** (data, pohon, putusan) dan **Penuh** (pohon besar, out-of-fold, GPT). Kegagalan satu langkah menghentikan prosedur dan dilaporkan, kecuali percobaan proxy di langkah `boost`: itu hanya pembanding, jadi bila gagal (misalnya melewati batas satu jam) model data nyata yang sudah tersimpan tetap dipakai dan prosedur lanjut ke `oof`; yang bagus disimpan dan yang jelek dibuang oleh aturan A/B masing-masing model. "Mendekati data" di sini berarti dekat di bar ujian yang tidak dilihat model, dengan batas `MAX_GAP = 0,010` yang sudah ada.

**Tinjauan LLM atas trade kamu.** `quant/tradereview.py` mencatat posisi yang kamu buka sendiri (bukan auto trade) selama server trading hidup, dicek tiap menit. Setelah posisi tutup, harga M5 di sekitarnya diukur: harga dan jam buka dan tutup, sesi pasar, lama, gerak dalam ATR dan kelipatan risiko, puncak untung dan puncak rugi selama posisi, berapa yang tersisa dari puncak saat ditutup, gerak satu jam sesudahnya, dan konteks saat buka (searah tren atau tidak, dan sejenisnya). LLM membaca angka itu dan menulis kenapa posisi itu kira-kira dibuka (dugaan dari data pasar, bukan niatmu), bagaimana penutupannya dibanding pembukaannya, dua nilai (masuk dan keluar), satu pelajaran, dan keyakinannya. Angkanya diukur kode, bukan ditulis LLM. Satu trade dibaca sekali; yang model-nya sedang tidak ada dicoba lagi tiap 10 menit. Batasnya `TRADING_REVIEW_MAX_PER_DAY` panggilan sehari (bawaan 20), dan `TRADING_REVIEW_AUTO=off` mematikan pembaca otomatis. Tombol **Baca trade yang sudah tutup** membaca paling banyak dua sekaligus, dan **Baca posisi ini** membaca posisi yang masih terbuka seolah ditutup di harga sekarang (satu panggilan, tidak disimpan). Posisi yang dibuka saat server mati atau tutup dalam kurang dari satu menit tidak terlihat pembukaannya, jadi dilewati.

API (membaca tanpa token, memulai kerja dengan aturan token yang sama seperti aksi trading lainnya): `GET /api/quant/ensemble`, `POST /api/quant/ensemble/refresh`, `GET /api/quant/training`, `POST /api/quant/pipeline/run` dan `/pipeline/stop`, `POST /api/quant/free/sync`, `GET /api/quant/reviews`, `POST /api/quant/reviews/run` dan `/reviews/open`, `GET /api/quant/rust` (model, ujian lawan pembanding, uji mundur per tanggal, untung sejak dilatih, pandangan untuk bar yang baru tutup) dan `POST /api/quant/rust/train` (`symbol`, `timeframe`, `mode`: `auto`, `search`, atau `refit`).

Data tersimpan di `addons/trading/data/`: `free/` (sumber gratis dan proxy), `m5store/`, `weights/`, `brain/ensemble/` (bobot dan catatan panggilan), `pipeline/`, `autotrain/`, dan `reviews/`, dan `rust_trader/` (model, laporan pencarian, dan status per simbol dan timeframe). Pengaturan ada di `addons/trading/env.enterprise.example`.

**Kalau satu pekerjaan macet.** Latihan otomatis menjalankan satu pekerjaan sekali, jadi pekerjaan yang macet menahan semuanya. `kill -USR1 <pid server trading>` menulis tumpukan semua thread ke `trading-server.log` tanpa menghentikan server (Linux dan macOS). Di Ubuntu ptrace dan perf butuh root, jadi tanpa ini tidak ada cara melihat di mana prosesnya berputar.

## Data yang tersimpan

Semua ada di `addons/trading/data/` dan tidak ikut Git: `journal.jsonl` (order dan close, termasuk SL, TP, dan tutup manual di MT4 lewat EA terbaru), `bars/`, `ticks/`, `forward/`, `sim/` (perhitungan per siklus simulasi live), `news/` (cache dan arsip kalender berita), `brain/` (otak neural dan jurnal Analyst), dan `llm.json` (setelan LLM trading). Folder ini hanya ada di mesin ini, jadi cadangkan sendiri.

## Status fitur

| Fitur | Status |
|---|---|
| Harga, bar M5, akun, posisi lewat bridge MT4 | Sudah jalan di demo |
| Order, tutup, ubah SL/TP, batal order tertunda, riwayat lewat bridge MT4 | Sudah dibuat, baru diuji lewat tes otomatis dan simulator. Uji dulu di demo |
| Lot lintas mata uang memakai tick value dari EA | Sudah dibuat, butuh EA versi terbaru |
| LLM mengatur setelan backtest scalp setelah rugi | Sudah dibuat, belum dicoba dengan model sungguhan |
| Eksekusi otomatis scalp 30 detik | Belum ada. Hanya backtest |
| Tinjauan LLM atas usulan (`addons/trading/advisor.py`) | Belum, baru menyusun teksnya |
| LLM trading di simulasi live dan forward test | Sudah dibuat, baru diuji dengan model tiruan. Belum dicoba dengan model sungguhan |
| Matematika gabungan 14 ukuran | Sudah dibuat. Belum ada bukti keunggulan di data live |
| Berita dan kondisi pasar | Sudah jalan dengan sumber gratis. Berita dari MT4 tidak mungkin di MQL4 |
| Filter berita | Otomatis dari kalender ekonomi, atau dari `TRADE_NEWS_FILE` bila diisi |
| EA bridge untuk MT5 | Belum ada |
| Otak neural (memori, ensemble, ujian, situasi mirip) | Sudah dibuat dan diuji. Menemukan pola di data buatan; di XAUUSD asli belum lulus ujian |
| Trailing stop (simulasi, jurnal Analyst, auto trade) | Sudah dibuat dan diuji di simulator; belum dicoba di akun demo sungguhan |
| Pelatih Rust dengan rasio 10 transaksi paling banyak 3 rugi, peluang terkalibrasi, dan kolom candle AI | Dilatih sungguhan 2026-12-14. M15: ujian 128 transaksi menang 73% (batas bawah 66%), peluang yang dikatakan 72%, +26,1 R, 8 dari 12 blok 10 transaksi paling banyak 3 rugi; H1: ujian 36 transaksi menang 61% dan -2,2 R, model terlalu yakin 12,5 poin. Keduanya **belum lulus** (M15 kalah dari 'selalu jual', H1 rugi), jadi Auto trade mode Rust tetap ditolak |
| Auto trade (otak/LLM kirim order, SL mengikuti harga) | Sudah dibuat dan diuji dengan broker palsu; coba di demo dengan lot kecil dulu |
| LLM Analyst Trade (rencana SL/TP, Isi tiket, jurnal yang diikuti sampai selesai) | Sudah dibuat, diuji dengan model tiruan. Belum dicoba dengan model sungguhan |
| Checklist trader (level, jam pasar, musiman, siklus, matematika risiko) | Sudah dibuat dan diuji lewat tes otomatis dan data M5 yang terekam. Belum dicoba dengan model sungguhan |
| Tag kondisi dan peringatan rencana | Sudah dibuat, diuji dengan model tiruan |
| Data gratis (PAXG, Yahoo, COT, imbal hasil) dan kolom makro di memori | Sudah jalan dan diuji offline. Riwayat proxy sudah diukur: tidak membantu pohon Rust cepat, jadi mati bawaan |
| Turnamen pelatihan otak dan uji mundur yang menyimpan bobot untung | Sudah dibuat dan diuji. Waktu latih terukur turun dari 792 ke 80 detik di satu jalan. Bukti untung di data live belum ada |
| Ensemble suara berbobot (kartu, mode Auto trade) | Sudah dibuat dan diuji offline. Uji mundurnya jujur dan bisa menunjukkan ia belum mengalahkan selalu buy atau sell. Belum dicoba di akun demo |
| Latihan otomatis saat web trading hidup | Sudah dibuat dan diuji dengan pekerjaan tiruan. Belum dipantau lama di server sungguhan |
| Prosedur latih sampai GPT | Langkah data dan pohon Rust diuji sungguhan satu kali. Langkah GPT belum pernah dijalankan; hanya diuji dengan pelatih tiruan |
| Tinjauan LLM atas trade pengguna | Sudah dibuat dan diuji dengan model tiruan. Belum dicoba dengan model dan trade sungguhan |
| Bukti strategi punya keunggulan | Belum ada. Tidak ada jaminan profit |

Setelah server trading di-restart, EA versi terbaru mengirim ulang history-nya dalam satu menit.
