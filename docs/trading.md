# AI trading

Halaman `/trading` berisi grafik, satu tombol Start/Stop, dan status. Setelah Start, AI memutuskan di setiap bar tutup di enam timeframe sekaligus (M15, M30, M45, H1, D1, W1), mulai dari trade uji, dan terus berulang sampai Stop. Tidak ada yang menjamin profit: yang dikejar adalah untung yang terbukti di data yang belum pernah dilihat model.

```bash
python main.py trading      # halaman di http://127.0.0.1/trading
python main.py web          # Web UI di 8080, dan server trading port 80 ikut jalan (satu set)
```

Port 80 tidak perlu disiapkan sendiri. Kalau Linux belum mengizinkannya, perintah di atas meminta sudo sekali di terminal. Lewat sudo itu ia menjalankan `sysctl -w net.ipv4.ip_unprivileged_port_start=80` dan menyimpannya di `/etc/sysctl.d/99-squidwings.conf`, jadi tetap berlaku setelah reboot.

Kalau port 80 masih dipegang server trading SquidWings yang lama, server lama itu dihentikan lalu diganti dengan kode terbaru. AI trading melanjutkan catatannya sendiri setelah server baru jalan. `python main.py web` memakai ulang server trading yang sudah jalan hanya kalau kodenya masih sama dengan file di disk; kalau tidak, server itu juga diganti. Kalau port 80 dipakai program lain, program itu tidak disentuh, dan pesannya menyebut nama dan PID-nya.

Mode ini dipakai untuk EA MT4. MT4 menolak URL berport dengan error 5200, jadi daftar WebRequest dan `BridgeUrl` diisi `http://127.0.0.1` saja, yang berarti port 80. Web UI agent tetap di port 8080. Tiap server menyimpan data EA sendiri, jadi buka panel di server yang sama dengan `BridgeUrl` EA.

| Backend | Cara kerja | Kebutuhan |
|---|---|---|
| `mt4` | EA `addons/trading/mt4/Mt4Bridge.mq4` mengirim harga lewat HTTP dan menerima perintah order. Halaman menempel sendiri begitu EA mengirim data | MT4, juga bisa lewat Wine |
| `mt5` | Langsung lewat paket Python `MetaTrader5`, disambungkan dari chat (`trading_connect`) | Windows dengan terminal MT5 yang sudah login |
| `sim` | Pasar simulasi, disambungkan dari chat (`trading_connect`) | Tidak ada |

## Memasang EA MT4

1. Buka `/trading` selagi EA belum tersambung, tekan **Unduh preset EA**, lalu ikuti langkah yang muncul.
2. Di MT4: salin `Mt4Bridge.mq4` ke `MQL4/Experts`, compile, izinkan WebRequest ke `http://127.0.0.1`, pasang di satu chart M5, lalu muat presetnya di tab Inputs.
3. Nyalakan AutoTrading di MT4. Input EA `AllowTrading=true` hanya perlu kalau order memang boleh dikirim.

EA menyimpan secret di `MQL4/Files/mt4_bridge_secret.txt` bila input `BridgeSecret` kosong. Isinya sama dengan `addons/trading/data/bridge_secret`.

## Enam timeframe

Peluang kadang datang di gerakan pendek, kadang di gerakan panjang, jadi tiap timeframe berjalan sendiri: modelnya sendiri, satu trade uji pada satu waktu, dan syarat 10 tradenya sendiri. Baris timeframe di halaman memilih apa yang tampil di grafik dan di bagian bawahnya.

| Timeframe | Paling lama dipegang | Data latihan | Dewan bersidang |
|---|---|---|---|
| M15, M30, M45 | 4 jam, 6 jam, 7,5 jam | M5 yang tersimpan | hanya saat model Rust melihat peluang |
| H1 | 8 jam | M5 yang tersimpan | setiap bar tutup |
| D1 | seminggu | harian: emas berjangka sejak 2000, spot sejak 2018 | setiap hari |
| W1 | 4 minggu | mingguan dari data harian yang sama | setiap minggu |

- Di bawah satu jam dewan tidak ditanya setiap bar, karena itu berarti 176 ronde dan lebih dari 2.000 panggilan model sehari.
- D1 dan W1 diuji dari candle harian. SL dan TP yang tersentuh di hari yang sama dihitung SL. Biaya menginap (swap) belum dihitung.
- D1 menghasilkan paling banyak beberapa trade sebulan, dan W1 bisa butuh berbulan-bulan untuk 10 trade.
- SL di D1 dan W1 jauh. Dengan modal kecil, order sungguhannya ditolak batas `MT5_MAX_RISK_PCT`, jadi di sana hanya trade uji.

