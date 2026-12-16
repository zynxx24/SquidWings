# AI trading: satu alur, Rust sebagai inti

Rencana pemilik (16 Desember 2026): semua LLM dan model trading digabung jadi satu alur yang tujuannya performa. Training utama lewat Rust karena lebih cepat mengolah data dan efisien untuk backtest. Halaman trading cukup berisi tombol Start AI trading.

## Keputusan pemilik

| Hal | Pilihan |
|---|---|
| Halaman | Hanya grafik, tombol Start/Stop, dan status. Panel lain (tiket manual, lab, candle, berita, backtest, dan lainnya) dihapus. |
| Parameter lama | Hanya pemenang yang disimpan. Model, bobot, dan aturan yang kalah win rate-nya dihapus, tanpa cadangan. |
| Analisa SL/TP | Setiap trade uji yang selesai (kena SL, TP, atau habis waktu) disidangkan 12 kursi dewan. |
| Model Python | Otak neural (numpy) dan pelatih GPT candle dipensiunkan. Model Rust jadi satu-satunya model yang dilatih. |
| Timeframe | M15, M30, M45, H1, D1, dan W1 sekaligus, masing-masing dengan trade uji dan syaratnya sendiri, terus berulang. |
| Uang sungguhan | Tetap: order sungguhan hanya setelah trade uji lolos 10 trade dengan paling banyak 3 rugi, dan dicek lagi sebelum setiap order. |

## Alur

1. **Bar tutup.** Model Rust membaca bar itu dan memilih rencana (sisi, SL, TP dalam ATR) beserta peluangnya. Dewan 12 bersidang di bar yang sama, seperti sekarang, dengan Claude sebagai guru.
2. **Keputusan gabungan.** Trade uji dibuka bila model Rust mengambil sisi yang peluangnya di atas titik impas dan dewan tidak memilih sisi sebaliknya, atau bila dewan sendiri mengambil sisi. Setiap trade mencatat sumber yang mendukungnya.
3. **Trade uji.** Dibuka di harga ask (beli) atau bid (jual) saat itu, lalu diikuti per candle M5 oleh mesin Rust sampai kena SL, TP, atau habis waktu. SL dan TP di candle yang sama dihitung SL. Grafik menampilkan garis entry, SL, dan TP selagi candle bergerak.
4. **Sidang hasil.** Trade yang selesai disidangkan 12 kursi: tiap kursi membaca faktanya saat entry, jalur harga sampai keluar, dan hasilnya, lalu menyebut sebab, akibat, dan satu pelajaran untuk lensanya. Claude membaca trade yang sama dengan 5W1H, terpisah dari kursi, lalu keduanya dibandingkan.
5. **Belajar dan memangkas.** Bobot kursi dan sumber (Rust, dewan) mengikuti hasil trade. Setiap aturan dan pelajaran mencatat win rate trade yang memakainya. Yang win rate-nya kalah dari tanpa aturan itu dihapus. Model Rust yang kalah dari pemenang di ujian yang sama dihapus.
6. **Order sungguhan.** Hanya bila trade uji lolos 10/3, dengan batas risiko yang sudah ada.

## Fase

| Fase | Isi | Bukti selesai |
|---|---|---|
| 1 | Mesin trade uji di Rust (`squidwings trade follow`) dan modul `quant/ai_trading.py`: Start/Stop, keputusan gabungan, trade uji, gerbang 10/3 | Tes Rust untuk SL/TP/waktu dan konvensi spread; tes Python untuk alur dan gerbang; server live membuka dan menutup trade uji |
| 2 | Sidang dewan untuk tiap trade selesai, pelajaran per kursi, win rate per aturan, pemangkasan | Tes pemangkasan dan anggaran panggilan; sidang nyata pada satu trade uji |
| 3 | Rust jadi inti: fakta kursi kuant, risiko, dan sejarah dari model Rust; otak neural dan GPT dihapus; model yang kalah dihapus | Suite penuh lulus tanpa modul yang dihapus; dewan tetap 12 kursi menjawab |
| 4 | Halaman: grafik, Start/Stop, trade uji di grafik, win rate, hasil sidang. Panel dan API yang tidak terpakai dihapus | Dibuka di HP dan desktop, kontras dan keyboard dicek |
| 5 | Bersih-bersih, dokumentasi, enam aspek kualitas | Laporan PASS/FAIL dengan bukti |

## Setelah semua fase selesai

Permintaan pemilik (16 Desember 2026): latihan dijalankan berhari-hari sampai ada model yang bagus, dan Claude memantau sampai sebab yang disebut dewan sama dengan sebab Claude di minimal 98% dari 20 trade terbaru atau lebih. Kursi tidak pernah diberi jawaban Claude untuk trade yang sedang dibaca, karena kemiripan seperti itu tidak membuktikan apa pun. Halaman menampilkan hitungannya di sebelah persentase yang didapat kalau hanya menebak. "Bagus" berarti lolos ujian dan lolos 10/3, bukan win rate tinggi saja. Tidak ada jaminan hasil itu tercapai.

## Risiko

- **Kuota LLM.** Satu sidang hasil = 12 panggilan. Batas harian dinaikkan sesuai jumlah trade uji yang terukur di fase 1. Batas harian kuota DeepSeek gratis belum diketahui; bila habis, sidang hasil ditunda, bukan dibuang.
- **Hapus tanpa cadangan.** Model atau aturan yang terhapus tidak bisa dikembalikan. Penghapusan hanya berdasarkan ujian di data yang sama, tidak pernah karena satu-dua trade.
- **Pensiun model Python.** Kursi kuant, risiko, dan sejarah kini membaca otak neural. Sumbernya dipindah ke model Rust dulu, baru modul lama dihapus.