## Alur AI trading

1. **Bar tutup.** Model Rust memilih rencana (sisi, SL, TP dalam ATR) beserta peluangnya. Dewan 12 analis bersidang di bar yang sama.
2. **Keputusan** (`quant/ai_trading.py`), per timeframe. Trade uji dibuka bila peluang Rust di atas titik impas rencananya dan dewan tidak memilih sisi sebaliknya, atau bila dewan sendiri memilih sisi. Kalau keduanya berlawanan, dewan yang dipakai, kecuali Rust sejauh ini lebih sering benar: saat itu tidak ada yang masuk. SL yang lebih dekat dari empat kali spread juga tidak dimasuki.
3. **Trade uji.** Dibuka di harga ask (beli) atau bid (jual), satu per timeframe, lalu diikuti per candle M5 oleh mesin Rust (`squidwings trade follow`) sampai kena SL, TP, atau habis waktu. SL dan TP di candle yang sama dihitung SL.
4. **Sidang hasil** (`quant/trade_court.py`). Setiap trade yang selesai dibaca 12 kursi: sebab menurut lensanya, akibatnya, dan satu pelajaran. Claude membaca trade yang sama secara terpisah dengan 5W1H (`quant/trade_teacher.py`), lalu keduanya dibandingkan.
5. **Belajar dan memangkas.** Aturan dan pelajaran yang membuat kursinya lebih sering salah dihapus. Syaratnya minimal 10 trade dengan aturan itu dan 10 trade tanpa aturan itu, jadi satu dua trade tidak pernah menentukan.
6. **Order sungguhan** (`quant/ai_orders.py`). Dikirim hanya selama 10 trade uji terakhir rugi paling banyak 3, dan syarat itu dicek lagi sebelum setiap order.

Stop menghentikan keputusan baru. Yang sudah terbuka tetap diikuti sampai selesai.

### Batas order sungguhan

Batas ini tertulis di kode, tidak bisa dilonggarkan dari halaman:

- 0,01 lot, satu posisi pada satu waktu per timeframe, lewat pemeriksaan yang sama dengan order manual;
- hanya akun demo. Uang riil butuh `MT5_ALLOW_LIVE=1` di `.env` dan `allow_live` di `data/ai_trading/config.json`;
- berhenti untuk hari itu setelah ekuitas turun 2%, setelah 3 order gagal berturut-turut, atau bila lebih dari 3 dari 10 order terakhir rugi;
- posisi ditutup oleh SL, TP, atau batas waktu. Menutup lebih awal karena AI berubah pikiran belum ada;
- posisi yang tidak dibuka AI tidak pernah disentuh.

### 5W1H dan kemiripan dengan Claude

Claude menjawab apa, siapa, kapan, di mana, mengapa, dan bagaimana, lalu memilih satu sebab: tren, momentum, level, berita, makro, waktu, jarak, atau kebetulan. Sebab dewan adalah sebab yang disebut sebagian besar bobot kursinya. Halaman menghitung berapa trade yang sebabnya sama, dengan target minimal 98% di 20 trade terbaru atau lebih (20 dari 20, atau 49 dari 50), dan di sebelahnya persentase yang didapat kalau hanya menebak. Kunci Claude dari tiga trade terakhir ikut dibaca kursi di sidang berikutnya. Tabel "Sebab menurut Claude" menunjukkan akibat tiap sebab pada hasil (R).

Kalau kuota model habis, sidang ditunda dan dicoba lagi setiap setengah jam. Yang gagal tidak dibuang. Fakta pasar disimpan setiap kali trade dibuka, juga saat dewan tidak bersidang. Kalau tidak tersimpan, chartnya dibaca ulang dari bar sebelum trade dibuka, dan trade tanpa fakta sama sekali tidak dihitung di angka kemiripan.

## Dewan 12 analis

Semua kursi memakai model LLM yang sama (pilih di **Dewan 12 analis**, "Model yang dipakai kursi"), tetapi tiap kursi hanya membaca bagian buktinya (`quant/council.py`, `quant/evidence.py`):

| Kursi | Yang dibaca |
|---|---|
| Tren, Pembalikan, Momentum | candle, gambaran harian (D1), momentum |
| Level harga | pivot, Fibonacci, rentang kemarin, angka bulat |
| Waktu dan sesi | jam, sesi, musiman yang lolos uji |
| Berita, Makro | suasana berita dan rilis besar; yield, dolar, VIX, posisi COT |
| Kuant, Model candle | rencana model Rust beserta ujiannya; prakiraan satu jam dari model candle |
| Sejarah mirip | hasil setelah situasi paling mirip |
| Manajer risiko, Pembantah | matematika rencana dan rilis besar; bukti yang melawan rencana terbaik |

Claude (lewat `claude -p` di mesin ini, tanpa tool) menjadi guru dan tidak ikut suara: di tiap bar ia memberi kunci untuk setiap kursi, dan kursi yang berbeda dilatih ulang dengan aturan. Bobot kursi belajar dari kunci itu dan dari hasil pasar. Batas panggilan per hari ada di `data/council/config.json` (`max_calls_day`, 0 = tanpa batas). Enam timeframe butuh kira-kira 1.000 panggilan sehari.

## Latihan model

Selama server jalan, `quant/autotrain.py` melatih di latar dengan prioritas terendah, satu pekerjaan pada satu waktu, dan menunggu kalau laptop sedang dipakai:

| Pekerjaan | Isi |
|---|---|
| Model Rust (`quant/rust_trader.py`, `rust/src/trade`) | tiap timeframe satu putaran setelan per bar, paling cepat 15 menit dan paling lama 4 jam sekali. Pemenang dipilih dari untung uji mundur, lalu diuji sekali di bar terbaru yang tidak pernah dilihatnya. Pengganti disimpan hanya kalau lebih baik di ujian yang sama |
| Model candle (`quant/candle_boost.py`) | dua kali sehari, dari M5 yang baru |
| Data gratis (`quant/freedata.py`) | PAXG M5, seri harian Yahoo, posisi CFTC, yield US Treasury |

"Lolos ujian" berarti: minimal 20 trade ujian, total positif, tetap positif dengan biaya lebih mahal, dan nilai t di atas batas. Batas t naik kalau banyak setelan sudah diuji pada ujian yang sama, karena mencoba terus membuat hasil beruntung makin mungkin.

## Dari HP

```bash
python main.py trading --tunnel      # mencetak URL publik .../trading
```

| Aksi | Di mesin ini | Dari luar (tunnel/LAN) |
|---|---|---|
| Lihat grafik, status, trade, sidang | Tanpa token | Tanpa token |
| Start/Stop, ganti model dewan, pairing EA, order dari chat | Tanpa token | `MT5_TRADE_TOKEN`, atau tanpa token bila `TRADING_REMOTE_NO_TOKEN=1` |

`TRADING_REMOTE_NO_TOKEN=1` membuat siapa pun yang tahu URL-nya bisa mengirim order. Jangan dipakai dengan akun riil.

## Agent chat

Agent chat memegang akun lewat delapan tool dalam satu program Rust (`addons/trading/rust`). Semuanya memanggil server trading di mesin ini (`TRADING_SERVER_URL`), jadi aturan volume, SL, dan risiko tetap berlaku.

| Tool | Isi | Menunggu ya |
|---|---|---|
| `trading_snapshot` | akun, posisi, order tertunda, riwayat, AI trading, EA, levels | tidak (baca saja) |
| `trading_order` | order market buy atau sell dengan SL dan TP | ya |
| `trading_close` | tutup satu tiket, sebagian, atau semua posisi | ya |
| `trading_modify` | ubah SL dan/atau TP | ya |
| `trading_cancel` | batalkan order tertunda | ya |
| `trading_connect` / `trading_disconnect` | sambung ke mt4, mt5, atau sim; putus (AI trading ikut berhenti) | tidak |
| `trading_auto` | AI trading: status, start, stop | start |

**Ya dari pengguna.** Tool yang mengubah akun dipanggil harness dua kali. Panggilan pertama hanya pratinjau lewat aturan panel; jawabannya membawa `ask` (pertanyaan untuk pengguna) dan `action` (persis apa yang akan dikerjakan). Agent menanyakannya lalu berhenti. Aksi itu baru jalan kalau pesan pengguna berikutnya "ya" (atau "oke", "gas", "lanjut") dan agent memanggil tool yang sama dengan argumen yang sama. Persetujuan diambil dari pesan pengguna sendiri (`brain/security/taint.py`, logikanya di `rust/core/src/taint.rs`), jadi model, halaman web, atau berita tidak bisa menyetujuinya. Satu ya untuk satu aksi; beberapa aksi yang ditanyakan sekaligus disetujui sekaligus. Kalau posisinya berubah di antara pertanyaan dan jawaban (misalnya satu tiket sudah tertutup SL), program menolak dan agent bertanya lagi.

## Data yang tersimpan

Semua di `addons/trading/data/` dan tidak ikut Git: `ai_trading/` (trade uji dan sidangnya), `council/` (ronde, bobot, aturan), `rust_trader/` dan `candle_lm/` (model), `m5/` dan `free/` (harga), `journal.jsonl` (order dan close). Pengaturan ada di `addons/trading/env.enterprise.example`.
