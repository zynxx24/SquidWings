# Catatan perubahan

## 2026-12-16: AI trading satu tombol

- **Halaman trading sekarang hanya grafik, tombol Start/Stop, dan status.** Setelah Start, model Rust dan dewan 12 analis memutuskan setiap bar tutup. Trade uji dibuka di harga asli tanpa order, digambar di grafik, dan diikuti sampai SL, TP, atau habis waktu.
- **Batas panggilan dewan bisa dimatikan:** `max_calls_day` 0 berarti tanpa batas.
- **Sidang selalu punya fakta:** trade yang dibuka tanpa ronde dewan (kuota habis atau dewan gagal) sekarang juga menyimpan fakta pasar saat dibuka. Sebelumnya sidangnya berjalan tanpa data, jadi Claude dan dewan sama-sama menjawab "kebetulan" dan terhitung sama. Trade yang terlanjur dibuka dibaca ulang dari bar sebelum saat itu, dan sidang tanpa fakta tidak dihitung di angka kemiripan.
- **Enam timeframe sekaligus:** M15, M30, M45, H1, D1, dan W1, masing-masing dengan model, trade uji, dan syaratnya sendiri. D1 dan W1 belajar dari data harian emas sejak 2000. Di bawah satu jam dewan hanya ditanya saat model Rust melihat peluang, supaya kuota model cukup.
- **Order sungguhan menunggu bukti:** 0,01 lot di akun demo, dan hanya selama 10 trade uji terakhir di timeframe itu rugi paling banyak 3.
- **Sidang hasil.** Setiap trade uji yang selesai dibaca 12 kursi (sebab, akibat, pelajaran) dan dibaca terpisah oleh Claude dengan 5W1H. Halaman menunjukkan apakah sebabnya sama, dengan target minimal 98% di 20 trade terbaru atau lebih, di sebelah persentase kalau hanya menebak. Aturan yang membuat kursinya lebih sering salah dihapus otomatis.
- **Dipensiunkan:** otak neural (numpy), pelatih GPT candle, turnamen, ensemble, uji mundur, auto trade lama, forward test, simulasi live, backtest scalp, usulan kuant, LLM analyst, tinjauan trade, lab, kartu bagikan, dan tiket manual di halaman. Model Rust jadi satu-satunya model trading yang dilatih. Order manual tetap bisa dari chat, dengan ya dari pengguna.
- Tool chat `trading_test`, `trading_lab`, `trading_brain`, dan `trading_analyst` dihapus. `trading_auto` sekarang memulai dan menghentikan AI trading, dan `trading_snapshot` punya bagian `ai`.
- Add-on trading tidak lagi memasang torch. Kode halaman turun dari sekitar 390 KB jadi 70 KB.

## 2026-12-16: Router tanpa istirahat setelah error

- **Key di halaman Router tidak lagi diistirahatkan setelah error** (pilihan pemilik). Key yang kena 429, ditolak, kuota habis, atau error server ditanya lagi di request berikutnya, dan request yang gagal langsung pindah ke akun lain. Pesan "Semua akun ... sedang istirahat atau penuh" tidak muncul lagi; yang tersisa hanya "penuh" saat batas paralel semua akun tercapai. Akun yang sering gagal tetap mendapat porsi lebih kecil, bukan nol.
- Jawaban 403 dari 9router yang menyebut nama model ("[antigravity/gemini-4-hydrogen] [403]: HTTP 403 (reset after 1m 56s)") dulu dianggap "model di luar paket key" dan mengunci model itu 30 menit. Kunci 30 menit itu juga dihapus.
- `ROUTER_KEY_COOLDOWN_S` tidak dipakai lagi. Jeda bawaan 9router sendiri (sekitar 2 menit setelah akun upstream menolak) tertanam di aplikasinya dan tidak bisa diatur dari sini.

## 2026-12-16: Dewan dengan Claude sebagai guru, dan 24 buku learning rate

**Baru**
- **Dewan kini dibandingkan dengan kunci Claude yang dihitung cara dewan**, bukan dengan putusan Claude sendiri. Dewan yang semua kursinya sesuai kunci pasti sampai ke putusan itu, jadi mirip 100% bisa dicapai. Putusan Claude sendiri tetap tampil di sebelahnya ("sendiri ...") dan dinilai dengan hasil pasar. Claude diberi tahu bobot kursi dan diminta meninjau ronde yang putusannya sendiri tidak didukung kuncinya. Di latihan, 6 dari 37 ronde berubah jadi sama: semuanya jual tipis Claude yang kuncinya hanya berjumlah -0,10 sampai -0,16.
- Claude ikut menganalisa sebagai **guru** dewan, lewat Claude Code yang dijalankan tanpa layar di laptop ini (tanpa tool, tanpa MCP, tanpa sesi tersimpan). Claude membaca grafik dan berita gratis yang sama dengan kursi-kursi, memberi putusannya sendiri (peluang beli dan jual, nilai harapan terhadap titik impas, aturan yang ia ubah sendiri bila rugi), dan kunci jawaban untuk tiap kursi.
- Suara Claude tidak dihitung. Tiap ronde dibandingkan dengan Claude: putusan dewan dengan putusan Claude, dan tiap kursi dengan kuncinya, kursi grafik dan kursi berita dan makro terpisah. Kartu menampilkan kemiripan 24 ronde terakhir; "mirip 100%" berarti 24 dari 24 putusan sama.
- Kursi yang berbeda dari kunci dilatih ulang setiap bar: Claude menulis atau memperbaiki aturan umum untuk kursi itu (paling banyak 3 per kursi, 6 perubahan per ronde, semua dicatat). Perulangan ini jalan terus setiap bar sampai mirip, berapa hari pun.
- Learning rate tidak lagi satu angka tetap. Ada 24 buku bobot (empat learning rate, rugi dihitung sekali atau dua kali, tiga sumber: kunci Claude, putusan Claude, hasil pasar), diputar ulang sesuai urutan waktu dan dicampur menurut skornya. Selama Claude menjadi guru, skornya adalah kemiripan dengan Claude; tanpa Claude, R pasar. Bila lebih dari 3 dari 10 ronde terakhir meleset, campurannya bergerak dua kali lebih cepat.
- Centang **Claude jadi guru** di kartu dewan. Di versi final Claude dimatikan dan dewan bekerja sendiri dengan aturan yang sudah diajarkan.
- Kunci Claude kini memakai aturan yang sama dengan kursi (sisi hanya bila peluangnya di atas titik impas), dan Claude diberi tahu fakta apa saja yang dibaca tiap kursi. Sebelumnya kunci bisa memakai bukti yang tidak pernah dilihat kursi itu.
- Buku aturan dari guru berlaku untuk satu simbol di semua timeframe (`rules-<simbol>.json`).
- **Latihan dewan** (`quant/council_drill.py`): dewan dan Claude diuji pada momen masa lalu (pembalikan, rilis besar, data aneh). Latihan membaca hanya candle yang sudah tutup dan berita yang sudah terbit saat itu, tanpa otak dan model candle karena keduanya dilatih dengan hari-hari itu, lalu langsung dinilai dari candle sesudahnya. Hasilnya disimpan terpisah (`drills-<simbol>.json`, di luar batas panggilan harian), tetapi aturan yang Claude ajarkan masuk ke buku aturan yang sama.
- Kunci jawaban Claude untuk tiap kursi kini mengikuti aturan kursi itu: Claude melihat aturan tiap kursi, dan bila ia membaca buktinya berbeda, aturannya yang diperbaiki, bukan kuncinya yang melawan aturan. Di latihan gelombang kedua, sisa beda kursi hampir semua berupa kunci yang melawan aturan Claude sendiri di tepi titik impas.
- Dewan berhenti membuang kuota saat model kursi mati: setelah ronde tanpa satu pun jawaban kursi, ronde berikutnya mencoba satu kursi dulu, dan selama masih gagal, kursi lain dan Claude tidak ditanya.
- Ronde yang kursinya kurang dari kuorum (misalnya model kursi mati) tidak lagi dihitung "sama dengan Claude". Sebelumnya dewan yang tidak bisa bersidang ikut menaikkan angka kemiripan setiap kali Claude menjawab none.
- Jawaban LLM trading yang kosong ditanyakan sekali lagi, dan permintaan kedua dihitung sebagai panggilan sendiri. Pada batas 2400 token, sekitar satu dari selusin jawaban DeepSeek flash masih kosong, dan percobaan berikutnya biasanya menjawab. Bila dua kali kosong, pesannya menyebut cara model berhenti ("length" berarti batas token) dan jumlah token yang ditulis, bukan lagi tebakan "token habis untuk berpikir?".
- Ringkasan berita di prompt dewan kini berjudul dengan nama faktanya, "News and market mood (news_brief)". Claude diberi tahu bahwa kursi berita membaca `news_brief`, tetapi ringkasan itu ditaruh sesudah fakta dengan judul lain. Akibatnya, di 14 dari 16 ronde live yang memuat judul emas segar, kunci Claude untuk kursi berita berbunyi "hanya label suasana, tanpa ringkasan berita", padahal kursinya membaca judul-judul itu. Tes baru memastikan setiap fakta yang disebut sebagai bacaan sebuah kursi memang bernama di prompt kursi itu.
- Kursi pembalikan kini juga membaca angka momentum: gerak 1 sampai 24 bar dalam ATR, RSI, dan jarak ke EMA. Aturan dari Claude untuk kursi ini menyebut gerak 12 atau 24 bar di atas 3 ATR, padahal kursinya hanya menerima 12 candle terakhir, jadi ia menebak sendiri. Di ronde H1 pukul 10:00 UTC ia menjawab beli karena mengira harga sudah bergerak lebih dari 3 ATR, padahal gerak 12 bar 2,49 ATR dan 24 bar 2,27 ATR. Claude kini juga diminta menulis aturan hanya dari fakta yang dibaca kursi itu, karena kursi tidak bisa menjalankan aturan tentang angka yang tidak pernah ia lihat.
- Jawaban LLM trading boleh sampai 8192 token, sama dengan batas chat (pagi tadi 1200, lalu 2400). Model yang berpikir dulu, seperti DeepSeek flash, memakai 600 sampai lebih dari 1200 token pada kursi pembantah, dan 3337 sampai 7176 token pada kursi level di latihan pembalikan 4 ATR. Di batas 2400 setiap percobaan kursi level terpotong dan kosong, termasuk sesudah ditanya ulang. Batas ini hanya plafon: jawaban pendek tetap selesai secepat biasa. Jawaban terpanjang yang diukur selesai dalam 82 detik, di bawah waktu tunggu kursi 150 detik.
- Aturan dari Claude tidak lagi terpotong diam-diam di tengah kata. Batasnya naik dari 160 ke 300 huruf dan disebut ke Claude; aturan yang masih kepanjangan dipotong di batas kata dan diberi tanda …, lalu Claude diminta menulisnya ulang. Delapan dari 17 aturan live ternyata terpotong, beberapa kehilangan bagian "jawab none"-nya, jadi kursi menjalankan separuh aturan.
- Kursi manajer risiko kini hanya menilai apakah sebuah transaksi layak, bukan arahnya: ruang, spread, dan kalender hanya mengizinkan sisi, tidak memilihnya. Sisi datang dari peluang rencana otak, dan hanya bila ujian otak lulus. Diuji ulang pada fakta tersimpan: ronde live 3 dari 5 sama dengan kunci Claude menjadi 5 dari 5, latihan 19 dari 22 menjadi 20 dari 22.
- Aturan yang Claude ajarkan saat latihan tercatat dengan jam latihan itu dijalankan dan bertanda "latihan" di log buku aturan, bukan jam momen lampaunya.
- Kursi berita dan Claude kini membaca judul berita (ringkasan yang sama dengan Analyst: rilis besar berikutnya, suasana, topik, dan 8 judul relevan beserta nadanya). Sebelumnya dewan hanya menerima label suasana dan jadwal kalender, karena ringkasannya tidak ikut dikirim, dan label itu untuk emas sebagian besar berasal dari suasana pasar kripto.
- Buku aturan hanya ditulis di bawah kunci antarproses, dan penilaian ronde tidak lagi menulis ulang buku itu, sehingga latihan di proses lain tidak saling menimpa dengan server.
- Kursi risiko kini tahu apakah ujian otak lulus (`brain_exam_passed`), dan hanya memakai peluang `plan_math` bila lulus; sisi hanya diambil bila ruang ke level berikutnya minimal sebesar target. Kursi berita tidak lagi mengambil sisi dari label suasana saja. Di ronde M15 23:15 UTC keduanya berbeda dari kunci Claude; ditanya ulang dengan prompt baru pada fakta yang sama, keduanya sama (4 dari 4, sebelumnya 2 dari 4).
- Fakta yang dibaca tiap kursi disimpan untuk 200 ronde terakhir, dan `council.replay()` menanyai ulang kursi pada fakta itu dengan prompt sekarang, untuk menguji perubahan prompt sebelum dipasang.

**Diperbaiki**
- Hasil pasar baru dipelajari setelah kedua transaksi virtualnya selesai. Sebelumnya pemutaran ulang memakai hasil itu di bar berikutnya, padahal saat itu hasilnya belum ada, sehingga learning rate yang cepat terlihat lebih bagus dari kenyataannya.
- Ronde yang sudah meninjau ronde lain tetap ditinjau gilirannya (dua arti untuk satu kunci `reviewed` dipisah).
- Judul kursi yang panjang tidak lagi meluber di kolom kanan desktop.
- Claude langsung jalan di awal ronde, di thread sendiri, tidak menunggu kursi LLM selesai. Sebelumnya ia antre di urutan terakhir, jadi satu ronde bisa lebih lama satu panggilan Claude. Kursi LLM tetap enam sekaligus.

**Dicek**
- 40 tes dewan lulus, 17 di antaranya baru: guru, kemiripan, buku learning rate, urutan waktu, thread Claude, dan pemanggilan Claude Code (argumen, variabel sesi yang dibuang, batas waktu, jawaban bersarang). 19 aturan sengaja dirusak satu per satu dan semuanya tertangkap tes; dua baru tertangkap setelah tesnya ditambah. Satu kerusakan yang lolos di putaran sebelumnya justru menunjukkan bug `reviewed` di atas. Semua tes trading (38 file, 816 tes) lulus.
- Pemutaran ulang 24 buku pada 500 ronde (simpanan penuh) butuh 0,17 detik per ronde.
- Kartu dicek di layar 360 px dan desktop, tema gelap dan terang: tanpa error, tanpa geser ke samping, tabel muat, dan 24 pasangan warna teks baru paling rendah 4,77:1.

## 2026-12-15: Dewan 12 analis LLM

**Baru**
- Kartu **Dewan 12 analis** di tab AI trade. Dua belas kursi LLM memberi suara di setiap bar tutup: tren, pembalikan, level harga, waktu dan sesi, berita, makro, kuant (otak neural), model candle, momentum, sejarah mirip, manajer risiko, dan pembantah. Tiap kursi hanya membaca bagian buktinya sendiri, jadi jawabannya tidak seragam. Kursi yang bagiannya kosong tidak ditanya.
- Suara digabung dengan bobot. Dewan membeli atau menjual hanya bila suara bersih paling sedikit 0,20 dan minimal 8 kursi menjawab. Bobot tiap kursi naik bila sarannya untung dan turun bila rugi, dan tiap kursi membaca rekornya sendiri di ronde berikutnya.
- Tiap ronde diikuti sebagai simulasi, beli dan jual sekaligus, dengan SL 1,5 ATR dan TP 2 ATR. Rekor dewan selalu tampil di samping arah acak, selalu beli, dan selalu jual di ronde yang sama.
- Auto trade punya mode **Dewan 12 analis**. Mode ini ditolak sampai dewan punya 10 transaksi simulasi dengan paling banyak 3 rugi di 10 terakhir, dan gerbang itu dicek lagi sebelum setiap order.
- Sidang berjalan di latar setelah **Sidang tiap bar tutup** dicentang. Satu bar hanya disidangkan sekali (auto trade memakai ronde yang sama), dengan batas panggilan per hari (bawaan 360). Tombol **Tanya dewan sekarang** menjalankan satu ronde saat itu juga.
- Tiap kursi diberi waktu 150 detik untuk menjawab, 6 kursi ditanya sekaligus. Ronde nyata pertama memakai batas 25 detik milik simulasi dan hanya 1 dari 12 kursi yang menjawab, karena model `gemini-4-hydrogen` butuh 21 sampai 101 detik per jawaban. Kursi yang kehabisan waktu kini tertulis "tidak menjawab dalam 150 detik".
- Beli dan jual virtual masuk di harga saat semua suara terkumpul, bukan di harga saat ronde dimulai, karena ronde bisa makan beberapa menit.
- Auto trade mode dewan tidak menunggu ronde selesai. Selama dewan bersidang, posisi tetap diurus (trailing stop tetap digeser) dan putusan dibaca lagi tiap siklus. Order masuk di harga saat putusan ada. Bila 10 menit setelah bar tutup belum ada putusan, bar itu dilewati.

**Teruji**
- 23 tes baru untuk dewan: harga masuk saat suara terkumpul, auto trade yang tetap berputar selama dewan bersidang (dan menyerah setelah 10 menit), ronde latar yang gagal menyebut alasannya sekali saja, kuorum dan ambang, bobot yang mengalahkan kursi yang sering rugi, Hedge (rata-rata tetap 1, satu ronde dihitung paling banyak ±2 R, kursi yang kalah tidak hilang), bagian bukti tiap kursi, kursi tanpa data tidak ditanya, satu ronde per bar dipakai bersama, kursi yang gagal, anggaran harian, model yang tidak tersedia, penilaian dua arah dan bobot yang belajar sekali, rekor yang dibaca kursi, gerbang 10/3, pembanding, loop (menunggu bar tutup, melewati bar yang terlambat dan pasar tutup), tombol, setelan, dan auto trade mode dewan. Delapan aturan (empat inti, empat untuk kursi yang lambat) sengaja dirusak satu per satu, dan tiap kerusakan tertangkap tesnya sendiri.
- 3 tes API (membaca tanpa token, aksi butuh token, start mode dewan hanya setelah lolos gerbang, kursi dewan mendapat batas waktunya sendiri sementara simulasi tetap 25 detik). 742 tes trading lulus. Ruff dan mypy bersih.

**Belum**
- Dewan belum punya rekor. Gerbang 10/3 butuh minimal 10 transaksi simulasi, jadi di H1 paling cepat setengah hari sampai beberapa hari (dewan sering menunggu). Sampai saat itu belum ada bukti dewan lebih baik dari arah acak.

## 2026-12-15: keputusan trading langsung tidak lagi membaca data dua jam yang lalu

**Diperbaiki**
- MT4 mencap batang dengan jam server (UTC+2), sedangkan otak, analis, auto trade, dan simulasi mengambil "sekarang" dari jam komputer (UTC). Akibatnya dua jam batang terakhir dianggap belum tutup. Pukul 10.47 jam server, otak H1 memutuskan di batang yang tutup pukul 08.00 dengan harga 3697,0, padahal harga saat itu sekitar 3702. Backtest tidak terkena karena di sana semuanya memakai jam server. Keputusan langsung saja yang selalu terlambat dua jam, jadi selisih antara hasil backtest dan forward sebagian bisa datang dari sini.
- Jurnal LLM Analyst Trade menilai rencana di batang dua jam *sebelum* rencana dibuat. Contohnya rencana sell 19 November: entry 3712,91 ada di batang jam server (3710,41 sampai 3714,09), tetapi penilaiannya dimulai dari batang 3738 sampai 3745. Rencana lama sudah diikuti ulang sekali di batang yang benar. Rencana sell 10 November yang tercatat "timeout +0,18R" ternyata menyentuh target pukul 11.00 jam server (+1,5R). Rencana 19 November memang kena stop pukul 07.05 jam server, jadi hasilnya kebetulan sama. LLM membaca catatan ini sebagai umpan balik, jadi catatan yang salah ikut mengarahkannya.
- Tabel jam musiman memberi nama jam New York yang bergeser dua jam, dan pita sesi di grafik tergambar dua jam lebih awal dari batangnya.
- Auto trade H4 sekarang memutuskan saat batang H4 jam server tutup, bukan di tengah batang.

**Cara kerjanya**
- Selisih jam diukur dari harga terakhir EA: jam server saat harga berubah dikurangi jam komputer saat harga tiba. Hasilnya tepat bahkan saat pasar tutup. Tanpa EA, dipakai aturan jam yang ditemukan saat menyejajarkan riwayat PAXG.
- Label untuk LLM (waktu lilin, sesi, jam New York) tetap UTC, sama dengan `time_utc`.

**Teruji**
- Sembilan tes baru: selisih dari harga dan waktu tibanya (juga di akhir pekan), harga tanpa waktu tiba hanya dipakai selagi baru, batang H1 terbaru yang tutup, memori otak sampai sekarang di jam server, rencana yang diikuti di batang sesudahnya, rencana lama yang diikuti ulang sekali, label lilin UTC, jam New York di tabel musiman, dan auto trade H4 yang memutuskan di batang yang baru tutup. Kesembilannya gagal di kode lama.
- 685 tes trading lulus. Ruff dan mypy bersih.
- Server trading dijalankan ulang. Pukul 11.02 jam server, otak H1 memutuskan di batang yang tutup pukul 11.00 (close 3699,45, harga saat itu 3700,24).

## 2026-12-15: kolom makro dolar, VIX, dan S&P 500 sekarang benar-benar harian

**Diperbaiki**
- File Yahoo (dolar, imbal hasil 10 tahun, VIX, S&P 500, emas berjangka, perak, minyak) berisi batang per kuartal dari 2021 sampai Oktober 2026 (VIX per bulan), lalu baru harian mulai 11 Desember. Penyebabnya, sinkron meminta `range=max` selama file di bawah 200 baris, dan untuk rentang itu Yahoo mengirim batang kasar walau yang diminta harian. File tidak pernah mencapai 200 baris, jadi kesalahannya terulang di setiap sinkron. Akibatnya kolom makro di memori otak salah: "perubahan dolar 5 hari" terbaca +6% (batas atas kolom), padahal sebenarnya +0,58%.
- Sekarang Yahoo diminta dengan tanggal mulai dan akhir. Jawaban yang bukan harian ditolak, dan file yang isinya batang kasar diambil ulang dari 2000. Ketujuh seri sekarang harian, sekitar 6.800 baris masing-masing.
- Model dilatih ulang sendiri dengan kolom makro yang benar pada putaran berikutnya. Kolom dibaca ulang begitu filenya berubah, jadi server trading tidak perlu direstart untuk itu.

**Teruji**
- Tiga tes baru: jawaban per kuartal ditolak, file per kuartal diganti batang harian (bukan dicampur), dan file harian hanya meminta hari-hari sejak ujungnya.
- Satu permintaan ke Yahoo untuk dolar: `range=max` memberi batang `3mo` (169 baris), sedangkan tanggal mulai dan akhir memberi batang `1d` (8.260 baris sejak 2000).

## 2026-12-15: latihan dari HP tanpa token, dan server trading bisa diminta tumpukannya

Diminta: tanpa token, karena memantau dan memulai latihan dari jauh jadi ribet.

**Diubah**
- Server trading dijalankan ulang pukul 13.39 dengan `TRADING_REMOTE_NO_TOKEN=1`. Akunnya MetaQuotes-Demo. Dari HP, memulai latihan dan mengirim order tidak butuh token lagi, dan panel menampilkan peringatannya. Setelan ini ada di environment proses, bukan di `.env`, jadi ikut hilang kalau server trading dijalankan dengan cara lain.
- `kill -USR1 <pid server trading>` menulis tumpukan semua thread ke `trading-server.log` tanpa menghentikan server. Pekerjaan ensemble M15 di Latihan otomatis berputar 25 menit dengan CPU penuh sejak 13.12, dan selama itu tidak ada latihan lain yang jalan. Pekerjaan yang sama selesai dalam 2,4 detik di proses terpisah. Di Ubuntu, ptrace dan perf butuh root, jadi tidak ada cara melihat di mana server itu berputar. Pekerjaan yang macet ikut berhenti saat restart.

**Teruji**
- Tes baru menjalankan proses yang menunggu, mengirim SIGUSR1, dan memeriksa tumpukan kedua thread-nya tertulis tanpa prosesnya berhenti.
- Lewat link Cloudflare, server trading menjawab `token_required` false dan `remote_no_token` true, dan EA tersambung lagi (mt4) dalam 3 detik.
- Sesudah restart, pekerjaan ensemble M15 selesai dalam 2,4 detik (13.43) dan 3,5 detik (14.45), dan putaran Pelatih Rust jalan lagi tiap sekitar 15 menit. Macetnya belum muncul lagi, jadi penyebab pastinya belum diketahui. Kalau terulang, tumpukan dari SIGUSR1 akan menunjukkannya.

## 2026-12-15: link Cloudflare di Telegram tidak lagi mati saat web dimulai ulang

Diminta: restart layanan web supaya perbaikan sesi di bawah aktif. Sesudah restart, link di Telegram menjawab 530: Cloudflare tidak lagi menemukan tunnel-nya.

**Diperbaiki**
- Saat laptop menyala kemarin pukul 21.37, penjaga link (squidwings-tunnel) sudah jalan, tapi jaringan belum siap ("failed to request quick Tunnel"). Web app berhenti menunggu dan pukul 21.39 membuka tunnel sendiri, lalu mengirim alamatnya ke Telegram. Tiga detik kemudian tunnel penjaga menyala di file log yang sama, `tunnel.log`. Penjaga mengambil alamat pertama di file itu, yaitu alamat milik web app, lalu menganggapnya miliknya. Restart web menghentikan tunnel web app, jadi link itu mati, padahal tunnel penjaga masih jalan di alamat lain yang tidak pernah dikirim.
- Tunnel milik aplikasi sekarang menulis lognya sendiri (`tunnel-app-<port>.log`), tidak pernah log penjaga.
- Web app tidak lagi membuka tunnel kedua selama penjaga jalan. Kalau penjaga belum punya alamat, misalnya karena menunggu jaringan, web app menampilkan alamatnya begitu ada, dan penjaga yang mengirimnya ke Telegram.
- Link hari ini dibetulkan tanpa restart: link tetap diarahkan ke alamat yang benar-benar dilayani tunnel penjaga, lalu dikirim lagi ke Telegram pukul 13.22 beserta tombol menunya.

**Teruji**
- Dua tes baru gagal di kode lama (untuk port 8080, tunnel web app dan penjaga memakai file log yang sama; penjaga yang belum punya alamat tidak dikenali) dan lulus sekarang.
- Link yang baru menjawab 200 lewat Cloudflare, dan halaman trading membaca EA tersambung (mt4).
- Perbaikan tunnel berlaku untuk penjaga dan web app yang dijalankan berikutnya: saat restart berikutnya atau saat laptop menyala. Yang jalan sekarang sudah memakai alamat yang benar.

## 2026-12-15: halaman trading di HP tidak lagi menghabiskan sesi web

Diminta: setelah link Cloudflare dikirim ke Telegram, HP mendapat "10 sesi web terisi semua", dan halaman trading menulis "Belum ada grafik" padahal EA tersambung.

**Diperbaiki**
- Server trading memberi cookie sesi baru untuk setiap panggilan yang datang tanpa cookie, dan web app meneruskan cookie itu ke browser. Di HP, tiap panggilan halaman trading (harga, status, latihan) jadi mengganti sesi browser, dan tiap sesi baru memakai satu dari 10 tempat sesi web selama 15 menit. Dalam beberapa detik semuanya penuh. Semua halaman lalu menjawab 503, dan halaman trading tidak bisa membaca status EA sehingga mengira belum ada akun. Log web mencatat 264 panggilan dari HP yang ditolak sejak pukul 11.20.
- Sekarang cookie dari server trading tidak diteruskan ke browser, sama seperti cookie browser yang memang tidak dikirim ke server trading. Akses dari komputer ini sendiri tidak pernah terkena, karena tidak dihitung sebagai sesi.

**Teruji**
- Tes baru menjalankan HP lewat pemeriksaan keamanan yang asli di web app dan server trading, dengan 3 tempat sesi. Sebelum perbaikan, panggilan kelima ditolak 503. Sesudahnya, 12 panggilan lolos dengan satu sesi.
- Layanan web dimulai ulang pukul 13.18. Lewat link Cloudflare, 12 panggilan halaman trading dengan satu cookie jar lolos semua (200), sesinya tetap satu, dan tidak ada cookie dari server trading yang sampai ke browser.

## 2026-12-15: kolom candle kembali ke Pelatih Rust, model yang tidak bisa berdagang tidak dipertahankan lagi

Permintaan: selesaikan, optimalkan supaya skornya tinggi, lalu commit. Skor di papan Pelatih Rust (jumlah transaksi x batas bawah rata-rata R di uji mundur) tidak bisa dinaikkan dengan jujur lewat setelan. Pada data yang sama dengan resep yang sama, hanya seed acaknya yang beda, skor setelan terpilih H1 adalah 17,7, lalu 7,8, lalu 6,0, dan satu setelan M15 64,7 lalu -2,1. Mengejar angka yang lebih tinggi berarti memilih undian yang beruntung. Yang dikerjakan: dua hal yang benar-benar menahan model dibereskan.

**Diperbaiki**

- **Pelatih Rust belajar tanpa kolom candle sejak pukul 07.17.** Prosedur Penuh pukul 07.01 menyimpan model candle besar yang baru, lalu percobaan proxy-nya (165 ribu bar) melewati batas 3600 detik, dan seluruh prosedur berhenti sebelum langkah out-of-fold. Tanpa tebakan out-of-fold untuk model yang tersimpan, kolom candle hilang. Sekarang percobaan proxy yang gagal dicatat dan prosedur lanjut ke `oof`. Latihan otomatis juga membuat tebakan out-of-fold untuk model candle yang belum punya, paling dulu; dulu pekerjaan pohon candle miliknya sendiri pun menyimpan model baru tanpa membuatnya. Tebakan untuk model yang sekarang sudah dibuat: 814 detik di 3 thread saat GPT jalan, rugi out-of-fold 0,98748.
- **Model H1 dipertahankan padahal tidak bisa berdagang.** Ia belajar dari kolom candle model candle yang lama. Setelah kolom itu hilang, tiap putaran baru yang ujiannya tipis (0 transaksi) membuatnya "dipertahankan" (tercatat pukul 10.31 dan 10.47). Model lama yang tidak bisa dinilai pada memori yang sekarang tidak pernah dipertahankan lagi.
- Kartu prosedur menulis percobaan proxy yang gagal ("gagal (...), model data nyata tetap dipakai"), dan Latihan otomatis menamai pekerjaan barunya "Tebakan out-of-fold candle".
- Batas waktu yang habis di prosedur ditulis singkat ("squidwings candle fit melewati batas waktu 3600 detik"), bukan seluruh perintah beserta jalurnya. Teks peringatan yang panjang kini patah di dalam kartu; di HP jalur panjang tadinya keluar dari tepi kartu.
- Kartu Latihan otomatis menyebut putaran Pelatih Rust dan tebakan out-of-fold di penjelasannya, dan pekerjaan Pelatih Rust ditulis "Pelatih Rust XAUUSDcheck H1", bukan "rust XAUUSDcheck H1".

**Teruji**

- Diukur sekali pada data beku (M15 21.696 baris, H1 5.370, dengan 22 kolom candle). Dengan kolom candle tersedia, setelan terpilih di kedua timeframe tetap setelan yang tidak membacanya. Pada setelan kembar yang hanya beda kolom candle, kolom candle lebih baik di 4 dari 10 (M15) dan 6 dari 10 (H1). Dua setelan M15 tanpa ambang peluang jauh lebih buruk dengan kolom candle (8,8 lawan 64,7; 7,2 lawan 22,6). Jadi belum ada bukti kolom candle membantu; Pelatih Rust tetap memilih lewat uji mundur.
- Skor tertinggi di papan M15 (64,7, "d3 baru tanpa candle", 177 transaksi, +92,5 R) tidak dipilih karena menangnya 58%, di bawah rasio 70% (10 transaksi, paling banyak 3 rugi) yang diminta. Dengan seed lain setelan yang sama mendapat -2,1.
- Lebih banyak model per rata-rata (bags 4 dan 8, bukan 2 dan 4) tidak menaikkan skor: M15 23,1 jadi 13,0 dengan juara yang sama, H1 14,7 jadi 2,5.
- Tes baru untuk keempat perbaikan: tebakan out-of-fold hanya berlaku untuk model yang dibuatkan, percobaan proxy yang gagal tidak menghentikan prosedur, pekerjaan out-of-fold di Latihan otomatis (paling dulu, jeda satu jam setelah gagal, tidak jalan bila kolom candle dimatikan), dan model yang tidak bisa membaca memori tidak dipertahankan. `scripts/check_all.sh` lulus semua 18 pemeriksaan: 3.958 tes Python, tes Rust (158 untuk program, 110 untuk core, dan add-on), Go, clippy, dan ukuran proyek.
- Lebih banyak model per rata-rata juga tidak membuat pilihan setelan lebih stabil. Kesesuaian urutan setelan antar-seed (1 berarti urutannya sama, 0 acak): H1 +0,10 dengan 2 model, +0,11 dengan 4, +0,32 dengan 8; M15 -0,00 dengan 2 dan -0,16 dengan 4. Setelan terpilih berganti tiap seed dan ujiannya lemah atau rugi, jadi jumlah model di pencarian tidak diubah. Satu bar M15 baru saja sudah menurunkan skor setelan terpilih dari 20,0 ke 3,5.
- Server trading dimulai ulang pukul 11.18 (pid 294472) setelah dicek tidak ada posisi, order, auto trade, simulasi, atau latihan yang jalan; EA tersambung lagi dalam 3 detik. Sejak itu kedua perbaikan kode berlaku. Halaman trading dicek di Chromium 1440 px dan 360 px: tidak ada error konsol dan tidak ada teks yang keluar dari kartu.

## 2026-12-15: belajar lebih kencang: mesin pohon baru, memori sekali bangun, giliran dengan GPT

Permintaan: learning dibuat jauh lebih kencang dengan data yang ada (hanya data trading), dibangun sungguhan, bukan sekadar disetel. Yang dipercepat adalah prosesnya. Keunggulan di pasar tidak ikut bertambah karenanya, dan modelnya masih belum lulus sebagai model yang bisa dipercaya. Panduan ada di `docs/trading.md`, bagian "Pelatih Rust" dan "Latihan otomatis".

**Baru**

- **Mesin pohon Pelatih Rust ditulis ulang** (`rust/src/trade/ev.rs`). Gradien ke-24 rencana, bobot, dan hitungan baris dibawa sebagai satu blok angka f32 per baris, lalu dijumlah ke histogram empat kolom sekaligus, dengan instruksi AVX2 bila prosesornya punya (`rust/src/simd.rs`; `SQUIDWINGS_SIMD=off` memakai jalur biasa, angkanya sama persis). Dari tiap belahan hanya anak yang lebih kecil yang dihitung; histogram anak yang lebih besar adalah induknya dikurangi anak kecil. Setelan pada satu tanggal uji mundur memakai bin yang sama (`walk::fold_bins`), jadi bin dibuat sekali per tanggal, bukan sekali per setelan. Diukur sekali di data M15 yang sama (21.683 baris, 21 setelan, 6 tanggal, 3 thread): 79 detik CPU, dulu 310, dan selesai dalam 29 detik, dulu 165. H1: 25 detik CPU, dulu 69.
- **Mesin pohon model candle** (`rust/src/candle/gbdt.rs`). Gradien kuantil hanya tau atau tau - 1, jadi tiap bin cukup dua hitungan: jumlah baris dan jumlah baris di atas tebakan. Keduanya dibawa dalam satu bilangan bulat, jadi menghitung satu baris cukup satu penjumlahan dan hasilnya tepat. Anak yang besar juga didapat dari induk dikurangi anak kecil. `candle fit --profile cepat` di 65.361 bar M5: 148 detik CPU, dulu 340, dan selesai dalam 62 detik, dulu 151.
- **Memori trading disusun dengan numpy untuk semua bar sekaligus**: hasil tiap rencana (`memory.outcomes`) dan ukuran regime di `confluence` (Hurst, variance ratio, autokorelasi, entropi tanda, rata-rata dan simpangan bergulir). Memori M15 sekarang 4 detik, H1 2,4 detik.
- **Latihan otomatis bergiliran dengan GPT.** Putaran Pelatih Rust (Belajar terus) tetap jalan saat model GPT candle dilatih atau prosedur latih berjalan, karena satu putaran sekarang cuma puluhan detik di beberapa thread berprioritas rendah. Pekerjaan berat (otak neural, ensemble, pohon candle) tetap menunggu, dan kartu Latihan otomatis menulis alasannya. "Mesin sibuk" sekarang dihitung dari waktu CPU yang tidak di-nice (pekerjaan Anda sendiri, dibaca dari `/proc/stat`), bukan beban rata-rata yang ikut menghitung latihan berprioritas rendah. Tidak ada pekerjaan yang mulai bila memori bebas di bawah 700 MB.

**Diperbaiki**

- Saat tidak ada harga live, memori trading dibangun dua kali tiap putaran Pelatih Rust: sekali dengan spread 0, lalu sekali lagi dengan spread terakhir. Di M15 itu sekitar 79 detik. Sekarang spread ditentukan dulu (harga live, atau spread terakhir yang terlihat) dan memori dibangun sekali. Pemanggil lain yang tidak membawa spread memakai spread memori yang terakhir, bukan membangun ulang dengan spread 0.

**Teruji**

- Hasilnya sama dengan kode lama. H1: semua angka laporan identik (juara, ronde, ujian, walk-forward, 40 dari 40 baris papan pencarian). M15: juara, ronde, ujian, dan walk-forward sama, sedangkan 2 dari 21 baris papan pencarian beda tipis karena histogram f32 bisa membalik pilihan potongan yang nyaris seri. Model candle: pohonnya identik dengan pembangun lama bila jumlahnya dihitung tepat, dan di tau 0,5 identik dengan kode lama apa adanya. Di tau 0,1 dan 0,9 kode lama membulatkan jumlah f64, jadi jalurnya bisa bercabang setelah ratusan pohon. Di data asli rugi ujiannya 0,98898, dulu 0,98896.
- `memory.outcomes` sama persis dengan loop lama; ukuran regime dan rata-rata bergulir sama sampai 1e-12. 158 tes program Rust lulus, clippy bersih, dan tes Python yang tersentuh lulus.
- Semua waktu diukur sekali per versi dengan GPT candle berjalan di latar, jadi angka waktu tunggu ikut dipengaruhi beban saat itu. Profil `besar` model candle belum diukur ulang.

## 2026-12-15: kolom kanan halaman trading dibagi tiga tab

Permintaan: fitur learning dibungkus jadi satu tab, AI trade satu tab, supaya halaman trading enak diklik. Panel-panelnya tidak berubah isi; hanya dikelompokkan. Halaman dibaca dari disk tiap dimuat, jadi tab langsung terlihat setelah halaman dimuat ulang (tanpa memulai ulang server).

**Baru**

- Tab **Manual** (tiket, usulan kuantitatif, Level, waktu & siklus, Berita, Backtest, Akun), **Learning** (Model candle, Pelatih Rust, Ensemble, Latihan otomatis) dan **AI trade** (LLM Analyst dengan Otak neural, Auto trade, Simulasi live, Tinjauan LLM). Pilihan tab diingat di browser; panah kiri dan kanan, Home, dan End berpindah tab; di HP tab-nya selebar layar.
- Titik di nama tab bila ada yang sedang jalan: **Learning** saat ada model yang dilatih (model candle, Pelatih Rust, otak neural, atau pekerjaan Latihan otomatis); **AI trade** kuning saat simulasi berjalan dan merah saat auto trade berjalan. Auto trade yang sedang mengirim order tidak lagi bisa luput karena panelnya ada di tab lain.
- **Isi tiket** (dari rencana Analyst atau skenario candle) membawa ke tab Manual tempat tiketnya, dan di HP menggulung halaman ke tab itu.
- Panel Level, waktu & siklus punya pilihan timeframe sendiri. Isinya sama dengan timeframe LLM Analyst (satu pilihan untuk rencana, otak neural, dan level), jadi mengubahnya di salah satu tab mengubah keduanya.
- Panel Pelatih Rust, Ensemble, Latihan otomatis, dan Tinjauan LLM yang berada di tab yang tidak terlihat dimuat pelan seperti panel yang dilipat, lalu dimuat seketika saat tabnya dibuka.

**Diperbaiki**

- Kontras teks di panel yang kini tampil di tab: pil merah (SELL, risk-off) hanya 3,9 sampai 4,4:1 dan kini memakai warna teks merah yang lolos 4,5:1; teks abu di kartu rencana Analyst yang berwarna hijau atau merah 4,32:1; abu di baris harga pada tabel level 4,15:1.

**Teruji** (Chromium, data nyata dari server trading, 1440 dan 360 px, tema gelap dan terang)

- Tab berpindah dengan klik dan papan ketik (panah tidak ikut menggeser chart), pilihan bertahan setelah halaman dimuat ulang, titik aktivitas menyala dan padam mengikuti status, Isi tiket pindah ke tab Manual dengan SL dan TP terisi, tidak ada galat konsol, tidak ada luapan horizontal, dan semua teks di kolom kanan (591 teks di tab terpadat) minimal 4,5:1.

## 2026-12-15: pencarian Rust yang tidak berhenti, tanpa mengaku untung karena kebetulan

Panduan ada di `docs/trading.md`, bagian "Pelatih Rust" (paragraf "Belajar terus"). Permintaan: biarkan belajar dengan uji mundur selalu jalan supaya model menemukan model terbaiknya. Pencarian yang tidak berhenti tidak bisa menciptakan keunggulan yang tidak ada di data, jadi bagian yang paling banyak dikerjakan adalah penjaga supaya setelan yang kebetulan bagus tidak dianggap terbukti.

**Baru**

- **Belajar terus.** Selama mesin tenang, tiap 15 menit satu putaran lebar: setelan baku, 12 setelan acak yang baru (undiannya berbeda tiap putaran dan tetap bila putaran yang sama diulang), dan setelan yang sedang dipakai, semuanya pada tanggal uji mundur yang sama. Di program Rust: `squidwings trade fit --explore 12 --explore-seed N --incumbent model.json` (batas 64 setelan acak; model yang tidak terbaca hanya menjadi peringatan).
- **Model yang berjalan tidak diganti karena selisih kecil.** Juara baru harus unggul lebih dari 15% skor dari setelan yang sedang dipakai pada tingkat juara yang sama (`walk::settle`). Bila setelan itu menang lagi dan modelnya masih segar (kurang dari 2 jam), tidak ada yang ditulis ulang; bila sudah lebih tua, model dilatih ulang dengan baris terbaru.
- **Ujian tidak ikut memilih dan tidak diundi ulang.** Tiap setelan dilatih dengan benih tetap, jadi ujian satu setelan pada baris yang sama menghasilkan angka yang sama, siapa pun yang bertanya. Putaran tidak bisa mengulang undian sampai ujian kebetulan bagus.
- Kartu "Belajar terus: pencarian tanpa henti" di panel Pelatih Rust (jumlah putaran dan percobaan, setelan yang paling sering juara, enam putaran terakhir dan hasilnya, batas t yang sedang berlaku) dan tombol **Jeda belajar terus** / **Lanjutkan belajar terus** (`POST /api/quant/rust/always`). Server yang lebih tua dari fitur ini menampilkan "belum memuat belajar terus, mulai ulang servernya", bukan tombol yang tidak berfungsi.
- Sakelar: `TRADING_RUST_ALWAYS` (`on` bawaan, `off` mematikan), `TRADING_RUST_EXPLORE` (jumlah setelan acak per putaran, 0 sampai 64, bawaan 12), dan berkas jeda `always.json` dari tombol. Bila baris tidak berubah selama 8 putaran (pasar tutup) jaraknya menjadi 4 jam; putaran yang gagal dicoba lagi 1 jam kemudian.

**Penjaga kebetulan**

- Makin banyak setelan berbeda yang pernah menang pada ujian yang hampir sama (tumpang tindih 50% atau lebih), makin tinggi t yang dituntut: t minimum ditambah perkiraan nilai terbesar dari n tarikan acak (rumus Blom). n = 1 menuntut 1,0; n = 2 menuntut 1,59; n = 5 menuntut 2,18; n = 10 menuntut 2,55; n = 20 menuntut 2,87. Setelan yang sama menang lagi dihitung satu. Ini penjaga kasar, bukan bukti: bukti yang jujur tetap "Untung sejak dilatih".
- Kandidat yang ujiannya terlalu tipis untuk dinilai (kurang dari 20 transaksi) tidak menggantikan model yang ujiannya cukup, selama model lama belum rugi pada data baru.
- Putaran yang tidak mengubah apa-apa tidak lagi memenuhi catatan perubahan di panel.

**Terukur 2026-12-15** (XAUUSDcheck dari EA, ujian dari 2026-10-26, di laptop ini dengan prioritas terendah, mesin tetap dipakai)

| | Putaran | Setelan dicoba | Juara | Ujian akhir |
|---|---|---|---|---|
| M15 | 1: 46,3 detik | 115 | d5 e5 h400 l50 n120 baru c1 v3 p70 | 183 transaksi, menang 71%, +36,4 R, t 2,13 |
| M15 | 2: 46,9 detik | 120 | d4 e3 h150 l100 n120 c0.5 v3 p70, skor 23,3 melawan 16,5 setelan yang berjalan, jadi diganti | 122 transaksi, menang 73,8%, +26,3 R, t 1,85 |
| H1 | 1: 12,6 detik | 115 | d3 e5 h150 l50 n120 c0.25 v2 p65 | 0 transaksi di ujian |

Empat putaran M15 berikutnya (enam putaran, 715 percobaan setelan, 46 sampai 54 detik per putaran): juara berganti satu kali, di putaran 2. Di empat putaran sesudahnya setelan yang berjalan menang lagi, jadi tidak ada yang diganti, walaupun 48 setelan acak baru ikut diuji. Satu pencarian biasa tetap 55 setelan (sekitar 22 detik di M15); putaran lebar sekitar dua kali itu. Keduanya belum dipercaya: M15 kalah dari rencana tetap (jual SL2/TP3 +63,5 R dibanding +26,3 R), H1 hanya punya 0 transaksi ujian (perlu 20). Mode Auto trade `rust` tetap menolak jalan selama modelnya belum dipercaya. Putaran kedua juga menunjukkan kebetulan itu nyata: dua setelan berbeda menang pada ujian yang hampir sama dalam dua putaran, sehingga t yang dituntut sudah naik dari 1,0 menjadi 1,59.

**Perlu mulai ulang**

Kode baru (Python dan Rust) baru dipakai setelah server trading dimulai ulang; server yang berjalan sekarang berkode lama dan tidak membuat putaran ini.

## 2026-12-15: kegagalan menilai bar baru tidak lagi diam, hasil akhir GPT xl

**Diperbaiki**

- Penilaian bar baru untuk model Rust ("untung sejak dilatih") yang gagal kini terlihat. Sebelumnya hanya satu baris log, dan panel terus menampilkan angka lama seolah terkini: semalam server yang masih berkode lama tidak bisa membaca model baru ("ukuran memori berubah sejak model ini dilatih") dan angkanya membeku berjam-jam tanpa ada yang tahu. Kini panel menulis "Penilaian bar baru gagal (kapan): alasan", dan peringatan itu hilang begitu satu penilaian berhasil. Model baru mulai tanpa catatan gagal dari model lama.
- Pandangan terbaru yang gagal dibuat menampilkan alasannya, bukan "menghitung pandangan terbaru..." selamanya, dan dicoba lagi paling cepat 30 detik kemudian, bukan di tiap polling 4 detik (dulu tiap polling memulai kerja yang sama dan hasilnya dibuang). Pandangan yang masih disiapkan (tabel candle) tetap dicoba di polling berikutnya.

**Terukur**

- Pelatihan GPT xl selesai di batas 4 jam (14 Des 23:16 sampai 15 Des 03:16), 386 epoch pada 65.265 bar M5. Epoch terbaik 337 (skor ujian 0,99858 dari tebakan tanpa otak): error ujiannya hanya 0,06% lebih baik dari model Rust yang menjadi titik mulainya, tanpa keunggulan arah; pita 10 sampai 90% 96,6% dari tanpa otak. Setelah itu model terlalu menghafal (selisih cek dan latih 1,8 poin, batas 1). Hasilnya sejalan dengan yang lama: model candle tidak punya keunggulan arah, hanya pitanya yang sedikit lebih baik.

## 2026-12-14: rasio 10 transaksi paling banyak 3 rugi, peluang yang dikalibrasi, candle AI sebagai kolom

Panduan ada di `docs/trading.md`, bagian "Pelatih Rust". Pelatih Rust (uji mundur uang) kini digabung dengan model candle dan diminta belajar mendekati data asli: peluang yang dikatakannya harus sama dengan yang terjadi di baris yang tidak dilihatnya, dan 10 transaksi paling banyak 3 rugi. Belum ada bukti untung di pasar nyata.

**Baru**

- Kepala kedua di pohon Rust belajar apakah sebuah rencana menang, dengan kalibrasi isotonik (`rust/src/trade/calib.rs`) pada baris validasi yang tidak ikut melatih. Model hanya masuk bila peluang menang terkalibrasinya melewati batas (0, 0,65, 0,70, 0,75, 0,80 dicoba per setelan), dan batas edge per tanggal dipilih dengan syarat pangsa menang validasi sedikitnya 70%. `squidwings trade fit --ratio 0.7`; `TRADING_RUST_WIN_RATIO` (0 mematikan syarat). Berkas model desain lama ditolak dengan pesan "latih ulang".
- Ujian dan uji mundur kini melaporkan menang dan rugi, batas bawah menang (Wilson, 95%), berapa blok 10 transaksi yang paling banyak 3 rugi, 10 berturut-turut yang terburuk, rugi beruntun terpanjang, peluang yang dikatakan lawan yang terjadi, serta tabel dan galat kalibrasi. Model ditolak bila rasio menang ujiannya di bawah yang diminta.
- `quant/candle_features.py`: 22 kolom dari model candle (peluang naik, tebakan tengah, lebar pita, tertinggi dan terendah, di 15 menit, 30 menit dan 1 jam) dengan tebakan out-of-fold untuk bar yang dipakai melatih model candle. Satu himpunan kolom "tanpa candle" dicoba berdampingan; model yang dilatih dengan model candle lain dinyatakan basi dan dilatih ulang. `TRADING_RUST_CANDLE=off` mematikan kolom ini.
- Auto trade berhenti sendiri bila lebih dari **rugi maks. dari 10 transaksi** (bawaan 3, 0 mematikan) dari 10 transaksi terakhir run itu rugi; posisi yang terbuka diurus sampai tutup dulu. Isian baru di kartu Auto trade, dan kartu menampilkan 10 transaksi terakhir lawan batasnya.
- Mode Auto trade **Model Rust & LLM sepakat**: LLM ditanya hanya saat Rust mau masuk, dan order keluar hanya bila LLM menyebut sisi yang sama; stop dan target tetap rencana Rust.
- Kartu Pelatih Rust: kotak rasio (menang dari berapa transaksi, batas bawah, blok 10, peluang yang dikatakan lawan yang terjadi, tabel kalibrasi, apakah candle AI dibaca), papan setelan dipangkas ke 12 teratas dengan kolom Menang.

**Diperbaiki**

- Pelatih GPT yang mati di detik pertama ("worker Rust: belum tersedia") saat program Rust sedang dibangun ulang: tebakan awal GPT menunggu build selesai, dan `process_alive` kini menganggap proses zombie sudah mati sehingga kunci build yang ditinggalkan pelatih yang gagal tidak menahan build berikutnya. Langkah GPT di prosedur latih kini gagal dengan baris terakhir log bila pelatih berhenti dalam 30 detik, bukan melapor selesai.
- Auto trade dan simulasi live memutuskan dari memori bar yang baru tutup. Sebelumnya otak menjawab dari memori bar sebelumnya selagi yang baru dibangun di latar (mode Rust sudah benar).
- Total hasil sejak dilatih menghitung menang dan rugi hanya dari segmen yang mencatatnya.
- Kolom candle AI tidak lagi dibaca dari tebakan out-of-fold milik model candle yang lebih lama: setelah model candle dilatih ulang, tanda tangan kolom kosong sampai `out_of_fold` membuat tebakan baru untuk model itu, sehingga model Rust tidak pernah belajar dari kolom yang bukan milik model candle yang dipakai.
- Kontras teks di halaman trading: merah untuk teks (SELL, angka rugi, "10 terakhir") hanya 4,48:1 di kartu, abu-abu di sisi Beli 3,8:1 sampai 4,2:1, dan tema terang punya 28 teks di bawah 4,5:1 (abu-abu, pil kuning, tanda merek). Kini warna teks merah (`--sell-text`) dan token tema terang di `exchange.css` memenuhi 4,5:1; dicek di browser pada 1440 dan 360 piksel, tema gelap dan terang, 0 teks di bawah batas, tanpa error konsol dan tanpa geser mendatar. Tes `test_red_and_muted_text_hold_four_and_a_half_to_one_on_every_panel` menjaganya.

**Terukur 2026-12-14** (XAUUSDcheck dari EA, ujian dari 2026-10-26, uang pada 0,01 lot, satu pencarian 17 sampai 40 detik)

| | Ujian akhir | Peluang yang dikatakan | Blok 10 transaksi | Pembanding |
|---|---|---|---|---|
| M15, 21.653 baris | 128 transaksi, menang 93 (72,7%, batas bawah 65,8%), +26,1 R (+231 USD), t 1,83, rugi beruntun 4 | 72,3% | 8 dari 12 blok paling banyak 3 rugi; terburuk 6 rugi | selalu jual +32,5 R, rencana tetap (jual SL2/TP3) +73,5 R, acak -1,8 R |
| H1, 5.359 baris | 36 transaksi, menang 22 (61,1%), -2,2 R | 73,6% | 2 dari 3 blok; terburuk 7 rugi | selalu jual +34,7 R, rencana tetap +30,9 R |

Kalibrasi di seluruh baris ujian dekat dengan kenyataan (galat rata-rata 1,2 poin di M15 dan 0,7 poin di H1), jadi peluang yang dikatakan model bisa dibaca apa adanya. Namun pada transaksi yang diambil, M15 mencapai rasio (72,7%) sedangkan H1 terlalu yakin 12,5 poin.

Kesimpulan jujur: **keduanya belum lulus ujian** (M15 menang 73% tetapi kalah dari "selalu jual" dan rencana tetap karena 2026 turun; H1 rugi di ujian), jadi Auto trade mode Rust tetap menolak jalan. Itu aturan yang sengaja dipertahankan, bukan kekeliruan.

**Batas yang harus diingat**

- Ujian M15 hanya tujuh minggu dari satu rezim; 128 transaksi dengan batas bawah 66% belum membuktikan 70% sebenarnya. Di uji mundur M15 lima dari enam tanggal tidak berdagang karena tidak ada batas yang memenuhi rasio di validasi; satu-satunya tanggal yang berdagang menyumbang 30 transaksi.
- 55 percobaan pada tanggal yang sama membuat pemenang terpilih dari banyak undian: di H1 uji mundurnya menang 80% (59 transaksi) lalu ujian 61%. Ujian akhir tidak pernah ikut memilih, itu sebabnya angka ujian yang dipakai.
- Candle AI dipilih di H1 dan tidak di M15 (di sana setelan tanpa candle menang), jadi manfaatnya belum konsisten. Tebakan out-of-fold memakai lima blok berurutan, sehingga lipatan uji mundur punya kebocoran ringan waktu latih; ujian dan baris live memakai tebakan murni dari masa lalu.
- Dengan peluang menang sebenarnya 70%, sekitar 35% dari blok 10 transaksi tetap berisi 4 rugi atau lebih (butuh sekitar 79% supaya 90% blok bertahan di 3 rugi). Batas "3 dari 10" di Auto trade karena itu akan sering menghentikan run; menyalakannya lagi mulai menghitung dari nol.
- Server trading yang sedang hidup harus dijalankan ulang supaya kode baru termuat; EA terputus sekitar 3 detik. Pelatihan GPT xl (4 jam) sedang berjalan sebagai proses sendiri dan tidak terhenti oleh itu; hasilnya belum ada.

## 2026-12-14: pelatih Rust yang dipilih dari untung uji mundur

Panduan ada di `docs/trading.md`, bagian "Pelatih Rust". Ini membuat pembelajaran jalan sendiri dari harga yang dikirim EA, di Rust, dengan setelan yang dipilih dari untung uji mundur. Belum ada bukti untung di pasar nyata; angka yang terukur ada di bawah, lengkap dengan yang tidak menguntungkan.

**Baru**

- Perintah `squidwings trade fit|refit|score|predict` (`rust/src/trade`): pohon yang belajar langsung dari hasil uang 24 rencana (dalam ATR, setelah spread), satu struktur pohon dengan 24 nilai di tiap daun, beberapa pohon dirata-rata, keputusan = nilai rencana dikurangi 0,5 kali selisih antar pohon. Pencarian sembilan setelan di enam tanggal uji mundur (latih sebelum tanggal, dagang sesudahnya, satu posisi sekali), dipilih dari jumlah transaksi dikali batas bawah rata-ratanya; ujian akhir 15% terbaru tidak pernah ikut memilih. 23 tes Rust.
- `quant/rust_trader.py`: menyiapkan memori untuk Rust, menjalankannya di prioritas terendah, memutuskan model baru menggantikan yang lama atau tidak, dan menyimpan "untung sejak dilatih" (model yang tersimpan didagangkan pada baris baru yang belum pernah dilihatnya; satu-satunya angka di luar sampel yang tumbuh sendiri).
- Latihan otomatis menjalankannya paling dulu untuk M15 dan H1: pencarian penuh bila belum ada model, seminggu, atau model lama rugi di baris baru; latihan ulang ringan tiap 12 bar baru. Hanya satu pencarian atau latihan ulang yang jalan sekali, juga bila tombol dan pelatih otomatis memintanya bersamaan, supaya laptop tetap enak dipakai.
- Kartu **Pelatih Rust** di panel (ujian lawan selalu beli, selalu jual, rencana tetap, masuk acak; uji mundur per tanggal; untung sejak dilatih; setelan yang dicoba; ukuran yang dipakai; tabelnya muat di layar 360 px tanpa bergeser ke samping), `GET /api/quant/rust` dan `POST /api/quant/rust/train`.
- Mode **Model Rust** di Auto trade. Start ditolak sampai modelnya lulus ujian: sedikitnya 20 transaksi, total positif, t sedikitnya 1, masih positif dengan biaya tambahan 0,05 ATR, separuh lipatan yang berdagang untung, lebih baik dari masuk acak, dan lebih dari satu rencana tetap yang dipilih dari data latih.
- Kolom baru `pay_buy_*` dan `pay_sell_*` (hasil rencana acuan beli dan jual di baris-baris terakhir yang hasilnya sudah selesai); kolom yang hanya menyebut kapan (`tm_month_pos`, bulan, siklus 128 dan 256 hari) dibuang sampai datanya tiga tahun.
- `TRADING_RUST_PNL`, `TRADING_RUST_SET`, `TRADING_RUST_LOTS` (lihat `addons/trading/env.enterprise.example`).

**Terukur 2026-12-14** (XAUUSDcheck dari EA, spread 0,15, ujian dari 2026-10-26, uang pada 0,01 lot)

| | Uji mundur (6 tanggal) | Ujian akhir | Selalu jual | Rencana tetap | Acak |
|---|---|---|---|---|---|
| M15, 21.648 baris | +50,1 R, 283 transaksi, untung di 4 dari 6 lipatan | +36,4 R (+317 USD), 191 transaksi, rata-rata +0,19 R, t 1,29, turun terdalam 22,7 R | +54,5 R | +73,3 R | -4,8 R |
| H1, 5.358 baris | +47,2 R, 152 transaksi, untung di 6 dari 6 lipatan | +8,6 R (+115 USD), 85 transaksi, t 0,63 | +26,0 R | +18,8 R | +0,6 R |

Kesimpulan jujur: modelnya untung dan mengalahkan masuk acak dan "selalu beli", tetapi **kalah dari "selalu jual"** dan dari satu rencana tetap di ujian, karena 2026 turun dari puncak. Jadi belum lulus ujian dan Auto trade mode Rust belum bisa dijalankan. Sebagian besar untungnya adalah arah pasar, bukan kemampuan memilih.

**Batas yang harus diingat**

- Rancangannya disetel setelah melihat ujian pertama (kolom penanda tanggal dibuang, kolom `pay_*` ditambah, dan syarat "lebih dari rencana tetap" dipasang), jadi angka ujian di atas sedikit terlalu optimis. Ujian yang bersih mulai dari sini adalah "untung sejak dilatih", yang tumbuh sendiri selagi EA mengirim harga.
- Datanya sebelas bulan dengan satu rezim besar (naik sampai puncak awal tahun, lalu turun), spread dianggap tetap 0,15 untuk seluruh riwayat, dan sembilan setelan dicoba pada tanggal yang sama. Sembilan percobaan membuat satu yang untung kebetulan lebih mudah muncul; ujian dipisah karena itu.
- Server trading yang sedang hidup harus dijalankan ulang (Ctrl+C lalu `python main.py trading`) supaya kode dan panel baru termuat; EA terputus sekitar 3 detik.

## 2026-12-13: lab latihan trading (data gratis, suara berbobot, uji mundur, latihan otomatis)

Panduan lengkap ada di `docs/trading.md`, bagian "Lab latihan". Belum ada bukti bahwa ini menghasilkan untung di data live; yang sudah terukur dicatat di bawah.

**Baru di panel trading**

- Kartu **Ensemble**: tiap pertimbangan (15 aturan, bobot uji mundur yang untung, otak neural, model candle) memberi suara, dan bobotnya dihitung ulang dari panggilan yang hasilnya sudah matang. Yang tidak terbukti dibisukan, yang terbalik dibaca terbalik, dan ia menahan diri bila suaranya sedikit atau uji mundurnya belum meyakinkan. Kartunya menampilkan perbandingan dengan selalu buy, selalu sell, dan suara rata.
- Mode **Ensemble suara berbobot** di Auto trade (tanpa LLM; SL 1,5 dan TP 2 ATR).
- Kartu **Latihan otomatis**: saat web trading hidup, latihan cepat jalan sendiri (otak, bobot ensemble, pohon Rust `cepat`), satu pekerjaan sekali di prioritas terendah. Hasil yang lebih jelek dibuang. `TRADING_AUTO_TRAIN=off` mematikannya. Tombol prosedur latih (data, pohon Rust, out-of-fold, GPT, putusan) dan **Sinkron data gratis** ada di kartu yang sama.
- Kartu **Tinjauan LLM atas trade saya**: posisi yang dibuka dan ditutup pengguna diukur dari harga M5, lalu LLM menulis kenapa kira-kira dibuka dan bagaimana penutupannya dibanding pembukaannya. Auto trade tidak ikut. Maksimal 20 panggilan model sehari (`TRADING_REVIEW_MAX_PER_DAY`).

**Pelatihan**

- Otak neural dilatih dengan turnamen (banyak kandidat berjalan berdampingan, yang lemah dibuang tiap putaran). Sekali ukur di XAUUSD M15 asli: sekitar 80 detik, lawan 792 detik jalur lama. `TRADING_BRAIN_ENGINE=classic` mengembalikan jalur lama.
- Uji mundur: jaringan dilatih hanya dengan data sebelum tanggal lampau, berdagang di minggu sesudahnya, dan bobotnya disimpan hanya bila untung.
- Data gratis tanpa kunci (PAXG, Yahoo harian, CFTC, imbal hasil Treasury) masuk sebagai kolom makro. Riwayat proxy PAXG sudah diadu: ia membuat pohon Rust cepat lebih buruk di ujian yang sama (99,101% lawan 98,612% dari tebakan tanpa otak), jadi mati bawaan dan hanya dicoba bila diminta.
- Pohon Rust: `--exam-of` membuat dua model diuji di bar ujian yang persis sama, dan model baru menggantikan yang lama hanya bila lebih baik.

**Keandalan dan keamanan**

- API baru di `/api/quant` (`ensemble`, `training`, `pipeline/*`, `free/sync`, `reviews*`): membaca tanpa token, memulai kerja dengan token seperti aksi trading lain. Angka NaN keluar sebagai `null`.
- Sumber data hanya dari lima host yang tertulis di kode.
- Belum diuji: langkah GPT di prosedur latih belum pernah dijalankan sungguhan (hanya dengan pelatih tiruan), dan tinjauan trade belum dicoba dengan model dan trade sungguhan.

## 2026-12-10: pemeriksaan fungsi inti (semua tool dan API web)

**Keamanan**

- **Model tidak bisa lagi memindahkan folder kerja tool.** Harness kini selalu mengisi `workspace_path`; sebelumnya jawaban model yang menyertakannya bisa menulis atau menghapus file di luar folder chat.
- `discard_changes` dan `security_scan` bekerja di folder chat. Sebelumnya keduanya mengarah ke source SquidWings sendiri.

**Keandalan**

- Argumen `null` dari model dianggap tidak diisi. Sebelumnya 50 tool gagal dengan error Python.
- Input yang salah ke API web dijawab 4xx, bukan 500: JSON terlalu dalam atau berisi NaN, judul chat bukan teks, id pesan grup yang terlalu besar, byte NUL di path IDE, dan nama atau angka proyek Studio yang salah.
- Skor kemiripan teks panjang kini benar (teks yang hampir sama dulu dinilai jauh lebih berbeda), dan selesai sekitar satu detik.
- Alur video yang selesai tanpa membuat proyek tidak lagi menyuruh membuka proyek yang tidak ada.
- Tim agent dan Telegram: saat gagal, pesannya menyebut penyebabnya (misalnya API key ditolak), bukan `All team members failed`. Pesan saldo habis (402) juga berbahasa Indonesia.
- Telegram `/baru` kini benar-benar memulai topik baru di chat bawaan: percakapan lama tetap tersimpan, tapi tidak lagi dikirim ke model (dulu seluruhnya masih ikut terkirim).
- PDF yang terpotong kini dilaporkan tidak bisa dibaca (dulu model menerima kode sumber PDF-nya sebagai "isi"), dan berkas rusak lain dijelaskan dengan bahasa biasa, bukan pesan error mentah dari pembaca berkas.
- Database: SQL yang tidak pernah selesai (misalnya `WITH RECURSIVE` tanpa `LIMIT`) kini dihentikan setelah 30 detik, termasuk dari tool agen; dulu satu core CPU terpakai terus sampai aplikasi dimatikan. Impor `.sql` dibatasi 10 menit.
- Tool SQL agen (`sqlite_query`, `sql_check`): SQL tidak bisa lagi menulis file di luar database yang dibuka, query tanpa akhir dihentikan, dan database bernama seperti `laporan #2.db` terbaca benar (dulu tampak kosong).
- Kolom Chat ID Telegram kini mengingatkan: pakai id chat pribadi, karena semua anggota grup akan diperlakukan sebagai pemilik.
- Tombol Stop (juga `/batal`) sekarang benar-benar menghentikan perintah yang sedang jalan; dulu giliran tampil berhenti tapi perintahnya terus berjalan di latar belakang. Berlaku juga untuk konversi PDF dan pencarian peta.
- Studio (mesin C cadangan): render multi-thread tidak lagi sesekali salah piksel (satu baris di-blur dua kali) atau crash; terukur 16 dari 300 render pada 8 thread sebelum diperbaiki, kecepatannya sama.
- Tombol Telegram ("Buka lengkap", menu SquidWings) tidak lagi mati seharian saat Cloudflare menghapus tunnelnya: keeper mengenalinya, membuka tunnel baru, dan mengirim link baru ke Telegram.
- Hasil tool tidak lagi dirusak sebelum sampai ke model. Dulu teks dipotong di 8.000 karakter, daftar di 100 item, dan gambar yang diperiksa tool ikut terpotong (Gemini menolak: "Base64 decoding failed"). Sekarang utuh sampai batas 120.000 karakter, jadi output besar memakai token lebih banyak; model berjendela kecil dibatasi sesuai jendelanya. Kalau model tetap gagal, percobaan ulang dikirim tanpa gambar.
- Sensor rahasia pada hasil tool tidak lagi mengenai kode biasa (mis. `password = request.form[...]`), `style_pick` dan `password_generate` kembali memberi hasil, dan file tidak bisa ditimpa dengan tanda `***REDACTED***`. Rahasia yang ditulis langsung dan kunci API tetap disensor.
- Satu error di server tidak lagi membuat permintaan berikutnya gagal dengan "Server Python belum menjawab". Error dicatat di log dan dijawab dengan pesan yang jelas.
- Setelan alur dengan tipe yang salah (jadwal, node, tombol, posisi) kini ditolak dengan pesan, bukan error server.
- Telegram: lokasi, tempat, dan kontak yang dikirim kini diterima (bot memang meminta lokasi, tapi dulu kirimannya diabaikan).
- Telegram: balasan panjang (misalnya skrip) tidak lagi hilang. Pesan dipotong di batas baris atau kata tanpa merusak format, jadi tiap bagian diterima Telegram.

**Terminal**

- `/create` tidak lagi mematikan chat terminal setelah `/ws` (data sekarang tinggal di luar checkout), dan menolak path di luar proyek aktif. Perintah garis miring yang gagal kini menampilkan pesannya dan chat tetap jalan.
- Saat semua model mode Auto gagal, pesannya menjelaskan sebabnya dalam bahasa Indonesia (di terminal dan web), bukan `Error:` mentah.
- Pengaturan tampilan terminal (`/format`, `/theme`) disimpan di folder data, bukan di dalam folder source. File lama dipindahkan otomatis.

## 2026-12-10: perbaikan dari pemeriksaan menyeluruh (keamanan, keandalan, tampilan)

**Keamanan**

- **Penjaga perintah memeriksa dua kali.** File rahasia yang disentuh lewat jalur tersamar, hapus massal lewat keluaran perintah lain, dan isi environment yang dialirkan ke jaringan kini ditolak. Mengunggah file lokal dari chat yang berisi teks dari luar sekarang minta persetujuan, sama seperti sudo dan `git push`.
- **Berbagi halaman hanya menyertakan file yang dipakai halamannya.** Sebelumnya `.json`, `.csv`, `.txt`, dan skrip di sebelahnya ikut terbit. File yang namanya terdengar rahasia tidak pernah ikut, dan tool menyebutkan apa yang ditahan.
- **Jawaban model tidak bisa lagi mengubah tampilan aplikasi atau menggambar formulir palsu** (chat, Grup AI, IDE, Studio).
- **Ekspor CSV tidak lagi membawa rumus** yang bisa berjalan saat dibuka di Excel; impor mengembalikannya seperti semula.
- **Log error tidak lagi mencetak isi variabel**, yang bisa memuat API key.
- Dependensi dengan celah yang sudah diketahui diperbarui: lopdf 0.42.0, soupsieve 4.1.4, serde_json 1.0.157, SQLite bawaan 3.54 (lewat rusqlite 0.43), dan esbuild 0.25 (hanya untuk membangun editor IDE).
- Dokumen kini jujur: sandbox tetap punya akses jaringan secara bawaan.
- Dari alert CodeQL: nilai dari file proyek Studio dan JSON alur impor di-escape, pesan antar-halaman hanya dikirim ke halaman asalnya, dan blok JSON aneh dari model atau catatan vault yang janggal tidak bisa lagi membuat server macet.
- Port game (8095) hanya dibuka bila add-on game aktif.
- IDE tidak lagi menampilkan folder chat kosong bernama id mentah; input file Studio punya nama dan tidak jadi perhentian Tab yang tak terlihat.
- Situs: tangkapan layar chat jadi gambar utama, diagram lapisan pindah ke bawah, klaim yang tidak terukur dibuang, tautan kontribusi dan lapor celah, dan blok kode bisa digeser dengan keyboard.
- README dipangkas (ringkasan Inggris di atas, badge tes) dan detailnya pindah ke `docs/menjalankan.md` serta `docs/pengaturan.md`. Ditambah SECURITY.md, CONTRIBUTING.md, kode etik, templat issue dan pull request, dan Dependabot bulanan.

**Keandalan**

- **Satu jawaban per chat.** Pesan dari tab kedua menunggu jawaban yang sedang berjalan, dan menghapus chat menghentikan jawabannya sehingga chat tidak muncul lagi.
- **Key yang ditolak (401, 402, 403) tidak lagi dilaporkan sebagai "429, tunggu".** Pesan pertama tanpa model menjawab dalam bahasa Indonesia dan menunjuk ke halaman Router.
- **Pemasangan baru langsung punya Tim agent dan Grup AI.**
- **File yang teksnya tidak bisa dibaca kini dikatakan terus terang,** dan langkah unggah kembali menyebut jumlah halaman dan karakternya.
- Render yang gagal tetap membawa baris penyebabnya.
- **Clone baru tidak lagi kehilangan file sumber** (template video, sumber editor IDE) yang sebelumnya tertelan `.gitignore`. Tes yang tidak bisa jalan di clone bersih dilewati dengan alasan.

**Terminal**

- `/exit` dan `/quit` keluar dari chat, perintah yang salah ketik tidak dikirim ke model, dan baris log tidak lagi tercetak di tengah jawaban.

**Tampilan dan aksesibilitas** (diperiksa terhadap WCAG 2.2 AA: axe, jalan keyboard, layar 320 px, zoom 200%, jarak teks, kurangi gerak)

- Panel yang tertutup tidak lagi masuk urutan Tab; dialog menerima fokus dan mengembalikannya. Palet perintah (Ctrl+K) terbaca pembaca layar.
- Tombol tanpa nama atau salah nama diberi nama; jawaban selesai, berhenti, atau gagal diumumkan, dan judul tab mengikuti halaman.
- Kartu alur, kepala grup, dan node Peta tidak lagi menumpuk tombol di dalam tombol.
- Kotak penjelasan template dan kotak Jalankan tidak lagi menutupi langkah, peta, atau tombol zoom.
- Di HP, Peta dibuka pada ukuran yang terbaca; tombol muat semua tetap menampilkan seluruhnya.
- Router: tabel akun tetap di dalam kartunya, tombol periode tidak terpotong, angka biaya lebih kontras, dan titik tiruan jendela dihapus. Tombol ikon Database di HP tetap punya nama.
- Halaman yang tidak ada kini halaman berbahasa Indonesia dengan jalan pulang.
- Hapus chat: tombol Urungkan tampil 10 detik (sebelumnya 6) dan fokus keyboard pindah ke sana.
- Situs: judul langkah kembali sejajar dengan nomornya (tampil setelah situs diterbitkan ulang).

## 2026-12-10: AI bisa "melihat" gambar dan frame: warna dan tulisan beserta letaknya

- **Tool baru `image_look`.** Gambar, foto, screenshot, poster, pratinjau 3D, atau frame video diukur di Rust dan dijawab dengan kata dan angka: warna apa dan di bagian mana (kiri atas sampai kanan bawah), seberapa terang dan kontras, hangat atau dingin, titik yang pertama dilihat mata, ruang kosong untuk teks, dan setiap baris tulisan beserta kotaknya (piksel dan persen), warna tulisan dan latarnya, kontrasnya, apakah terbaca, dan apakah terlalu dekat tepi. Ada juga sketsa tata letak dari huruf. Untuk video, frame di detik yang diminta.
- **Model yang tidak menerima gambar tidak lagi membuang gambar yang kamu kirim.** Sebelumnya gambarnya dibuang diam-diam dan model menjawab seolah tidak ada gambar. Sekarang model mendapat hasil ukur gambarnya, dan diminta bertanya kalau isinya (siapa orangnya, benda apa) tidak bisa diukur.
- **Model yang bisa melihat gambar kini benar-benar melihat hasil kerjanya sendiri.** Render, cuplikan Studio, dan pratinjau 3D dikirim ke model sebagai gambar setelah tool selesai. Sebelumnya hasil tool hanya teks, jadi gambar itu tidak pernah terlihat.
- **Render dan cuplikan langsung diperiksa.** `video_render` mengukur frame awal, tengah, dan akhir; `studio_still` mengukur setiap detik yang diminta dalam ukuran penuh (supaya tulisan kecil terbaca); `model_3d` melaporkan warna pratinjaunya.
- **Unggahan gambar kini membawa tata letaknya**, dari satu kali baca OCR (teks dan posisinya dari bacaan yang sama, bukan dua kali baca; foto besar bisa makan beberapa detik).
- **OCR lebih teliti untuk teks kecil dan pendek.** Baris yang ragu atau sangat pendek (nomor halaman, angka "05") dibaca ulang dari potongannya sendiri yang diperbesar dua kali. Di render 1080p, "05" yang dulu terbaca "0" kini benar; slide 30 baris terbaca sama persis dengan aslinya. Warna tulisan diukur dari inti hurufnya, jadi kontras tidak lagi terbaca lebih rendah dari aslinya, dan judul tebal tidak lagi tertukar warnanya dengan latar.
- **Panduan baru `gerak`**: timing, easing (nama di Studio, GSAP, dan CSS), masuk dan keluar, stagger, gerak kamera 2D dan 3D, tipografi kinetik, lalu cek frame demi frame. **Panduan baru `baca-gambar`**: cara membaca hasil `image_look` dan memperbaiki dari angkanya. `sutradara`, `adegan-3d`, dan `warna` kini memeriksa hasil lewat `image_look`, dan `sutradara` memimpin `gerak`.
- Batasnya jujur: `image_look` mengukur piksel, tidak mengenali benda, wajah, atau logo.

## 2026-12-10: AI paham sutradara, 3D, dan warna, dan tidak bingung oleh tumpukan panduan

- **Panduan baru `sutradara`.** Setiap video, film pendek, animasi, iklan, atau Reels dikerjakan seperti sutradara: brief, treatment, naskah final, shot list (ukuran shot, sudut, gerak kamera, alasan potong), color script, satu mesin pembuat, suara, lalu memeriksa framenya sendiri. Ia memilih mesinnya (Studio, adegan 3D, animate, motlab, Remotion) dan memanggil panduan lain sebagai kru.
- **Panduan baru `adegan-3d`.** Memilih jalur (objek Forma, three.js di video HyperFrames seperti video Letusan Toba, layer 3D Studio, game), lalu objek, cahaya tiga titik, lensa dan gerak kamera, material, tone mapping, dan melihat hasilnya.
- **Panduan baru `warna`.** Palet dari tujuan, color script antar-adegan, urutan grading (koreksi dulu, baru gaya, kulit dilindungi), `grade` dan LUT di Studio, perintah ffmpeg yang sudah dicoba, mewarnai ulang foto, dan cek kontras.
- **Panduan baru `asisten-pribadi`.** Jadwal, to-do, email, cari harga, anggaran. Jujur soal pengingat: chat tidak bisa berbunyi sendiri, jadi ia mengarahkan ke template Tim agent "Alarm bangun dan pengingat jadwal" (Telegram).
- **Satu pemimpin per permintaan.** Sebelumnya permintaan video bisa membawa empat panduan setara (sampai 31 ribu karakter), termasuk panduan desain web. Sekarang satu panduan memimpin dan dikirim utuh, krunya hanya daftar bagian yang dibuka saat perlu, dan panduan desain web tidak ikut ke video, 3D, atau foto. Contoh: video 3D logo dengan grading turun dari 30 ribu ke 14 ribu karakter panduan.
- **Diperbaiki: mode curhat di pertanyaan teknis.** "Pusing, error npm terus" dan "bingung kenapa render gelap" tidak lagi memuat panduan teman curhat. Curhat sungguhan tetap mendapatkannya.
- **Diperbaiki: panduan Rust di setiap bug.** Error npm atau Python tidak lagi membawa panduan Rust; bug Rust tetap mendapatkannya.
- Mengunduh atau meringkas video tidak lagi membawa panduan voice-over.

## 2026-12-10: pembukaan lewat tunnel lebih cepat, Tim agent dimuat saat dibuka, dan tampilan mode gelap di README dan situs

- **Membuka SquidWings lewat link HP jauh lebih hemat.** Setiap file statis di halaman kini punya sidik versi (`?v=...`) dan disimpan browser. Pembukaan kedua mengambil 25 dari 27 file langsung dari cache, hanya sekitar 1 KB yang lewat jaringan; sebelumnya browser menanyakan ulang setiap file. File yang diubah otomatis dapat sidik baru, jadi tidak pernah basi.
- **Kode Tim agent (sekitar 270 KB) baru dimuat saat Tim agent pertama kali dibuka**, bukan setiap halaman dibuka. Yang cuma memakai Chat atau Grup AI tidak perlu mengunduhnya.
- **Diperbaiki: ringkasan langkah agent salah hitung** untuk alat tanpa detail (misalnya alat database harness). "Membuat database; membuat tabel; menjalankan SQL" sempat terbaca sebagai satu langkah; sekarang "3 diubah · 1 dijalankan".
- Alat database harness (`hdb_*`) kini punya nama yang jelas di daftar langkah chat, misalnya "Membuat tabel" dan "Menjalankan SQL".
- **Tampilan mode gelap di README dan di squidwings.pages.dev**: chat, halaman Database (tab Desain), Tim agent (tab Peta), dan Grup AI di HP. Tangkapan layar asli dengan isi contoh.

## 2026-12-10: halaman chat lebih ringan dan lebih rapi

- **Halaman chat terbuka lebih ringan.** KaTeX (rumus) dan xterm (Terminal) tidak lagi dimuat setiap halaman dibuka, hanya saat pertama kali dipakai: sekitar 570 KB JavaScript (143 KB setelah gzip) berkurang dari setiap pembukaan, terasa di HP lewat tunnel. Rumus tampil sebagai teks aslinya sebentar, lalu berubah jadi rumus begitu KaTeX selesai dimuat.
- **Hapus chat bisa diurungkan.** Kotak konfirmasi bawaan browser diganti: chat langsung hilang dari daftar dan muncul tombol Urungkan selama 6 detik. Baru setelah itu chat benar-benar dihapus.
- **Daftar chat lebih bersih.** Label "WEB" di setiap baris dihapus; label hanya muncul untuk chat dari Telegram, terminal, atau Tim agent, dan letaknya di kanan supaya semua judul rata kiri. Di HP, ikon tempat sampah di setiap baris dihapus (hapus lewat tekan lama), dan barisnya lebih tinggi supaya gampang disentuh.
- **Diperbaiki:** judul di bagian atas sempat menampilkan "[web]" setelah pindah dari Tim agent atau Grup AI kembali ke Chat.
- Ringkasan langkah agent kini terbaca "3 dibaca · 1 diubah · 2 dijalankan", bukan "3 membaca · 1 menjalankan".
- Layar awal chat tampil lebih cepat: animasinya selesai dalam kurang dari setengah detik (sebelumnya sekitar 1,3 detik), dan kolom ketik langsung siap tanpa menunggu animasi.
- Panel "Sesi ini" di desktop tertutup sejak awal supaya chat punya ruang lebih lebar. Buka lewat tombol Sesi ini; pilihan buka atau tutupnya diingat.
- Diperbaiki: panel "Sesi ini" yang ditutup masih menyisakan garis 1 px di luar layar, sehingga halaman bisa tergeser ke samping.
- Daftar alur di Tim agent: semua nama alur kini rata kiri, berapa pun jenis langkah di depannya (ikon dibatasi tiga).

## 2026-12-09: Grup AI gaya iPhone, balasan yang tidak muncul, database harness, dan tombol Lainnya

- **Diperbaiki: chat di Grup AI tidak ada balasan saat dibuka lewat link HP.** Balasannya sebenarnya sudah ada, tapi tunnel Cloudflare menahan aliran kabar (SSE) sampai koneksinya selesai, jadi halaman tidak pernah menerimanya. Grup AI, Tim agent, dan Studio sekarang menerima kabar lewat WebSocket (`/ws/live`), yang lolos tunnel. Kalau koneksi putus, halaman tersambung lagi sendiri.
- **Grup AI ditata ulang seperti aplikasi pesan di iPhone.** Judul besar, tombol tulis grup, gelembung pesan berekor, kolom ketik berbentuk pil, dan panel Info berisi tombol besar (Anggota, Obrolan, Kosongkan), pilihan bersegmen, penghitung, dan sakelar. Grup yang belum diajak bicara menampilkan tombol saran untuk memulai. Tekan lama atau klik kanan pesan untuk Balas, Salin, atau menyebut pengirimnya.
- **Baru: Database harness** (menu Lainnya, Alt+9). Database SQLite milik kamu sendiri, dijalankan inti Rust. Buat database dan tabel dengan klik, isi seperti spreadsheet (klik dua kali untuk mengubah sel), filter, urutkan, dan hapus banyak baris sekaligus. Di tab Struktur, seret kolom untuk mengubah urutan, ubah tipe, tambah indeks dan relasi; datanya ikut pindah dengan aman. Di tab Desain, seret kartu tabel dan tarik garis dari kolom ke kolom tabel lain untuk membuat relasi. Ada juga tab SQL dengan riwayat, impor CSV, JSON, atau SQL (seret file ke halaman), ekspor, salin, cek kesehatan, dan VACUUM. Database milik harness (router, Grup AI, Tim agent) ikut tampil, hanya bisa dibaca, dan bisa disalin untuk diolah.
- **AI juga bisa memakai database ini** lewat tool `hdb_*`: membuat database dan tabel, membaca dan menambah baris, menjalankan SQL, serta impor dan ekspor file di folder kerja.
- **Keamanan:** SQL yang diketik tidak bisa menjangkau file lain (ATTACH dan VACUUM INTO ditolak), dan dari luar komputer ini setiap perubahan butuh PIN router.
- **Tombol Lainnya di menu samping.** Trading, Router, Database, Studio video, IDE, Game, dan halaman add-on kini ada di satu lembar berisi ikon (Alt+0), jadi menu samping cukup berisi Chat, Tim agent, dan Grup AI. Halaman yang sedang dibuka tetap terlihat namanya di tombol Lainnya.

## 2026-12-09: prompt lebih hemat token, rincian isi prompt, dan key istirahat 15 detik

- **Riwayat chat kini bisa kena cache provider di setiap giliran.** Log 30 hari terakhir: 148 juta token input lawan 2,7 juta output, dan hanya 36,5% yang dilayani cache. Penyebabnya, jam, memori vault, chat lama, panduan skill, dan briefing ditempel ke pesan system, yang letaknya di depan riwayat. Semua itu sekarang dikirim di depan pesan terbaru, sehingga tools, pesan system, dan riwayat lama tetap sama dari giliran ke giliran.
- **Daftar tool tidak berganti-ganti dalam satu chat.** Tool yang pernah ditawarkan tetap ditawarkan selama masih di bawah batas tier model, karena daftar tool ada di paling depan prompt.
- **Rincian isi prompt.** Setiap request ke model dicatat per bagian (tools, system, riwayat, catatan harness, pesan, kerja giliran) beserta berapa persen bagian depannya sama dengan request sebelumnya. Lihat di `/api/prompt-stats` (semua model) atau `/api/prompt-stats?session=<id>` (satu chat). Angka ini dihitung sendiri, jadi tetap ada walau provider tidak melaporkan token cache.
- **Key yang bermasalah istirahat 15 detik saja**, lalu dicoba lagi. Ini berlaku untuk rate limit, key ditolak, kuota habis, dan error berulang. `Retry-After` yang berjam-jam tidak lagi ditunggu. Atur lewat `ROUTER_KEY_COOLDOWN_S`.
- **"Model not found" dari satu key tidak lagi menggagalkan giliran.** Model itu diistirahatkan di key tersebut, lalu request pindah ke key lain. Dalam 30 hari terakhir, ada 12 giliran yang gagal karena ini.

## 2026-12-09: tombol klien di Menu cepat, dan OCR foto miring yang benar

- **Tombol khusus klien di Menu cepat.** Pilih foto rekening PLN (boleh beberapa), angkanya dibaca OCR lokal tanpa token, dicek dengan hitungan tagihannya sendiri, lalu masuk ke CSV di folder proyek klien. Angka yang tidak cocok ditahan, tagihan yang sudah ada tidak masuk dua kali, dan bisa juga diisi manual. Cara memasangnya: `menu.json` di folder proyek (lihat `web/README.md`).
- **OCR: angka di foto miring tidak lagi pindah baris.** Dulu stand akhir bisa terbaca di baris stand awal. Pada tiga foto rekening sungguhan, angka yang benar naik dari 25 menjadi 33 dari 33.
- **OCR lebih cepat dan tidak bikin laptop tersendat.** Halaman penuh sekitar 20% lebih cepat dengan teks yang sama. OCR di CPU Intel dan AMD kini memakai paling banyak dua pertiga thread, dan worker Rust berjalan dengan prioritas rendah.
- **Diperbaiki:** bagian atas panel Menu cepat tertutup bar atas di chat yang masih kosong.

## 2026-12-08: Tim agent dibaca seperti program, dan Grup AI

- **Tab Langkah di Tim agent (tampilan bawaan).** Alur ditulis dari atas ke bawah dengan nomor: MULAI, MINTA, AI, BERSAMAAN, JIKA, MAKA, KALAU TIDAK, ULANGI, SELESAI. Klik satu langkah untuk mengubahnya di tempat, tombol + di antara langkah untuk menyisipkan. Kanvas yang lama tetap ada di tab **Peta**; keduanya menampilkan alur yang sama.
- **Jumlah AI tinggal ditambah atau dikurangi** dengan tombol − dan + di langkahnya. Dua atau lebih bekerja bersamaan, masing-masing dengan tugas dan model sendiri.
- **Alur bisa bertanya dulu.** Tambah pertanyaan (teks, angka, atau pilihan) di MINTA. Jawabannya ikut ke semua langkah, dan bisa disisipkan di tugas AI sebagai `{{form.nama}}`. Empat templat sudah memakainya.
- **Hasil tampil di langkahnya** selama alur berjalan, dan hasil akhir di SELESAI.
- **Model Auto** kini bisa dipilih di setiap langkah AI, bukan hanya yang memakai harness penuh.
- **Baru: Grup AI.** Grup chat seperti WhatsApp yang anggotanya AI dengan kerjaan masing-masing. Admin membagi tugas, yang lain bekerja bersamaan, lalu admin merangkum. Ada tiga grup contoh untuk diubah, 15 kerjaan siap pakai, sebutan `@`, balas pesan, lampiran file, dan tombol Hentikan. Panduan: `docs/grup-ai.md`.
- **Diperbaiki:** langkah setelah JIKA kadang ikut menerima isi dari cabang yang tidak dijalankan.
- **Diperbaiki:** beberapa AI yang berakhir bersamaan hanya menampilkan jawaban yang paling akhir selesai. Sekarang semuanya tampil.
- **Diperbaiki:** ekspor JSON membuang ulangan (loop) alurnya.
- **Keamanan:** tanda "baru membaca konten luar" dulu habis setelah dua agent dalam satu alur. Sekarang dihitung per pesan pengguna, jadi perintah berisiko tetap menunggu izin sampai alurnya selesai.

## 2026-12-08: referensi diperiksa harness, cari dulu baru tulis, semua skill GitHub yang cocok dipakai

- **Referensi palsu ditahan.** Setiap referensi, DOI, sitasi, dan tautan di jawaban dicocokkan dengan sumber yang dibaca atau dengan indeks ilmiah (DOAJ, Crossref, arXiv, Open Library, OpenAlex). Yang salah dikembalikan ke model beserta data yang benar.
- **Dokumen juga.** Word, PowerPoint, dan file teks tidak dibuat selama ada referensi yang terbukti salah.
- **Cari dulu, baru tulis.** Makalah, skripsi, artikel, dan tugas "dengan referensi" selalu mulai dari pencarian karya ilmiah. Yang ditulis tanpa pencarian dikembalikan.
- **Isi tidak dangkal.** Sitasi harus cocok dengan daftar pustaka, pembahasan harus membandingkan sumber, dan artikel penelitian harus menunjukkan kebaruan terhadap penelitian terdahulu serta kontribusinya.
- **Jujur kalau tidak bisa dicek.** Indeks yang tidak menjawab tidak dianggap bukti salah. Di bawah jawaban muncul "Catatan referensi" berisi apa yang perlu dicek sendiri.
- **Tool baru:** `reference_search` (cari karya ilmiah, lengkap dengan format APA) dan `reference_check` (periksa daftar pustaka yang sudah ada). Panduan baru: `tulisan-ilmiah`.
- **Skill GitHub: dari 35 jadi 86 yang aktif**, dengan kata kunci bahasa Indonesia, dan bangun sendiri saat permintaan cocok. 30 sisanya sengaja tidak dipakai, dengan alasan tertulis. `python main.py skills audit` menunjukkan semuanya dan menyebut skill baru yang belum diputuskan.
- **Diperbaiki di jalur riset:** peringatan "Belum terverifikasi", kartu file, dan tanda jawaban terpotong dulu hilang. Sekarang ikut sampai ke pengguna.
- **Diperbaiki:** jawaban "sudah saya buat" setelah membuat Word, PowerPoint, atau Excel tidak lagi dianggap klaim kosong.

## 2026-12-08: game: kota acak dengan gedung, pintu, senjata baru, dan terjun tanpa senjata

- **Peta baru tiap pertandingan, jauh lebih banyak rumah.** Battle Royale sekitar 200 bangunan: rumah 1 sampai 3 lantai dan gedung 3 sampai 5 lantai. Tangganya bisa dinaiki sampai atas, dan atap gedung bisa dipijak. Jalannya menyambung antar-rumah.
- **Rumah lebih nyata.** Tembok, bata, papan, beton, genteng, lantai kayu, dan keramik bertekstur; jendela dengan daun dan tirai, AC, kanopi, lampu, karpet, sofa, kasur, rak.
- **Pintu seperti PUBG.** Terbuka saat didorong badan, menutup sendiri sekitar 3 detik kemudian, dan bisa didorong tutup. Pintu tertutup menahan peluru. Bot juga memakai pintu dan tangga.
- **Terjun dengan tangan kosong**, bot juga. Senjata dicari di dalam rumah. Barangnya sedikit, 1,5 sampai 2 per bangunan.
- **Senjata baru: SMG, revolver, DMR, dan tinju.** AMR di Battle Royale hanya ada di paket suplai, dan bot tidak pernah mendapatkannya.
- **Kabar tembakan jauh.** Tembakan dari 110 m atau lebih memunculkan panah, jarak, arah, dan senjatanya.
- **Bot menembak dari jauh** selama targetnya masih tergambar, sesuai jangkauan senjatanya.
- **Tetap ringan.** Laptop Intel, kualitas tinggi: Tarung Kill 1080p 172 fps dan 4K 110 fps, Battle Royale 1080p 194 fps dan 4K 124 fps. Peta Battle Royale dibangun dalam 0,6 detik, dan memori GPU tidak bertambah walau petanya berganti.
- **Bot tidak macet dan tidak terjepit.** Diperiksa di 7.200 pertandingan simulasi, masing-masing di peta acak: tidak ada bot yang macet atau tertahan di dalam benda.
- Tingkat bot pilihan pemain kini terbawa ke setiap peta baru.
- Versi game dan server harus sama: setelah memperbarui, jalankan ulang aplikasinya.

## 2026-12-08: game: suara tidak lagi hilang di tengah main

- **Penyebabnya:** tiap tembakan musuh meninggalkan rantai audio yang tidak pernah dilepas. Bebannya menumpuk selama baku tembak sampai suara putus-putus lalu hilang.
- **Sekarang ringan dan rata.** Tiap suara dibuat sekali saat halaman dibuka lalu tinggal diputar, dilepas begitu selesai, dan paling banyak 28 yang berbunyi bersamaan (yang jauh dan pelan mengalah). Enam tembakan musuh tiap 0,13 detik: dari sekitar 870 jadi 50 ms CPU per detik suara.
- **Suara menyambung sendiri** kalau browser menghentikannya. Di laptop dulu suara baru kembali di pertandingan berikutnya.
- Ledakan yang bertumpuk tidak lagi pecah.
- Tes baru: `addons/game/source/tests/audio_test.mjs`.

## 2026-12-07: game: senjata tidak lagi rusak saat gerakan digabung, recoil, dan room tanpa server

- **Laras selalu searah peluru.** Menembak sambil lari atau lompat dulu keluar dari pose lari, jadi senjatanya miring sekitar 40 derajat. Sekarang laras diangkat dulu (0,11 detik), baru menembak. Klik pendek saat lari tetap dihitung.
- **Menembak membuat lambat.** Lari berhenti selama menembak (AR: 6,4 jadi 3,1 m per detik) dan lanjut lagi sesudahnya. Bergerak dan melompat membuat tembakan menyebar.
- **Bidik dan isi ulang tidak bisa bersamaan**, juga saat lompat. Isi ulang menurunkan bidikan; kalau klik kanan masih ditahan, bidikan naik lagi setelah selesai.
- **Recoil terasa.** Rentetan 12 peluru AR mengangkat bidikan sekitar 6 derajat (dulu di bawah 1), polanya tetap supaya bisa dilawan dengan menarik mouse.
- **Room bisa dibuat walau server mabar belum jalan**, isinya kamu dan bot sesuai jumlah yang dipilih. Layarnya menjelaskan kenapa orang lain belum bisa masuk, dan menyambung sendiri begitu server hidup.
- Ikut dibereskan: senjata kosong mengisi sendiri setelah isi ulangnya terpotong, pejera tetap di tengah saat lompat sambil membidik, tidak menembak sambil melihat-lihat senjata, dan tidak lari sendiri setelah pindah jendela.
- **Supaya tidak muncul lagi:** semua keadaan senjata kini di satu modul (`gun.js`), dan dua tes menekan tombol secara acak lalu memeriksa aturannya di tiap langkah. Yang tanpa browser ikut `scripts/check_all.sh`.

## 2026-12-07: game Riso Range bisa mabar, map dan senjata baru

- **Mabar otomatis.** Dua orang yang membuka game dan memilih mode yang sama langsung bertemu sebagai musuh. Tiap orang menggantikan satu bot.
- **Room sendiri.** Menu ROOM: pilih mode dan jumlah pemain (2 sampai 16, atau 2 sampai 50 di Battle Royale), sisanya bot. Orang lain masuk dari daftar room. Di Battle Royale bisa saling lawan atau satu tim.
- **Link khusus game.** `python main.py tunnel --port 8095` membuka link yang isinya cuma game, tanpa chat dan data lain. Link tetap untuk HP tidak tertimpa: tiap port punya catatannya sendiri.
- **Map baru.** Pulau dengan rumput, jalan aspal, setapak, pantai, dan laut; pohon kelapa, cemara, dan pohon rindang; rumah dengan toren air, lampu, karpet, dan kaki dinding. Pohon dan batu tidak lagi tumbuh di jalan.
- **Senjata, tangan, dan karakter 3D baru**, dibuat dengan skill Forma, dengan animasi isi ulang, kokang, bidik, dan lari. Barang di tanah memakai model aslinya.
- **Sudut pandang lebih baik.** Lompat, kamera orang ketiga (V), dan HUD laptop yang tidak lagi menutupi senjata.
- **Lebih ringan di resolusi tinggi.** Laptop Intel, kualitas tinggi: 1440p dari 92 ke 122 fps, 4K dari 41 ke 101 fps (digambar di 1440p lalu dibesarkan). Di 720p dan 1080p sedikit lebih berat dari versi lama karena modelnya jauh lebih detail (1080p 156 fps, dulu 170).

## 2026-12-07: panggilan tool yang terpecah tidak lagi gagal berulang

- **"Unknown tool: unknown" berpuluh kali sudah beres.** Sebagian provider (kejadiannya di DeepSeek v4.1 flash) mengirim nama tool di satu potongan stream dan argumennya di potongan lain, kadang diawali `{}`. Dulu satu panggilan itu dibaca sebagai dua: tool tanpa argumen dan argumen tanpa tool. Sekarang keduanya disambung lagi, dengan atau tanpa streaming (`brain/model/connection/tool_calls.py`).
- **Panggilan tanpa nama tidak masuk riwayat.** Dulu model meniru riwayat yang rusak itu. Sekarang model diberi tahu apa yang kurang, dan setelah tiga kali diminta menjawab tanpa tool. Kalau tetap rusak, chat bilang terus terang dan menyarankan model lain.
- **Markup `<DSML ...>` yang rusak tidak lagi tampil sebagai jawaban.** Contoh markup di dalam blok kode tetap tampil.
- **Dua panggilan gagal yang bergantian kini dianggap macet** dan dihentikan. Menjalankan tes yang sama berulang di antara edit yang berhasil tetap boleh.

## 2026-12-06: fitur add-on lain juga dari chat

- **Wi-Fi rumah dari chat.** Empat tool baru di program Rust `wifid` (`wifid tool ...`): keadaan router dan perangkat yang online, riwayat pemakaian dan kejadian, pindai Wi-Fi tetangga, dan semua perubahan yang ada di halaman (blokir, buka blokir, ganti nama perangkat, nama dan password Wi-Fi, radio, channel, lebar kanal, daya, optimasi channel, restart router). Perubahan yang bisa memutus perangkat menunggu "ya" di pesanmu berikutnya, seperti trading. Password baru tidak pernah ditulis di pertanyaan. Komputer server ditolak langsung, tanpa bertanya dulu.
- **Render video Studio dari chat.** Tool `studio_render` mengekspor video kanvas (motion.json) ke MP4 di latar, melaporkan progres, membatalkan, dan membagikan MP4-nya di chat saat selesai. Render dari chat muncul juga di daftar render editor, dan render yang masih jalan tidak dimulai dua kali.
- **Urungkan perubahan AI dari chat.** Tool `ai_changes`, `ai_change_diff`, dan `ai_change_restore` membaca linimasa perubahan file di chat ini (yang sama dengan tab Perubahan AI di IDE), menunjukkan diff-nya, dan mengembalikan satu giliran atau satu file. Pengembalian tercatat sebagai giliran sendiri, jadi bisa dikembalikan lagi.
- **Kembalikan di tengah giliran tidak lagi menghilangkan perubahan.** Dulu, kalau "kembalikan" jalan saat AI sedang bekerja di chat yang sama, file yang sudah diubah AI di giliran itu dianggap edit tangan dan tidak bisa diurungkan lagi. Sekarang perubahan itu dicatat dulu sebagai giliran sendiri.
- **Kembalikan yang tidak bisa lengkap tidak mengubah apa pun.** Dulu file teks sudah ditimpa sebelum pengembalian ditolak karena ada file biner di giliran yang sama.
- **Riwayat palsu tidak bisa menulis ke luar folder chat.** Path di `turns.jsonl` yang keluar dari folder (`../`, path absolut, drive) kini diabaikan.
- `wifid` kini dibangun di folder sementara lewat `addons/native.py`, sama seperti add-on Rust lain, dan `scripts/check_all.sh` ikut memeriksanya (fmt, clippy, tes).

## 2026-12-06: trading dari chat, lewat program Rust

- **Akun trading bisa dipegang dari chat.** Dua belas tool baru dalam satu program Rust (`addons/trading/rust`): baca akun (snapshot), order buy/sell, close (satu tiket, sebagian, atau semua per simbol), ubah SL/TP, batalkan order tertunda, sambung dan putus koneksi, auto trade, simulasi dan forward test, lab model candle, otak neural, dan LLM analyst. Semuanya lewat API yang sama dengan panel, jadi aturan panel tetap berlaku. `trading_snapshot` versi Python dihapus.
- **Aksi ke akun menunggu ya.** Order, close, ubah SL/TP, batal order, mulai auto trade, mulai forward test, reset pengaman risiko, dan latih model dari nol: agent menunjukkan pratinjau (harga, rugi kalau SL kena), bertanya, lalu berhenti. Aksi itu jalan hanya kalau pesanmu berikutnya "ya". Model, halaman web, atau berita tidak bisa menyetujuinya. Putus koneksi, stop, dan status langsung jalan.
- **"Ya" dua kali berturut-turut kini terhitung.** Dulu pesan "ya" kedua yang sama persis dianggap ulangan dan diabaikan, jadi pertanyaan berikutnya tidak pernah bisa disetujui. Sekarang urutan pesan ikut dihitung.
- **Pasar tutup tidak lagi dikira simbol hilang.** Saat EA online tapi belum mengirim harga apa pun sejak server dijalankan ulang (akhir pekan), order dan pratinjau kini bilang pasar tutup dan cara memperbaikinya, bukan menyuruh menambah simbol ke SymbolsCsv.
- **Putus koneksi benar-benar putus.** Dulu tombol Putus langsung tersambung lagi ke EA MT4 pada bacaan berikutnya (panel membaca tiap beberapa detik), dan auto trade tetap jalan. Sekarang koneksi tetap putus sampai disambung lagi, dan auto trade serta forward test ikut berhenti. Posisi terbuka tetap di broker dengan SL dan TP-nya.

## 2026-12-06: kabar training ke Telegram, lab lebih jujur, data terakhir terlihat, halaman lebih ringan

- **Kabar training ke Telegram.** Trainer GPT mengirim pesan saat versi terbaiknya mulai mengalahkan model Rust (atau kalah lagi) di bar ujian yang sama, saat ujiannya membaik minimal 0,05 poin, saat berhenti (dengan alasannya dan versi terbaiknya), dan saat gagal. Kenaikan kecil tidak dikirim. `CANDLE_TELEGRAM=0` mematikannya.
- **Lab membedakan "terbaik di cek" dan "dipakai panel".** Kartu baru "Dipakai panel" menunjukkan model yang dipakai dan GPT vs Rust di ujian yang sama. Tombol ukuran menulis "unggul/kalah x vs Rust" kalau sudah diukur. Kartu utama kini berjudul "Versi terbaik (dipilih di cek)".
- **Peringatan ukuran model.** Kalau parameter lebih dari 100 per bar latihan (misalnya large: 12,4 juta untuk 50.581 bar), lab memperingatkan bahwa model sebesar itu mudah menghafal.
- **Data terakhir terlihat.** Label EA menulis "EA online · data s/d Jum 4 Des 23:55" saat tidak ada harga baru (pasar tutup), dan tooltip-nya menulis candle M5 terakhir. Grafik kosong menjelaskan sebabnya: EA online tapi belum mengirim harga sejak server dijalankan ulang, dan cara memperbaikinya.
- **Halaman lebih ringan saat dibuka lagi.** File statis tidak lagi diberi `no-store`. Browser menyimpannya dan cukup bertanya apakah berubah (jawaban 304), jadi halaman trading dan fontnya tidak diunduh penuh setiap kali. Halaman dan jawaban API tetap `no-store`, dan aturan cache milik rute sendiri tidak lagi ditimpa. Jawaban yang diteruskan ke port 80 tidak lagi membawa header `server` dan `date` ganda.
- **Pesan trading berbahasa Indonesia:** aturan order (stop loss, volume, take profit), pratinjau, posisi, bridge MT4, dan backend MT4.

## 2026-12-06: grafik akhir pekan bertahan setelah restart, training lab tidak ikut mati

- **Akhir pekan, setelah server trading di-restart, halaman trading kosong** ("Belum ada grafik") padahal EA online dan candle sudah kembali dari disk. Daftar simbol hanya dibangun dari harga live, dan EA tidak mengirim harga yang tidak berubah. Kini harga terakhir tiap simbol disimpan (paling sering tiap 30 detik, `data/ticks/last_ticks.json`) dan dikembalikan saat start, dengan waktu aslinya sehingga pasar tetap terbaca tutup. Harga pertama dari EA menggantikannya.
- **Training yang dimulai dari lab ikut berhenti setiap kali web di-restart** (termasuk karena update), karena berada di grup proses layanan systemd. Kini di Linux dengan systemd training jalan di scope sendiri (`systemd-run --user --scope`) dan bertahan; di sistem lain tetap seperti dulu.
- Pesan penolakan lapisan web (host, asal halaman, terlalu banyak permintaan, sesi penuh) kini berbahasa Indonesia dan menjelaskan apa yang harus dilakukan.

## 2026-12-06: latihan model candle yang lama tidak memenuhi disk

- **Dua log latihan dulu tumbuh tanpa batas.** `log.jsonl` per run bertambah sekitar 750 byte per epoch (GPT base sekitar 8 MB per hari kalau jalan terus), dan `candle_lm.log` sekitar 3 MB per hari. Kini `log.jsonl` di atas 3 MB ditipiskan: 1.500 epoch terakhir utuh, 750 epoch lama yang tersebar rata, epoch terbaik, dan rincian per candle hanya untuk 20 terbaik terakhir. `candle_lm.log` di atas 4 MB dipotong di tempat menjadi 1 MB terakhir. Grafik lab tetap berbentuk sama karena memang sudah ditipiskan ke sekitar 600 titik.
- Yang lain sudah terbatas dan tetap begitu: tiap run hanya menyimpan satu `best.pt` (ditulis atomik, paling sering tiap 2 menit, tanpa `last.pt`), dan RAM trainer stabil (GPT base sekitar 1,8 GB, tidak naik dari epoch ke epoch).

## 2026-12-06: panel memilih model candle dengan ujian di periode yang sama

- **Panel sempat memakai model Rust padahal GPT base lebih baik.** Skor ujian model Rust diukur saat ia dilatih (data sampai 20 Nov), sedangkan GPT diukur ulang tiap ada bar baru (data sampai 4 Des, periode yang lebih sulit). Dua angka dari periode berbeda dibandingkan langsung. Di periode yang sama, Rust 98,849%, GPT base 98,791%, GPT large 98,923%.
- Ujian GPT kini juga mengukur tebakan awalnya (model Rust) di jendela yang sama (`start_loss`). Panel membandingkan GPT dengan Rust lewat selisih itu, bukan lewat angka dari waktu yang berbeda. Checkpoint lama, run yang mulai dari tanpa otak, atau run yang mulai dari model Rust lain tetap memakai angka ujian biasa.
- Run yang dilanjutkan atau mendapat bar baru langsung menulis ujian terbarunya ke `best.pt`, tidak menunggu versi yang lebih baik.

## 2026-12-06: halaman trading dari HP tersambung ke EA, tombolnya meminta token

- **Dari HP (lewat tunnel), halaman trading dulu selalu "belum tersambung".** EA MT4 mengirim datanya ke server trading di port 80, sedangkan HP membuka web utama, proses lain yang tidak pernah menerima data EA. Kini selama server trading jalan, panggilan `/api/mt5/*` dan `/api/quant/*` dari web utama diteruskan ke sana (`addons/trading/web/proxy.py`). Pemeriksaan web utama (host, batas permintaan, PIN akses) tetap jalan lebih dulu, dan permintaan dari luar tetap dikenali sebagai dari luar.
- **Tombol dari luar komputer ini butuh token trading** (MT5_TRADE_TOKEN), termasuk tombol lab. Kolom Token ada di dialog Koneksi, yang dulu hanya muncul saat belum tersambung. Kini halaman memberi petunjuk saat token dibutuhkan, dan tombol yang ditolak karena token langsung membuka dialog Koneksi di atas halaman (lab juga) dengan kursor di kolom Token. Pesan penolakan dan "belum tersambung" kini berbahasa Indonesia.
- **Lab tidak lagi menampilkan error JavaScript** saat datanya belum termuat; tombolnya meminta menunggu sebentar.

## 2026-12-06: GPT candle tidak lagi menghafal (selisih latih dan ujian dijaga di bawah 0,010)

- **Selisih latih dan ujian di lab tadinya besar** (latih 98,3%, ujian 100,0%). Penyebabnya: GPT belajar di atas tebakan model Rust pada bar yang dulu dipakai melatih model Rust itu. Di bar itu tebakan Rust terlihat jauh lebih baik (96,6% dari tanpa otak) daripada di bar baru (98,7%), jadi koreksi yang dipelajari GPT tidak berlaku di bar baru.
- **Sekarang GPT belajar dari tebakan out-of-fold:** tiap bar latihan ditebak pohon Rust yang tidak pernah melihat bar itu (dibuat sekali per model Rust, sekitar 8 menit). Di bar latihan, tebakan itu 98,8% dari tanpa otak, setara dengan ujian.
- **Versi terbaik dipilih di bar cek**, potongan sebelum ujian, bukan di ujian. Dengan begitu skor ujian jujur dan adil dibandingkan dengan model Rust; tambahan syarat 0,2% untuk GPT dihapus. Versi yang error ceknya lebih dari 0,010 di atas error latihnya dianggap menghafal dan tidak disimpan.
- **Lab menampilkan garis Cek** dan selisih cek dikurangi latih per epoch, dengan batas 0,010.
- **Tabel epoch di lab:** kolom Cek−latih kini tepat setelah Epoch (terlihat di HP tanpa digeser). Kolom yang dulu bernama Selisih, kedekatan dibanding tanpa otak, kini bernama "vs tanpa otak" supaya tidak tertukar dengan selisih cek-latih.
- **GPT large kini 12,4 juta parameter** (dulu 4,9 juta): d_model 384, 7 lapis, 8 head, konteks 128 bar. Di laptop ini sekitar 43 detik per epoch dan 3 GB memori. Pilihan ukuran di panel menyebut jumlah parameternya.

## 2026-12-06: model candle Rust ukuran besar

- **Pilihan baru di panel Model candle: Rust besar** (kini bawaan). Pohonnya lebih dalam, membaca 47 ciri pasar (dulu 31): tiga bar terakhir, badan dan sumbu candle, volume dibanding biasanya pada jam itu, jarak ke high dan low hari ini, berapa banyak range harian sudah terpakai, waktu sejak sesi buka, dan volatilitas 5 hari. Empat model dirata-rata untuk tiap tebakan. Latihannya sekitar 12 menit dengan semua core pada prioritas terendah, memakai sekitar 210 MB memori.
- **Diukur di lima bulan yang sama:** error total rata-rata 98,71% dari tanpa otak (Rust cepat 98,78%), lebih baik di 4 dari 5 bulan, pita lebih akurat, dan tidak ada candle yang lebih buruk dari tanpa otak. Kenaikannya kecil: yang paling membatasi adalah jumlah data, bukan ukuran model. Rust cepat (sekitar satu menit) tetap ada.
- **Model lama hanya diganti kalau kalah.** Latihan baru diuji pada bar ujian yang sama dengan model yang sedang dipakai. Kalau tidak lebih baik, model lama tetap dipakai dan panel menulis hasil percobaannya.

## 2026-12-06: model candle cepat di Rust, pitanya teruji tiap bulan

- **Model candle baru, dilatih di Rust dalam 41 detik** (ukuran `cepat (Rust)` di panel Model candle, kini bawaan). Ia menebak 12 candle M5 berikutnya dengan pita 10-90%, sama seperti GPT, dan tidak pernah lebih buruk dari tebakan tanpa otak: bagian yang tidak terbukti di data tahanan memakai tebakan tanpa otak.
- **Diuji di lima bulan terpisah** (Juni sampai November 2026), tiap bulan dilatih hanya dari bar sebelumnya. Pitanya lebih akurat dari tanpa otak di 5 dari 5 bulan (95,7% sampai 97,7% dari error tanpa otak), dan tidak ada candle yang lebih buruk. Arahnya tetap tidak lebih baik dari menebak sisi mayoritas, dan panel mengatakannya: "Pita teruji, arah belum".
- **Skenario mengikuti ujiannya:** level beli dan jual di tepi pita bertanda teruji bila pitanya lulus; entry tren hanya bila arahnya lulus. Analis LLM membaca hasil ujian pita dan walk-forward yang sama.
- **GPT kini mulai dari model Rust** dan hanya belajar koreksinya, jadi sejak epoch pertama nilainya sudah setara model Rust dan hanya diganti bila lebih baik. Checkpoint GPT lama perlu **Mulai dari nol**.
- **Lebih cepat:** forecast di panel 17,7 ms lalu 0,5 ms (GPT `base` dulu 166 ms).
- Perbaikan: ujian GPT kini ikut menilai bar M5 paling baru; sebelumnya sampai setengah jendela terakhir terlewat.
- **Latihan GPT tidak berhenti lagi saat pasar tutup.** Dulu, setelah mentok, ia menunggu satu hari bar baru. Sekarang ia mulai lagi dari versi terbaiknya dengan LR penuh dan terus belajar pada bar sampai data terakhir. Versi terbaik tetap hanya diganti bila ujiannya lebih baik, dan bar baru ikut masuk tiap 15 menit. Panel dan lab menunjukkan sudah berapa kali ia mulai lagi.

## 2026-12-06: model 3D dalam satu panggilan, dan kit game 3D

- **Tool baru `model_3d`** (grup toolbox `model3d`): model murah cukup mengirim satu skrip Forma. Tool-nya menyimpan skrip, menjalankan Forma dengan `--strict`, lalu menjawab dengan angka: rapat atau tidak, ukuran dan volume per part, part yang menembus, melayang, atau terpisah. Pratinjau empat sisi dan file `.glb`, `.stl`, atau `.3mf` langsung tampil di chat. Format lain: `.obj`, `.step`, gambar teknik `.svg`. Pelat dengan dua lubang dan kenop selesai dalam 34 ms. Error skrip kembali dengan nomor barisnya, dan `load()` hanya boleh membaca file di folder chat. `model_3d_spec` memberi bahasanya sekali (sekitar 500 token).
- **Kit `game-3d`:** game three.js kecil yang sudah lengkap dan bisa langsung dimainkan: keyboard (panah, WASD) dan stik sentuh di HP, kamera yang mengikuti pemain, kristal untuk dikumpulkan, batu yang menggelinding, nyawa, waktu, layar mulai, jeda, menang, kalah, dan main lagi. Asetnya (pemain, kristal, batu) dibuat dari `assets.forma` dengan `model_3d`, 14 KB. Agent tinggal mengubah `CONFIG` dan tiga fungsi aturan. Tanpa Forma, game tetap jalan dengan bentuk sederhana. Diuji di Chrome pada 360 px dan 1280 px: kristal terambil, stik sentuh menggerakkan pemain, jeda, waktu habis, dan main lagi berjalan tanpa error di console.
- **Video 3D** kini lewat template three.js `motlab` yang sudah teruji: `.glb` dari `model_3d` dimuat di `template-three.html`.
- Permintaan seperti "bikin game 3d kumpulkan koin" membangunkan `game-3d` dan `forma` bersama; game tebak angka di terminal tidak.

## 2026-12-05: Forma untuk model 3D, aset game, dan video 3D

- **Skill baru dari GitHub: [wrong-nebula/forma](https://github.com/wrong-nebula/forma).** Agent bisa membuat model 3D dari skrip pendek: objek, part mesin, roda gigi, aset game low poly, file untuk dicetak (`.stl`, `.3mf`), `.glb` untuk game three.js atau video animasi 3D, pratinjau PNG empat sisi, dan gambar teknik SVG. Model robot empat part di uji coba selesai dalam 0,27 detik di laptop ini, termasuk di dalam sandbox.
- **Disesuaikan untuk model murah** (`skills/adapters/forma.md`): langkah tetap (pasang, baca `forma spec` sekitar 500 token, satu skrip, `--strict`, cek ukuran dan `forma lint`), jalur per kebutuhan (cetak 3D, aset game, game browser, video), dan batas tiga percobaan sebelum melapor. Panduan lengkap upstream tetap sekali `load_skill(name="forma", file="SKILL.md")`. Skill ini tidur sampai permintaannya soal 3D; "jus blender", STL di C++, atau game tebak angka tidak membangunkannya.
- **Ikut terbaru dengan sendirinya:** skill-nya mengikuti upstream harian seperti sumber skill lain (dipin, tercatat di `skills history`), dan mesin `forma` (npm `forma-3d`) ikut dicek pembaruannya oleh pemeriksa tool harian. `program_install("forma")` memasangnya tanpa sudo.
- Perbaikan: skill aktif yang `SKILL.md`-nya ada di root repo kini terbaca walau clone-nya sparse pada folder lain. Sebelumnya skill seperti itu diam-diam hanya berjalan dengan adapternya.

## 2026-12-05: halaman topik di situs, untuk pencarian umum

- **Lima topik, masing-masing dalam bahasa Indonesia dan Inggris:** [agent AI](https://squidwings.pages.dev/agent-ai/), [harness AI](https://squidwings.pages.dev/harness-ai/), [AI murah](https://squidwings.pages.dev/ai-murah/), [alternatif Claude Code](https://squidwings.pages.dev/alternatif-claude-code/), dan [AI lokal](https://squidwings.pages.dev/ai-lokal/). Tiap halaman menjawab apa yang dicari orang dengan angka dari kode (610 kasus pemulihan, lebih dari 140 tool toolbox, anggaran 3 juta token per giliran), menyebut batasnya terus terang, dan membawa pertanyaan umum yang juga ditandai sebagai data `FAQPage`.
- Beranda dan footer setiap halaman menaut ke kelima topik. Judul dan deskripsi beranda kini menyebut harness dan model murah. Sitemap, pemantau uptime, dan tes situs ikut diperbarui; Lighthouse 100 di keempat kategori.
- Repo GitHub mendapat deskripsi dan topik baru (`agent-harness`, `claude-code-alternative`, `local-ai`, `llm-agent`, `rust`).
- Situs bisa diverifikasi di Google Search Console (properti Awalan URL) lewat file bukti `google883e5530b2a11ed9.html`. `_redirects` menyajikannya di alamat persisnya, karena Pages biasanya mengalihkan alamat `.html` dan Google tidak menerima pengalihan itu.

## 2026-12-05: situs pindah ke Cloudflare Pages (squidwings.pages.dev)

- **Situsnya kini di https://squidwings.pages.dev.** Cloudflare Pages tidak membatasi bandwidth dan jumlah request untuk file statis, jadi situs tidak bisa dihentikan karena kuota seperti di paket Hobby Vercel, dan banjir bot ditahan perlindungan DDoS Cloudflare. Header keamanan dan cache pindah dari `vercel.json` ke `site/public/_headers`; alamat preview per-deploy (`<hash>.squidwings.pages.dev`) diberi `noindex` supaya tidak terindeks ganda.
- **Alamat lama tetap jalan:** `squidwings.vercel.app` kini hanya mengalihkan (308) setiap halaman ke halaman yang sama di alamat baru, jadi link yang sudah tersebar tidak putus. Canonical, hreflang, sitemap, `security.txt`, pemantau uptime, README, dan homepage repo memakai alamat baru, dan IndexNow sudah diberi tahu.
- `site/README.md` menjelaskan deploy dengan `wrangler pages deploy`, cara memulihkan versi lama, dan cara memasang domain sendiri nanti.

## 2026-12-05: situs publik squidwings.vercel.app

- **SquidWings punya situs sendiri** di folder `site/`, dalam bahasa Indonesia (`/`) dan Inggris (`/en/`). Isinya diambil dari README: apa itu SquidWings, lapisan Go, Python, dan Rust, spesifikasi, cara kerja harness, provider, cara memasang, add-on, dan FAQ. Situsnya statis tanpa build, jadi gampang dipindah ke hosting sendiri. Domainnya cukup diganti dengan satu perintah (lihat `site/README.md`).
- **SEO lengkap untuk semua mesin pencari:** judul dan deskripsi per bahasa, canonical, hreflang, Open Graph dan kartu X dengan gambar preview per bahasa, data terstruktur (WebSite, SoftwareApplication, SoftwareSourceCode), `sitemap.xml` dengan pasangan bahasa, `robots.txt` yang mengizinkan semua crawler, favicon, dan kunci IndexNow untuk Bing dan Yandex. Bing juga memasok DuckDuckGo, Yahoo, dan Ecosia.
- Diukur dengan Lighthouse mobile: halaman Indonesia 100 di performa, aksesibilitas, best practices, dan SEO; halaman Inggris 99 di performa dan 100 di sisanya. LCP 1,7 detik, CLS 0. Font disajikan sendiri (48 KB, tanpa Google Fonts). Tidak ada yang melebar di layar 360 px.
- README menautkan situsnya dan kini menyebut `tools install all` untuk semua program pendukung.
- **Panduan memasang dan memakai** (`/cara-pasang/`, `/cara-pakai/`, dan versi Inggris `/en/install/`, `/en/usage/`): perintah per sistem (Ubuntu, Fedora, Arch, macOS, Windows) yang sama dengan saran `scripts/toolchain.py`, setup, menyambungkan model, akses dari HP, pembaruan, solusi masalah, contoh permintaan, unggah dokumen, Terminal, Telegram, dan tips. Setiap halaman punya judul, deskripsi, hreflang, breadcrumb, dan data terstruktur TechArticle sendiri.
- **Pratinjau hasil asli di beranda:** tangkapan layar Web UI di desktop dan HP dari satu pertanyaan riset sungguhan (daftar chat disembunyikan, jawaban tidak diubah), plus output asli `./linux.sh check`. HP hanya mengunduh gambar versi HP; gambar desktop punya versi 640 px untuk layar sempit.
- **Supaya situs tidak tiba-tiba mati:** workflow `.github/workflows/site-uptime.yml` mengecek keenam halaman, header keamanan, dan sitemap setiap jam dari server GitHub; run yang gagal dikirim GitHub ke email pemilik. Halaman dijaga ringan (tes gagal kalau satu halaman beserta gambarnya melewati 400 KB), karena paket Hobby Vercel menghentikan situs yang menghabiskan kuota transfer bulanannya. `site/README.md` menjelaskan langkahnya kalau itu terjadi.
- **Keamanan situs:** `/.well-known/security.txt` menunjuk ke laporan celah privat di GitHub, header `X-Permitted-Cross-Domain-Policies` ditambahkan, dan tes memastikan CSP tidak pernah memakai `'unsafe-inline'`.
- **Kartu "file diubah AI" tidak lagi memuat skill.** Skill yang disalin harness ke `.skills/<sesi>/` di folder chat dulu tercatat sebagai 19 file buatan AI di bawah jawaban riset biasa. Folder itu kini dilewati riwayat perubahan file.
- **Skill redhat tidak lagi melaporkan celah palsu di situs statis.** Rate limit dan user enumeration hanya diuji di endpoint yang benar-benar ada: jawaban 404, 405, 410, atau 501 berarti tidak ada login, dan 403 bertanda firewall (Vercel, Cloudflare, AWS WAF, Sucuri) atau 429 berarti serangannya sudah ditahan.

## 2026-12-05: program dipasang tanpa sudo, Terminal dari Telegram, halaman web di dalam Telegram

- **AI tidak lagi macet di `sudo apt install`.** Penyebabnya: giliran dari Telegram menjalankan `sudo apt-get install tesseract`, password diminta di panel Terminal web, dan panel itu tidak terlihat dari Telegram. Sekarang `sudo apt install` (juga apt-get, dnf, pacman, snap) untuk program yang dikenal aplikasi dipasang tanpa sudo: lewat Homebrew, winget untuk akun ini, pip, npm, atau unduhan resmi GitHub. `sudo cloudflared` dijawab dengan jalan yang benar (`preview_url`, layanan `squidwings-tunnel`), karena cloudflared memang tidak butuh sudo.
- **Program pendukung lebih banyak.** Selain ffmpeg, yt-dlp, whisper, Node, Deno, HyperFrames, dan Remotion, kini juga cloudflared, Tesseract, Pandoc, ImageMagick, ExifTool, jq, SQLite, GitHub CLI, uipro (skill ui-ux-pro-max), aislop, dan graphify. `main.py tools` menampilkan semuanya. `tools install all` memasang yang belum ada, `./linux.sh setup --programs` melakukannya saat setup. AI punya tool `programs_status` dan `program_install`.
- **cloudflared diunduh dari rilis GitHub resmi dan hanya dipakai kalau SHA-256-nya sama** dengan yang dicantumkan GitHub. Sebelumnya file diunduh tanpa dicek. Salinan di `~/.local/bin` ikut diperbarui oleh pemeriksa harian bersama graphify dan yt-dlp. File diganti sekaligus, jadi tunnel yang sedang jalan memakai file lama sampai di-restart.
- **Panel Terminal kini berjalan di inti Rust** (portable-pty: openpty di Linux dan macOS, ConPTY di Windows). `pywinpty` tidak dibutuhkan lagi. Pembersih teks, penanda selesai, dan pengenal prompt password memberi jawaban yang sama persis dengan versi Python (dicek dengan 7.178 contoh). Menutup Terminal kini selesai seketika, walaupun ada proses latar yang masih memegang terminalnya.
- **Password sudo yang disimpan hanya diketik ke sudo yang asli.** Rust memeriksa bahwa yang meminta memang proses `sudo` milik root di terminal itu. Skrip yang mencetak "[sudo] password for" tidak mendapat apa-apa. Di luar Linux, cara lama tetap dipakai.
- **Password bisa diketik dari Telegram.** Kalau sudo tetap butuh password dan giliran itu datang dari Telegram pemilik, bot mengirim tombol "Ketik password". Tombol itu membuka Terminal chat tersebut di dalam Telegram, dan AI menunggu sampai 4 menit.
- **Halaman web di dalam Telegram (Mini App).** Link publik baru dikirim dengan tombol "Buka di Telegram" dan "Buka di browser". Tombol menu bot di chat pemilik membuka aplikasi langsung. Link ke aplikasi ini atau ke `*.trycloudflare.com` di jawaban AI jadi tombol yang terbuka di Telegram (paling banyak 3). Semua tombol ini hanya untuk chat pemilik. Pelanggan bot publik tidak pernah mendapatkannya.
- **Terminal lewat tunnel hanya untuk Telegram pemilik.** Server memeriksa tanda tangan data Telegram dengan token bot (di Rust): umurnya paling lama 24 jam dan ID-nya harus ID pemilik. Setelah itu terbit cookie 12 jam (HttpOnly, Secure, SameSite=Strict). Tanpa itu, Terminal tetap hanya terbuka di komputer ini.
- Batasan: ConPTY Windows dan tampilan di aplikasi Telegram belum dicoba langsung. Telegram Web di browser tidak bisa memuat halaman ini karena aplikasi menolak dibuka di dalam frame.

## 2026-12-05: setup dan launcher disesuaikan dengan migrasi ke Rust

- **Setup kini menyiapkan semuanya sekaligus.** `./linux.sh setup` (Windows: `windows.bat setup`) memeriksa alat, membuat `.venv`, memasang paket, lalu langsung membangun inti Rust, worker Rust, dan gateway Go dengan semua core CPU. Dengan begitu start pertama tidak menunggu tiga menit tanpa kabar. Diukur di laptop ini: inti 51 detik dan worker 117 detik (sebelumnya 146 detik dengan setengah core). Di akhir ada ringkasan yang menyebut apa yang belum beres, atau cara mulai kalau semuanya siap.
- **Perintah baru `check`** (`./linux.sh check`, `windows.bat check`). Perintah ini memeriksa Python, git, Rust (minimal 1.92, dibaca dari `rust-version` di `rust/Cargo.toml`), linker C atau Visual C++ Build Tools di Windows, Go (versi dari `go/go.mod`), dan ruang di folder sementara untuk build. Bagian yang sudah dibangun juga ditampilkan. Kalau ada yang kurang, perintah pemasangannya disebut sesuai sistem: apt, dnf, pacman, zypper, apk, Homebrew, atau winget. Perintah ini tetap jalan walau `.venv` belum ada.
- **Tanpa Rust, launcher berhenti dengan petunjuk.** Sejak migrasi, inti harness ditulis dalam Rust. Dulu launcher tetap menyalakan aplikasi yang kemudian error di pemanggilan pertama. Sekarang ia berhenti dan menyebut yang perlu dipasang. Kalau build gagal, pesan dari cargo ditampilkan, bukan "lihat pesan di atas" tanpa pesan apa pun.
- **Build yang lama tidak lagi diam.** Inti Rust dibangun paling dulu, dan selama build berjalan muncul keterangan setiap 20 detik beserta lama totalnya.
- **Windows mencari Python 3.14, 3.13, atau 3.12 lewat `py`.** Sebelumnya `py -3` bisa memilih Python yang terlalu lama. `.venv` yang gagal dibuat di tengah jalan dihapus, supaya start berikutnya tidak mengira setup sudah selesai. Di Debian dan Ubuntu, pesannya menyebut paket `python3.X-venv`.

## 2026-12-05: tabel di dalam PDF bisa disaring dan direkap

- **`doc_table` kini membaca tabel di dalam PDF, Word, PowerPoint, dan Markdown**, tidak lagi hanya CSV dan Excel. Sebelumnya, tabel dari PDF yang diunggah ditolak dengan pesan "bukan tabel", lalu `table_inspect` gagal dengan error pandas, sehingga datanya tidak bisa direkap (misalnya murid per pembimbing). Tabel yang terpotong per halaman dibaca sebagai satu tabel (214 baris dari 8 halaman), baris judul di atas header dikenali sebagai judul, dan tabel lain di dokumen yang sama dipilih dengan `table=2`. `doc_outline` mendaftar semua tabelnya.
- **Sel gabungan bisa diisi ke bawah** dengan `fill_down`. Di PDF dan Excel, nama pembimbing yang mencakup beberapa murid hanya tertulis di baris pertamanya. Kalau kolom seperti itu ditemukan, jawabannya menyarankan `fill_down`, jadi rekap per pembimbing menghitung semua muridnya, tidak cuma baris pertama.
- Baris tanda tangan atau catatan yang melintang di dalam tabel tidak ikut dihitung sebagai data. Baris itu ditampilkan terpisah beserta nomor barisnya.
- Pesan error lebih jujur. Kalau mesin dokumen sudah menjawab bahwa file itu tidak berisi tabel, model tidak lagi disuruh menjalankan `./linux.sh`. `table_inspect` pada PDF atau Markdown mengarahkan ke `doc_table`.
- Tabel pertama dibaca sekitar 57 ms, pertanyaan berikutnya sekitar 3 ms.

## 2026-12-05: model murah lebih jarang gagal memanggil tool, skill baru untuk Rust

- **Tool call yang ditulis model sebagai teks kini terbaca dari 15 format** (sebelumnya 3). Yang baru: Qwen dan Hermes (`<tool_call>`), Qwen3-Coder, GLM, Mistral dan Devstral (`[TOOL_CALLS]`), Llama 3 dan 4, Kimi K2, DeepSeek V3, R1 dan V3.1 (token aslinya), Gemma (`tool_code`), format yang meniru Claude, serta objek JSON atau panggilan gaya Python yang menyebut nama tool. Sebelumnya model seperti ini menulis "saya cari dulu" beserta panggilannya, lalu berhenti, karena panggilan itu dianggap teks biasa. Contoh format di dalam blok kode tidak ikut dijalankan, dan objek JSON hanya dihitung kalau namanya tool yang memang ditawarkan. Diuji pada 3.842 jawaban biasa: tidak ada satu pun yang salah dibaca sebagai panggilan.
- **Lebih banyak argumen tool yang rusak bisa dibaca.** Yang baru tertangani: baris baru yang diketik langsung di dalam string (sering terjadi saat menulis file), path Windows `C:\Users\...`, tanda kutip HTML yang lupa di-escape (`class="x"`), key tanpa kutip, komentar, koma yang hilang di antara field, dan kurung kurawal yang lupa ditulis. Semua yang dulu terbaca tetap terbaca dengan hasil yang sama: dari 4.874 contoh, 3.694 sudah terbaca oleh kode lama, dan 246 lagi sekarang ikut terbaca.
- **Argumen yang terpotong tidak pernah ditebak.** Kalau balasan model terputus karena batas output (misalnya saat menulis file panjang), argumennya ditolak dengan pesan yang menjelaskan itu dan menyarankan menulis per bagian, jadi file setengah jadi tidak tertulis seolah-olah lengkap. Pesan error lainnya kini menyebut baris dan kolom.
- Tool baru `json_repair`: memperbaiki JSON rusak dan menyebut apa saja yang diperbaiki. `json_tool` menyarankannya kalau JSON yang dicek masih bisa diperbaiki.
- Skill baru `build-rust`: alur kerja proyek Rust (`cargo check`, clippy, tes), arti error borrow checker yang paling sering muncul beserta perbaikannya, cara menangani error, crate yang ramping, mengukur kecepatan di mode release, dan PyO3.
- Semuanya berjalan di inti Rust (`rust/core/src/repair.rs`, `toolcall.rs`). Membaca 4.874 teks argumen turun dari 84 ms jadi 17 ms. Argumen `file_write` sebesar 420 ribu karakter yang berisi baris baru dan kutip HTML, yang dulu gagal dibaca, kini terbaca dalam 2,5 ms.
- Perbaikan: argumen berisi angka lebih dari 4.300 digit dulu menghentikan giliran agent dengan error yang tidak tertangkap. Sekarang model mendapat pesan biasa.

## 2026-12-05: satu batas ukuran file (100 MB), pesan Telegram disusun Rust

- **Batas unggah bawaan naik dari 20 MB jadi 100 MB** (`MAX_UPLOAD_MB`), dan semua alat yang membaca file sesudahnya ikut batas yang sama: `read_file`, `extract_files`, alat Office dan sheet, serta hash `file_stat` (dulu 5 MB). Sebelumnya, kalau `MAX_UPLOAD_MB` dinaikkan di atas 50, file seperti itu bisa diunggah tapi ditolak alat pembacanya ("larger than 50 MB").
- `file_search` tetap melewati file di atas 2 MB, tapi sekarang memberi tahu AI untuk mencari di dalam file besar dengan `doc_search`.
- Unggahan yang ditolak link tunnel (Cloudflare menerima paling besar 100 MB per permintaan) kini dijelaskan di halaman chat, bukan pesan error yang membingungkan. Pesan batas dari server juga berbahasa Indonesia dan menyebut cara menaikkannya.
- Tabel batas ukuran lengkap ada di `docs/cara-kerja-agent.md`.
- Pesan Telegram dari tim agent (Markdown ke HTML Telegram, tabel dan JSON yang enak dibaca di HP, halaman "Buka lengkap") kini disusun inti Rust. Hasilnya sama huruf demi huruf dengan versi Python, dan satu jawaban biasa selesai dalam 0,13 ms (sebelumnya 1,1 ms).

## 2026-12-05: ekspor video Studio, termasuk 3D, hampir dua kali lebih cepat

- **Video Studio 30 detik 1080p dengan lapisan 3D kini selesai dalam 4,2 detik** (sebelumnya 8,2 detik). Diukur di laptop ini dengan 6 kartu yang berputar dalam 3D dan judul yang miring: video 5 detik 1,2 detik (sebelumnya 1,65), 15 detik 2,5 detik (sebelumnya 4,2), gambar diam 1080p 0,04 detik.
- Penyebabnya bukan menggambar 3D-nya (900 frame cuma 0,9 detik), tapi ffmpeg yang mengubah warna RGBA ke YUV di satu inti CPU, 7 ms per frame, ditambah pipa antar-program yang kecil. Sekarang mesin Rust membuat YUV sendiri di semua inti sambil frame berikutnya digambar, data per frame turun dari 8,3 MB jadi 3,1 MB, dan pipanya diperbesar jadi 1 MB.
- Warnanya tetap: rumusnya sama dengan bawaan ffmpeg (BT.601), dan perbedaan frame video terhadap gambar aslinya sama dengan jalur lama (median 2 dari 255).

## 2026-12-05: asisten dokumen besar, data yang diambil sesuai yang diminta

- **Perbaikan: file besar yang diunggah tidak lagi dipotong.** Sebelumnya teks unggahan hanya disimpan 120.000 karakter pertama, jadi dari file teks 70 MB AI cuma melihat 0,16% awalnya dan menjawab dari bagian yang salah. Sekarang seluruh file disimpan apa adanya, dan pesan ke AI berisi kerangka dokumen (judul BAB, Pasal, dan bagian beserta nomor barisnya) dengan petunjuk mengambil bagian yang diminta.
- **Lima tool baru untuk dokumen besar** (sampai 512 MB; teks, CSV, log, Markdown, PDF, Word, PowerPoint, Excel), langsung aktif setelah file besar diunggah:
  - `doc_search`: cari jawaban di seluruh file dengan kata-kata pertanyaan (diurutkan dari yang paling cocok), frasa persis, atau pola;
  - `doc_read`: baca rentang baris atau satu bagian utuh ("Pasal 9", "BAB III");
  - `doc_extract`: ambil semua email, nomor HP, tanggal, nominal Rp, NIK, NPWP, persen, URL, atau pola sendiri, sekali per nilai dengan jumlah dan barisnya, dan bisa disimpan ke CSV;
  - `doc_table`: saring, kelompokkan, jumlahkan, rata-ratakan, dan urutkan tabel CSV atau sheet Excel ("total per cabang bulan Desember"), angka "Rp 1.250.000" dan tanggal 14/03/2026 dibaca sebagai nilai, hasil bisa disimpan ke CSV;
  - `doc_outline`: peta dokumen.
- Mesinnya ditulis dalam Rust (`rust/src/doc.rs`) dan menyimpan dokumen di memori worker. Diukur pada file teks 70 MB (351 ribu baris) dan CSV 70 MB (1,15 juta baris) di laptop ini: unggah 1,1 detik, cari 0,03 detik (jawaban di baris 200.685 jadi urutan pertama), baca bagian 0,004 detik, ambil 4 jenis data 0,14 detik, rekap per cabang 0,47 detik pada panggilan pertama dan 0,13 detik setelahnya.
- `read_file` kini bisa membaca rentang baris mana pun dari file teks di atas 512 KB; sebelumnya selalu menjawab "file terlalu besar", walaupun diminta rentangnya.
- Unggahan kedua dengan nama yang sama tidak lagi menimpa teks unggahan pertama, dan file Markdown yang diunggah tidak lagi ditimpa versi yang dipadatkan.

## 2026-12-05: OSINT menjawab dalam 2 detik, tanpa Python

- **`username_search` dan `darkweb_search` sekarang menjawab paling lama 2 detik.** Sebelumnya 500 situs makan 10 sampai 30 detik. Diukur di laptop ini (username `torvalds`, 500 situs): panggilan pertama 1,9 detik dengan 87 akun ditemukan; situs yang belum selesai diteruskan di latar, dan panggilan berikutnya untuk username yang sama keluar dalam 0,1 detik dengan hasil lengkap (102 akun). Situs yang belum selesai disebut "belum selesai", tidak pernah dianggap tidak ada.
- Penyebab lambatnya ternyata DNS: router rumah butuh rata-rata 5 detik kalau ditanya ratusan nama sekaligus. Program sekarang bertanya langsung ke resolver publik (1.1.1.1, 8.8.8.8, 9.9.9.9) dan tiap situs jalan begitu namanya terjawab. Halaman profil juga hanya dibaca sampai jawabannya pasti, dan paling banyak 500 situs jalan sekaligus.
- Ahmia: token formnya disimpan, hasil kata kunci yang sama disimpan 6 jam, dan kata kunci yang lambat di Ahmia diteruskan di latar. Kalau Ahmia menahan kata kunci (halaman "Help Us to Help You"), tool menjelaskannya, bukan diam-diam bilang 0 hasil.
- **Add-on OSINT tidak punya Python lagi.** Seluruhnya program Rust `osint`; `addon.json` memberi tahu harness tool, perintah, dan tugas latarnya (`addons/native.py`). Add-on lain bisa memakai cara yang sama (lihat `addons/README.md`).

## 2026-12-05: add-on OSINT, skill ExifTool, dan worker Rust yang tidak lagi mati 10 menit

- **Add-on baru `osint`** (mati bawaan; `python main.py addon install osint`). Tool `username_search` mengecek satu username di sampai 3000 situs populer dengan cara Maigret, dan memisahkan akun yang ditemukan, yang tidak ada, dan situs yang tidak bisa dicek (diblokir, captcha, timeout). Tool `darkweb_search` mencari situs .onion lewat indeks Ahmia tanpa Tor. Mesinnya ditulis dalam Rust: 500 situs selesai sekitar 10 sampai 30 detik.
- **Database situs Maigret ikut upstream seperti skill dari GitHub**, dengan pengaturan yang sama (`SKILL_SOURCES_UPDATE_HOURS`, `SKILL_SOURCES_AUTO_APPROVE`). Database baru diperiksa dulu (JSON sah, minimal 1000 situs, tidak menyusut lebih dari separuh) sebelum dipakai, dan setiap perpindahan dicatat: `python main.py addon history osint`, `addon update osint`, `addon approve osint`.
- Hasil `darkweb_search` ditandai sebagai teks dari luar, jadi perintah berisiko setelahnya menunggu persetujuan seperti hasil `web_read`.
- **Skill bawaan `exiftool`**: baca lokasi GPS, kamera, dan tanggal dari foto; hapus metadata sebelum dibagikan; geser tanggal yang salah; ganti nama dan susun file per tanggal; metadata PDF dan dokumen Office. ExifTool perlu dipasang sekali (`sudo apt install libimage-exiftool-perl`).
- **Perbaikan: worker Rust tidak lagi mati 10 menit setelah build ulang.** Permintaan yang datang tepat saat build selesai dulu memulai worker baru yang langsung dihentikan oleh akhir build, lalu dikira versi binary tidak cocok. Sekarang akhir build hanya menghentikan worker dari binary lama, dan worker yang berhenti sebelum menjawab dicoba lagi pada permintaan berikutnya.

## 2026-12-04: pemadat Markdown pindah ke inti Rust

- **Pemadat Markdown (dipakai setiap upload, baca file, dan halaman web) kini dihitung inti Rust**, di atas port parser markdown-it-py yang sama persis token demi token. Teks pendek, yang paling sering, sekitar 7 kali lebih cepat dari sebelumnya; dokumen besar 1,1 sampai 1,7 kali lebih cepat dari jalur worker Rust lama, dan 5 sampai 18 kali lebih cepat dari Python. Hasilnya sama persis dengan versi Python pada 1.609 dokumen uji, ditambah 239.146 dokumen acak.
- Jalur lama lewat worker (pulldown-cmark) dihapus, jadi semua ukuran dokumen memakai satu jalur.

## 2026-12-04: tier model, pemeriksa arah desain, dan blok "think wider" pindah ke Rust

- **Penentu tier model (lite, standard, frontier) dan batas tiap tier kini dihitung inti Rust**, 1,6 sampai 1,8 kali lebih cepat, dengan hasil sama persis pada 20.029 nama model dan 3.048 nilai pengaturan `AGENT_MAX_ROUNDS` dan `AGENT_TURN_TOKEN_BUDGET`.
- **Pemeriksa arah desain (apakah halaman memakai font dan warna dari `style_pick`, dan apakah masih memakai tampilan template bawaan) kini dihitung inti Rust**, 1,4 kali lebih cepat, dengan temuan yang sama persis pada 3.000 proyek uji.
- **Blok "think wider" (jalan pintas yang harus dikalahkan, sumbu, dan lensa yang belum dipakai belakangan) dan riwayat gaya lintas chat kini dihitung inti Rust**, 9 kali lebih cepat, dengan blok dan isi file riwayat yang sama persis pada 16.540 permintaan uji.

## 2026-12-04: Chrome asisten tidak lagi macet saat dibuka, argumen tool yang salah bentuk diperbaiki

- **`browser_open` tidak lagi gagal dengan "Chrome tidak menyala dalam 20 detik".** Chrome asisten yang tertinggal dari sesi lama dan tidak menjawab kini dihentikan sendiri (hanya Chrome dengan folder profil asisten, Chrome pribadimu tidak disentuh). Chrome yang baru dibuka ditunggu sampai benar-benar siap, sampai 45 detik di laptop yang sibuk. Kalau Chrome langsung tertutup, alasannya muncul seketika.
- **Model yang mengirim argumen tool dalam bentuk lain tidak lagi gagal dengan "Arguments must be a single JSON object".** `null` dibaca sebagai tanpa argumen, objek di dalam list atau di dalam string dibuka, dan nilai polos (misalnya path saja) dipasang ke satu-satunya parameter wajib tool itu.

## 2026-12-04: aturan tool agent pindah ke Rust

- **Aturan yang memeriksa setiap panggilan tool (tolak root shell, hapus `/`, fork bomb, unggah rahasia, baca file kredensial, force push; tanya dulu untuk install paket) kini dihitung inti Rust**, dua kali lebih cepat, dengan hasil sama persis pada 24.567 panggilan uji.
- File `brain/security/policy.yaml` dihapus. Aplikasi tidak pernah membacanya, dan isinya memblokir `sudo`, berlawanan dengan aturan yang berlaku.

## 2026-12-04: penjaga "konten dari luar" pindah ke Rust

- **Penanda konten dari luar kini dihitung inti Rust.** Aturannya sama: setelah agent membaca web, video, atau halaman browser, perintah `sudo`, installer dari internet, dan `git push` menunggu jawaban "ya" dari pesanmu sendiri, satu "ya" untuk satu kali jalan. Hasilnya sama persis dengan versi Python pada 5.835 langkah uji.
- Pembatas folder `PathJail` yang tidak pernah dipakai aplikasi dihapus.

## 2026-12-04: alat tanggal dan zona waktu pindah ke Rust

- **Semua alat tanggal (info tanggal, selisih, tambah hari atau hari kerja, konversi zona waktu, Unix timestamp, umur, hitung mundur, hijriah, weton, jadwal cron, HPL kehamilan) kini dihitung inti Rust**, 2 sampai 6 kali lebih cepat. Pembaca tanggal tetap mengerti "17 Agustus 2026", "besok", "+3 hari", "17/08/2026", dan format ISO; hasilnya sama persis dengan versi Python pada 18.836 panggilan uji dan 120.000 teks tanggal acak.
- Tanpa berkas zona waktu sistem (misalnya Windows), zona waktu dibaca dari paket `tzdata` seperti sebelumnya, dan tanggal lokal mengikuti jam komputer.

## 2026-12-04: pengenal error dan pesan error model pindah ke Rust

- **Pengenal error (katalog 610 kasus yang memberi tahu agent penyebab dan cara memperbaiki) dan pesan "model gagal" kini dihitung inti Rust**, 1,8 kali lebih cepat, dengan hasil sama persis pada 6.913 error uji dan 452 kegagalan model.

## 2026-12-04: pengenal jenis tugas pindah ke Rust

- **Pengenal jenis tugas (kode, matematika, tugas sekolah, gambar, analisis) dan deteksi "lanjut" kini dihitung inti Rust**, 5,9 kali lebih cepat, dengan hasil sama persis pada 9.410 pesan uji. Model tetap dipanggil hanya untuk pesan yang ragu.

## 2026-12-04: penyamar rahasia dan pendeteksi prompt injection pindah ke Rust

- **Penyamar rahasia (redaktor) dan pendeteksi prompt injection kini dihitung inti Rust.** Kunci API, token, password di URL, dan header Authorization tetap disamarkan sebelum masuk log, audit, atau balasan web; teks dari luar tetap diberi skor percobaan injeksi. Jawabannya sama persis dengan versi Python pada 27.440 teks uji, dan 1,4 sampai 2,3 kali lebih cepat.
- Untuk itu mesin regex Python sendiri ikut dipindah ke Rust (`rust/core/src/pyre.rs`), supaya kode Python yang memakai `re` bisa pindah tanpa mengubah satu hasil pun. Mesin ini diuji pada semua pola yang dipakai SquidWings dan 135.619 pola acak, semuanya sama dengan `re`.

## 2026-12-04: penjaga perintah shell pindah ke Rust

- **Penjaga perintah shell agent kini dihitung inti Rust.** Aturannya tidak berubah: hapus rekursif di luar folder kerja, menjalankan teks hasil unduhan, membaca kunci SSH atau file kredensial, kode inline yang menghapus folder home, dan shell root tetap ditolak; `sudo` untuk satu perintah dan installer yang dikenal tetap jalan. Jawabannya sama persis dengan versi Python pada 25.562 perintah uji, termasuk error untuk URL dengan host rusak. Perintah agent biasa dinilai 3,3 kali lebih cepat.

## 2026-12-04: pemindai kode berbahaya di Rust, supaya buatan AI tidak berlubang

- **Harness kini memindai kode yang ditulisnya sendiri sebelum bilang selesai.** Pola berbahaya yang biasa ditinggalkan model murah (SQL/command injection, `eval`/`exec`, unpickling, `innerHTML` tanpa escape, rahasia dan API key ter-hardcode, kripto lemah, CORS terbuka, JWT lemah, SSRF, prototype pollution) dideteksi oleh inti Rust. Temuan high/critical di file yang diubah satu giliran menahan giliran itu sampai diperbaiki, atau baris yang sudah ditinjau dan aman diberi `# nosec`. Tujuannya: AI murah tidak menanam CVE atau pintu belakang di aplikasi buatannya.
- **Tool `security_scan`** memindai seluruh kode chat sesuai permintaan, menampilkan tiap temuan sebagai tingkat keparahan, `file:baris`, dan cara memperbaikinya. Satu temuan adalah petunjuk untuk dipastikan, bukan vonis; serangan sungguhannya tetap lewat skill `redhat`.
- **Bukan cuma web.** Pemindai meliputi banyak bahasa dan framework yang dibuat harness: Python, JS/TS, PHP, dan kini Go, Ruby/Rails, Java/Spring, C#/.NET, Rust, C/C++, plus berkas infrastruktur Dockerfile, Terraform, Kubernetes, dan GitHub Actions. Deteksi backdoor khusus ditambah: reverse shell (`/dev/tcp`, `nc -e`), webshell PHP (`system($_GET...)`), eval dari data terenkode base64/rot13, dan perbandingan kredensial ke nilai hardcoded. Rahasia tambahan: kunci service account GCP, URL database berpassword, token npm/Telegram, JWT hardcoded.
- Logikanya persis sama dengan pemindai skill redhat (`scan_patterns.py`, 110 aturan), dipindah ke `rust/core/src/security.rs`. Pada seluruh repo hasilnya identik dengan versi Python (597 temuan, urutan dan isi sama), tapi ~30 kali lebih cepat (37 detik jadi 1,4 detik), jadi cukup ringan untuk jalan tiap perubahan. Versi Python tetap ada sebagai acuan portabel skill, dipatok identik oleh tes.


## 2026-12-04: peta di chat, pilihan yang bisa diketuk, tabel di HP

- **Cari tempat terdekat, hasilnya muncul sebagai kartu di chat.** Minta "carikan restoran terdekat", dan AI menampilkan tempatnya sebagai tab: peta kecil bernomor, jarak, alamat, jam buka, lalu tombol **Rute ke sini**, **Tanya soal tempat ini**, dan **Google Maps**. Kalau AI belum tahu posisimu, ia menawarkan tombol **Pakai lokasi saya** (browser akan minta izin dulu). Datanya dari OpenStreetMap. Kata yang bukan jenis tempat, misalnya "bakso", dicari lewat nama.
- **Rute tampil sebagai peta interaktif.** Setelah kamu memilih tempat, AI membuat kartu rute dengan tiga tab: Google Maps dengan rute yang sudah terisi, peta dengan garis jalannya, dan daftar belokan dalam bahasa Indonesia. Tombol **Mulai navigasi di Google Maps** membuka aplikasinya di HP. Bisa untuk mobil, motor, sepeda, dan jalan kaki.
- **Pilihan dari AI jadi tombol.** Kalau AI menawarkan beberapa pilihan, tiap pilihan muncul sebagai tombol, dan mengetuknya langsung mengirim jawabanmu. Di Telegram dan terminal pilihan itu tetap tampil sebagai daftar.
- **Tabel di HP lebih lega.** Kata di dalam sel tidak lagi terpotong di tengah (dulu "Kategori" jadi "Kat ego ri"), kolom memakai lebar wajarnya, dan tabel yang lebar bisa digeser sampai tepi layar.
- Logika peta (jenis tempat, urutan terdekat, tempat yang tercatat dua kali, rute, link Google Maps) dikerjakan inti Rust. Server Overpass yang sering sibuk kini ditanya bersamaan, dan pencarian cadangan lewat Photon baru jalan kalau Overpass belum menjawab dalam 3 detik.

## 2026-12-03: harness mulai pindah ke Rust

- **Kode `brain/` dipindah ke Rust satu modul demi satu modul** (crate `rust/core`, dimuat langsung di proses Python, tanpa worker). Modul pertama: pencarian skill dan tool. Mencocokkan trigger skill dengan pesan kini sekitar 0,2 ms, sebelumnya 30 ms; pencarian 8 kali lebih cepat. Hasilnya sama persis dengan versi Python, dan file Python-nya dihapus. Rencana dan urutannya ada di `docs/RUST_MIGRATION.md` (fase 11).
- **Folder `input/` pindah ke Rust**: hitung token, anggaran input/output, batas token jawaban, ranking riwayat, pemangkas pesan, penanda cache prompt, dan pemuat think prompt. Hasilnya sama persis dengan versi Python. Pemangkas riwayat panjang 40 kali lebih cepat (12,6 ms jadi 0,3 ms untuk 300 pesan).
- **Keamanan: situs lain tidak bisa lagi mengendalikan agent lewat DNS rebinding.** Saat tunnel menyala, server dulu menerima nama host apa pun. Dengan PIN mati, halaman web jahat yang mengarahkan domainnya ke 127.0.0.1 bisa membaca chat dan membuka socket chat agent. Sekarang mode publik hanya menerima alamat IP, `*.trycloudflare.com`, `*.ts.net`, dan nama di `WEB_ALLOWED_HOSTS`.
- **Judul chat dan brief harian tidak lagi menampilkan `<file name=...>`.** Chat yang dibuka dengan file memakai nama filenya sebagai judul.
- **Kotak tulis di HP:** tombol kirim tetap di dalam kotak pada layar 320 sampai 360 px, dan di layar pendek (keyboard terbuka) judul halaman tidak lagi tertimpa bilah atas.
- **Link HP tidak berganti saat aplikasi direstart.** Layanan baru `squidwings-tunnel` (`python main.py tunnel`) menjaga satu link Cloudflare ke gateway dan mengirimnya ke Telegram hanya kalau alamatnya berubah. Server web (`--tunnel`) memakai link itu, jadi restart setelah update tidak membuat link baru. Link baru hanya muncul kalau cloudflared sendiri berhenti (laptop mati, jaringan putus lama).
- **Alat keuangan, format Indonesia, dan kesehatan di Rust.** Cicilan, bunga, NPV/IRR, diskon, PPN, zakat, terbilang, rupiah, nomor HP, plat nomor, BMI, kalori, dan zona detak jantung dihitung oleh inti Rust, dengan hasil dan pesan error yang sama pada 7.076 panggilan uji.
- **Pemilihan skill di Rust.** Skill yang dibangunkan, panduan yang dipilih, rotasi panduan desain, daftar skill di prompt, adapter skill GitHub, dan salinan skill per chat dihitung oleh inti Rust. Hasilnya sama dengan versi Python pada 194 permintaan uji.
- **Skill dibaca oleh Rust.** Header `SKILL.md` dan `*.md` diurai oleh inti Rust, hasilnya sama dengan pembaca Python sebelumnya pada 96 file uji.
- **Garis besar panduan skill yang panjang** (`load_skill(..., section=...)`) dibuat oleh Rust. Hasilnya sama persis dengan versi Python pada 20 ribu teks uji.
- **Konversi satuan, kalender bulan, tanggal hijriah, weton, dan jadwal cron dihitung oleh Rust.** Hasilnya sama persis dengan versi Python pada 15.607 panggilan uji, pada setiap tanggal dari tahun 1 sampai 9999, dan pada 300 ribu ekspresi cron acak. Konversi satuan 2,2 kali lebih cepat, `cron_next` 4,6 kali.
- **Tiga bagian Rust yang sempat lebih lambat dari Python kini lebih cepat.** Menghitung ulang token riwayat 300 pesan 0,03 ms (Python 0,05 ms, Rust sebelumnya 0,26 ms), daftar skill di prompt 1,4 kali lebih cepat dari Python, dan indeks pencarian skill/tool dibangun 1,5 sampai 1,7 kali lebih cepat.
- **Rust sekarang wajib** (`cargo` dari https://rustup.rs). Intinya dibangun otomatis saat pertama jalan (sekitar setengah menit).
- Tiga file yang tidak dipakai aplikasi dihapus: `brain/utils/retry.py`, `brain/security/integrity.py`, `brain/security/secrets_vault.py`.
- **Batas ruang 15 GB untuk checkout**, diperiksa `scripts/check_all.sh` (`scripts/disk_budget.py`). Sekarang 4,8 GB.

## 2026-12-03: add-on Wi-Fi rumah

- **Halaman Wi-Fi rumah (`/wifi`) untuk memantau dan mengatur router, juga dari luar rumah lewat tunnel.** Isinya: perangkat yang tersambung dan apakah sedang dipakai atau tidur (dengan garis waktu 24 jam), kecepatan unduh dan unggah langsung, pemakaian harian dan 30 hari, sinyal fiber, blokir sementara atau tetap, ganti nama perangkat, nama dan password Wi-Fi, keamanan, channel, lebar kanal, daya pancar, nyala/mati per band, pindai Wi-Fi tetangga dengan saran channel, restart router, dan kabar penting ke Telegram. Setiap perubahan dibaca ulang dari router sebelum dibilang berhasil.
- Pemantauannya dikerjakan **wifid**, layanan kecil dalam Rust yang terus membaca router (status internet setiap 3 detik).
- **Baru mendukung ONT Huawei dengan halaman web `.asp`, diuji di EG8145V5.** Merek lain belum didukung. Isi `WIFI_ROUTER_HOST`, `WIFI_ROUTER_USER`, dan `WIFI_ROUTER_PASSWORD` di `.env`, lalu `python main.py addon install wifi`. Panduan di `addons/wifi/README.md`.

## 2026-12-03: add-on bisa punya halaman sendiri di menu

- **Bagian `page` di `addon.json` memberi add-on halaman sendiri**: tombol di menu kiri, entri di palet perintah, rute seperti `/contoh`, file statis di `/static/<nama>/`, API, dan fungsi yang jalan sekali saat server menyala. Halaman dibuka di dalam halaman chat seperti halaman bawaan. Isiannya diperiksa dulu (rute yang sudah dipakai ditolak, file harus di folder add-on itu), dan halaman hanya muncul saat add-on aktif. Cara pakainya ada di `addons/README.md`.
- Gateway Go meneruskan file `/static/` yang tidak ada di `web/static` ke server Python, jadi file add-on juga terbuka dari browser di laptop itu sendiri, bukan hanya lewat tunnel.

## 2026-12-03: launcher mematikan sesi lama, mengambil versi terbaru, lalu compile

- **`linux.sh` dan `windows.bat` mematikan sesi SquidWings lama dulu.** Sebelum web atau chat menyala, gateway Go dan server Python lama yang memakai port yang sama dihentikan. Kalau sesi lama dijalankan layanan systemd (`squidwings-web.service`), layanannya yang dihentikan, supaya tidak menyala lagi sendiri. Program lain yang bukan SquidWings dibiarkan.
- **Lalu mengambil versi terbaru SquidWings dan skills dari GitHub, compile gateway Go dan worker Rust, baru jalan.** Kalau update mengubah launcher-nya sendiri, launcher dijalankan ulang dengan kode baru.
- **Checkout developer tidak ditarik dari GitHub**: tandai dengan `git config squidwings.dev true` (hanya tersimpan di komputer itu) atau `SQUIDWINGS_DEV=1`.
- `main.py web --replace` juga ikut lebih lengkap: layanan systemd dihentikan lewat systemctl, proses yang tidak mau berhenti dimatikan paksa setelah 15 detik, dan di Windows anak prosesnya ikut berhenti.

## 2026-12-03: ekspor Studio sampai 5 kali lebih cepat dan jauh lebih hemat memori

- **Mesin render Studio sekarang Rust.** Hasil videonya sama persis dengan mesin lama (dicek per frame di 4 proyek asli, 2.505 frame). Ekspor penuh: Demo efek gerak 82 s jadi 15 s, Jedag-jedug 53 s jadi 10 s, Absensi 22 s jadi 10 s, Letusan Toba 156 s jadi 79 s. CPU yang terpakai turun sampai 7 kali, jadi laptop tetap lancar selama ekspor.
- **Video dengan banyak klip tidak lagi makan memori besar.** Letusan Toba (16 klip) dari 5,3 GB jadi 0,9 GB, karena klip yang sudah lewat langsung ditutup.
- **Pratinjau editor lebih ringan saat diputar:** di layar HP yang tajam, pratinjau digambar dengan seperempat piksel selama diputar, lalu kembali tajam saat dijeda.
- Mesin lama (C) tetap dipakai otomatis kalau mesin Rust belum terbangun; `STUDIO_ENGINE=c` memaksanya.

## 2026-12-02: PDF dibaca Rust dari awal sampai akhir

- **PDF dibaca 5 kali lebih cepat** (1.253 halaman: 36,3 s jadi 6,6 s). Seluruh pembacaan teks PDF, dari isi file sampai baris, kata, tabel, kolom, dan Markdown per halaman, sekarang dikerjakan worker Rust. Hasilnya sama persis dengan cara Python (pdfminer dan pdfplumber) pada 1.260 dari 1.262 halaman uji; satu halaman lain dari PDF yang rusak justru terbaca, dan satu PDF terenkripsi tetap dibaca Python.
- **Perbaikan PDF:** mesin pdfium yang dipakai sejak kemarin kadang memecah kata ("Ap p Cash" untuk "AppCash"), membuang emoji, dan menggabungkan baris tabel. Mesin itu sudah dicabut; 42 halaman uji yang terkena kini terbaca benar lagi.
- Halaman yang belum bisa dibaca Rust persis sama (halaman diputar, font Cina/Jepang/Korea tanpa peta huruf sendiri) tetap dibaca Python. `PDF_RUST=off` mengembalikan semua PDF ke cara Python.

## 2026-12-02: OCR dikerjakan Rust, build worker tidak lagi berulang

- **Upload dengan banyak gambar dibaca 2 sampai 3 kali lebih cepat.** Presentasi TT Beach Club (21 gambar): baca + OCR dari 20,9 s jadi 11,2 s di proses baru, dan OCR dari 19 s jadi 6,7 s di server yang sudah jalan. Tiga perubahan, semuanya diukur dulu di 104 gambar asli:
  - Foto berwarna yang pada bacaan pertama tidak berisi teks tidak lagi dibaca ulang 3 kali (kontras, 2x, tajam). Bacaan ulang itu tidak pernah menemukan teks asli di foto, tetapi makan 2 sampai 6 detik per foto. Scan abu-abu tetap dibaca ulang.
  - Pencarian baris yang terlewat sekarang hanya untuk halaman abu-abu. Di 104 gambar berwarna, pencarian ini makan 225 detik dan hanya menambah teks asli di 3 gambar.
  - Gambar besar dibaca sendiri dengan semua core, gambar kecil tetap bertiga sekaligus. Satu foto 1600 px tidak lagi menahan seluruh batch.
- **Ikon tidak lagi menghasilkan huruf sampah** di teks dokumen (方, U, 9, 恭 dari ikon slide).

- **OCR gambar** (slide, scan, foto, tangkapan layar) sekarang dibaca worker Rust dengan model yang sama. Diukur pada 39 gambar asli: 18% lebih cepat, 98% kata sama dengan cara lama, keyakinan rata-rata setara. `OCR_RUST=off` kembali ke OCR Python.
- **GPU NVIDIA dipakai otomatis bila ada, selain itu CPU** untuk OCR dan suara ke teks. Setup memasang library GPU hanya di komputer ber-NVIDIA (ke folder data, bukan ke venv). Paksa dengan `SQUIDWINGS_DEVICE=cpu` atau `cuda`. Kalau GPU gagal dipakai, otomatis kembali ke CPU.
- **Dokumen dan halaman web dipadatkan 5 kali lebih cepat** (Rust): dokumen 600 KB dari 106 ms jadi 19 ms sebelum dikirim ke AI. Hasilnya sama persis dengan cara lama, diuji pada 1.947 file Markdown.
- **PDF kembali lebih cepat dengan hasil benar** (sekitar 23%): spasi asli dibaca dari isi PDF, jadi kata tidak lagi menempel atau terpecah. Diuji pada 27 PDF asli: tidak ada kata yang berbeda dari cara lama. `PDF_REAL_SPACES=off` kembali ke cara lama.
- **Trading: backtest 10 kali lebih cepat** (12.000 bar: 10,2 s jadi 1,0 s). Model regime (HMM) kini dilatih di Rust dengan hasil trade yang identik.
- **Word: daftar bernomor** sekarang tertulis 1, 2, 3 (sebelumnya "1." semua).
- **Perbaikan PDF:** sejak kemarin, sebagian PDF (dari Chrome, Canva, Word) terbaca dengan kata menempel, misalnya "AgenAIberbahasaIndonesia". Penyebabnya mesin PDF baru (pdfium) membuang spasi asli dan menebak sendiri. Halaman seperti itu sekarang dibaca cara lama lagi; diuji pada 28 PDF asli, hasilnya sama persis dengan sebelum mesin baru. PDF jadi kembali ke kecepatan lama sampai pembaca PDF Rust yang benar selesai.
- **Perbaikan:** setelah kode Rust berubah (misalnya setelah update), web dan terminal masing-masing membangun ulang worker dari nol pada saat yang sama, membuat laptop berat beberapa menit dan meninggalkan folder sementara sampai 2 GB. Sekarang hanya satu build yang berjalan, dan hasil `cargo build --release` yang sudah ada langsung dipakai.

## 2026-12-01: Excel, Word, dan PowerPoint dibaca jauh lebih cepat (Rust), OCR 5 kali lebih cepat

- **Excel, Word, dan PowerPoint** sekarang dibaca oleh worker Rust. Workbook 60.000 baris: 35 detik jadi setengah detik. Dokumen Word besar: 1 detik jadi 6 milidetik. Teksnya sama seperti sebelumnya, dengan tiga perbaikan di Excel: angka tidak lagi dipotong ke 6 digit, sel kosong tidak lagi tertulis `NaN`, dan tanda `|` di dalam sel tidak lagi merusak tabel. Kalau Rust belum terpasang atau sebuah file gagal dibaca, cara lama (MarkItDown) yang mengerjakan.
- **OCR** gambar di slide dan scan sekarang memakai OpenVINO, dengan teks yang sama persis. Ikon kecil (hampir persegi, paling besar 320 px) dibaca sekali saja, tidak diulang 4 sampai 5 kali, dan gambar yang sama (misalnya logo di tiap slide) cukup dibaca sekali. Presentasi TT Beach Club (21 gambar, 17 di antaranya ikon): 85 detik jadi 13,7 detik. `OCR_ENGINE=onnxruntime` kembali ke mesin lama.
- **Pembagian bahasa baru**: Rust untuk semua kerja berat, Python untuk machine learning, Go untuk web. Rencananya ada di `docs/RUST_MIGRATION.md`.
- **Cari teks di file** (`file_search`) dan **baca halaman web** sekarang dikerjakan Rust, bukan Go: cari di 56 ribu file hampir 2 kali lebih cepat (1,3 s jadi 0,7 s), hasilnya sama persis.
- **Perbaikan:** setelah update otomatis, upload dokumen dan pencarian file bisa hang tanpa batas waktu karena worker menunggu dirinya sendiri dibangun ulang. Sekarang langsung dikerjakan Python selama worker dibangun.
- Jawaban besar dari worker dibaca Python 50 kali lebih cepat.
- **Web: file diolah saat pesan dikirim.** Memilih file sekarang langsung memunculkan chip tanpa menunggu; teks, gambar, dan OCR dibaca di server saat pesan dikirim, terlihat sebagai langkah "Membaca ..." di bawah jawaban, dan tetap jalan walau HP tidur. File yang chipnya dihapus sebelum dikirim tidak pernah diolah. File yang menunggu disimpan paling lama 6 jam.
- **PDF dibaca 3 kali lebih cepat** (102 halaman: 4,0 detik jadi 1,35 detik), dengan hasil yang sama persis. Huruf, garis, dan kotak tiap halaman kini dibaca worker Rust lewat pdfium; cara menyusun baris, tabel, dan kolom tidak berubah.
- **Terminal web:** saat laptop sedang sibuk, prompt shell (`user@laptop:~$`) kadang ikut masuk ke hasil perintah yang dibaca AI. Sekarang hasilnya berhenti tepat di akhir perintah.

**Untuk yang update (aman tanpa langkah tambahan):**

- **Tanpa Rust terpasang** semuanya tetap jalan seperti sebelumnya lewat Python, hanya tidak secepat ini. Untuk versi cepat, pasang Rust dari https://rustup.rs lalu restart SquidWings.
- **Dengan Rust**, worker dibangun sekali secara otomatis di belakang (sekitar 25 detik) dengan prioritas terendah dan setengah core, jadi laptop tetap enak dipakai. Folder build sementara dihapus setelahnya; yang tersisa hanya program 5 MB (`rust/bin/`). Selama build, Python yang mengerjakan.
- **OpenVINO** (unduhan sekitar 250 MB) ikut terpasang saat update di komputer x86_64 dan ARM64. Kalau gagal atau tidak tersedia, OCR otomatis memakai mesin lama.
- **Worker Go dihapus**, diganti worker Rust. Gateway Go (web) tetap.
- Sudah diuji dengan file jahat: halaman web dan dokumen Word bersarang 200.000 tingkat dibaca dalam 0,04 sampai 0,16 detik tanpa membuat worker jatuh.
- Bisa dimatikan kapan saja: `SQUIDWINGS_RUST_WORKER=off` (kembali ke Python) dan `OCR_ENGINE=onnxruntime` (mesin OCR lama).

## 2026-12-01: Baca PDF dan scan sastra, file Telegram tanpa caption, add-on Game

- **PDF dan scan dua kolom** (antologi puisi, jurnal, majalah, slide berkartu) sekarang dibaca per kolom: judul dulu, lalu kolom kiri dari atas ke bawah, lalu kolom kanan. Sebelumnya baris kiri dan kanan digabung jadi satu baris, sehingga setiap kalimat terpotong. Berlaku untuk PDF teks dan hasil OCR. Tabel, formulir, dan blok tanda tangan yang bertingkat tidak ikut dipecah.
- **PDF dengan lapisan teks rusak** (font tanpa peta huruf, keluar sebagai `(cid:12)` atau huruf acak) sekarang dikenali, lalu halamannya dibaca ulang dari gambarnya dengan OCR.
- **Huruf awal besar** (drop cap, `H ujan`) disambung lagi ke katanya, dan **judul berspasi lebar** (`P R O L O G`) dibaca sebagai satu kata.
- **Spasi yang hilang** di baris rata kiri-kanan (`tahunenampuluhan`) dikembalikan dari posisi kata yang dilaporkan OCR.
- Diukur pada 19 halaman sastra uji (puisi, prosa, ejaan lama, pantun, dua kolom, teks miring, dan satu PDF berfont rusak; versi PDF teks, scan 200 dpi, dan foto 130 dpi). Kata yang terbaca benar naik dari 72% ke 98% (PDF teks), dari 85% ke 99,7% (scan), dan dari 83% ke 96% (foto). Halaman dua kolom naik dari 15-18% ke 94-98%, PDF berfont rusak dari 0% ke seluruh isinya terbaca.
- **Telegram:** file, foto, atau voice note yang dikirim tanpa caption tidak lagi didiamkan. File diterima, diperiksa, lalu ditawari tombol aksi atau ditanya mau diapakan. Kalau tidak ada flow yang bisa menerima file, bot membalas dan menjelaskan caranya.
- **Gateway Go jadi bawaan.** `./linux.sh` dan `windows.bat` sekarang menjalankan web lewat gateway Go: file halaman disajikan Go dengan gzip, sehingga halaman chat termuat sekitar 4 kali lebih cepat (37 ms jadi 8 ms, 1.268 KB jadi 340 KB). `--tunnel` sekarang juga bisa lewat gateway. Python di belakangnya tetap update otomatis. Tanpa Go, server Python jalan sendiri seperti dulu; `./linux.sh web` memaksa cara itu.
- **Satu launcher per OS:** `run.sh`, `run-go.sh`, dan `run.bat` diganti `linux.sh` (Linux dan macOS) dan `windows.bat`. Baru: `./linux.sh --tunnel` (atau `windows.bat --tunnel`) langsung membuka web dengan link Cloudflare untuk HP, yang juga dikirim ke Telegram. Opsi saja seperti `--port 9000` dianggap opsi web, dan gateway Go sekarang `./linux.sh go`.
- **Telegram: antrean tugas.** Kirim beberapa tugas sekaligus, misalnya saat kamu jauh dari laptop. Tiap tugas diberi nomor dan dikerjakan satu per satu. Bot memberi kabar saat tugas masuk antrean ("Tugas #4 masuk antrean ke-2") dan saat mulai dikerjakan. Sebelumnya, pesan keempat yang datang saat tiga masih menunggu dibuang diam-diam. Antrean muat 20 tugas, dan kalau penuh bot bilang. Perintah baru: `/antrean` (tugas yang jalan dan menunggu, berapa lama) dan `/batal 3`, `/batal`, `/batal semua`. Antrean disimpan di memori, jadi restart server melupakan tugas yang belum mulai.
- **Add-on Game (Riso Range):** game tembak 3D dengan mode Battle Royale dan Tarung Kill sekarang jadi add-on, dibuka lewat menu **Game** (Alt+7). Nyalakan dengan `python main.py addon install game`, lalu restart server. Di HP, tombol buka di tab baru (`/game/play`) memberi layar penuh dan gyro. Game berhenti menggambar saat kamu pindah ke chat, supaya perangkat tidak panas.

## 2026-11-30: Studio: video baru = HyperFrames yang bisa diedit seperti Toba, dan Duplikat

- **Video baru** sekarang dibuat sebagai proyek HyperFrames yang diedit di Video kode, seperti Letusan Toba: judul, label, keterangan, warna, dan durasi tiap adegan jadi isian, dan pratinjaunya langsung ikut. Kalau satu adegan dipanjangkan, adegan berikutnya ikut bergeser. Kanvas Studio (keyframe) tetap bisa dipilih.
- Template dasarnya tersedia dalam bentuk 9:16, 16:9, 1:1, dan 4:5, membawa font dan animasinya sendiri, jadi diputar dan dirender tanpa internet.
- **Duplikat** di kartu Riwayat dan di Video kode: salin video (misalnya Toba) dengan nama baru di chat yang sama, lalu ubah isinya. Video aslinya tidak berubah. Cache dan hasil render tidak ikut disalin.
- AI juga membuat video baru dengan cara ini (`studio_video_new`) dan bisa menduplikat video (`studio_duplicate`).

## 2026-11-30: Asisten digital: kerjakan tugas di Chrome dengan akunmu

- Instruksi seperti "upload laporan PKL ke Google Classroom pakai akun sekolah" sekarang dikerjakan sendiri oleh asisten: memilih profil Chrome dari nama dan email, mencari situsnya di history dan bookmark, login, mencari file di folder-foldermu, mengunggah, lalu menekan Serahkan. Hasilnya dilaporkan di chat yang sama dengan screenshot.
- Login: asisten memakai email dan password yang kamu simpan lewat formulir `/browser/login`. Password terenkripsi di komputer ini, tidak lewat chat, tidak pernah dilihat AI, dan hanya diketik di situs pemiliknya.
- Kalau situs meminta manusia (CAPTCHA, verifikasi perangkat, kode 2 langkah, login ditolak), asisten berhenti dan memberi tahu halaman dan langkahnya. Selesaikan di jendela Chrome itu, lalu balas "lanjut".
- Asisten hanya mengetik dan mengunggah di situs yang kamu sebut, jadi halaman lain tidak bisa membelokkan file atau password ke tempat lain.
- Chrome 136 ke atas menolak dikendalikan di profil aslimu, jadi setiap profil punya jendela Chrome milik asisten sendiri. Login cukup sekali per akun.

## 2026-11-30: Video kode: sinkron otomatis tiga lapis

- Mengubah teks atau warna di **Video kode** sekarang langsung terlihat di pratinjau, tanpa Simpan dulu. Teks yang punya `id` dan warna di variabel CSS berubah dalam sekejap. Perubahan lain (waktu, media, judul 3D) tampil sesaat setelah berhenti mengetik. File proyek baru berubah saat **Simpan**.
- Pratinjau tidak lagi berkedip hitam dan tidak kembali ke awal: versi baru dimuat di belakang, dibawa ke detik yang sedang ditonton, lalu menggantikan yang lama.
- Kalau AI atau IDE mengubah proyek saat editor terbuka, isian dan pratinjau ikut diperbarui sendiri dalam beberapa detik. Isian yang belum disimpan tetap ada.
- Isian yang belum valid (misalnya warna yang baru setengah diketik) diberi tanda dan keterangan cara memperbaikinya; isian lain tetap tampil di pratinjau.
- Sinkron otomatis bisa dimatikan dengan kotak centang di bawah pratinjau.

## 2026-11-30: Studio: halaman Riwayat proyek dari semua chat

- Membuka tab **Studio video** sekarang menampilkan **Riwayat proyek**: semua video yang pernah dibuat, dari semua chat, yang terakhir diubah paling atas dan dikelompokkan per tanggal. Mirip beranda CapCut. Sebelumnya Studio hanya melihat proyek milik chat yang sedang terbuka, lalu langsung membuka proyek pertama.
- Isinya proyek Studio dan video kode (HyperFrames, Remotion). Kartu menampilkan frame dari video, durasi, jenis, nama chat asal, dan waktu diubah. Video yang sudah dirender diputar tanpa suara saat kursor di atasnya.
- Ada pencarian, saringan (Semua, Chat ini, Studio, Video kode), dan kartu **Buat video baru**.
- Kartu dibuka di chat asalnya, jadi simpanan dan chat revisi tetap masuk ke chat itu. Tombol **Riwayat** di bilah atas membuka halaman ini kapan saja, dan Esc kembali ke editor.

## 2026-11-30: Video kode: video 3D bisa diedit dan diputar di editor

- Pratinjau proyek HyperFrames di **Video kode** sekarang bisa diputar: tombol Putar/Jeda dan penggeser waktu. Sebelumnya pratinjau hanya menampilkan halaman diam, dan adegan 3D (WebGL) tidak tergambar sama sekali.
- Bug: halaman HTML yang dibagikan sebagai app (`/a/`) gagal memuat file JS, font, dan gambarnya sendiri kalau file itu terpisah. Sandbox membuat halaman punya origin sendiri, lalu header server `same-origin` memblokirnya. Ini juga memengaruhi app di chat dan Telegram. Sekarang `/a/` mengizinkan file app itu sendiri dimuat.
- Render dari Video kode menjalankan langkah `prerender` milik proyek lebih dulu kalau ada di `package.json`. Kalau gagal, render berhenti dan log-nya ditampilkan.
- Contoh pertama: video tipografi 3D Letusan Toba. Judul 3D, keterangan, label, kredit, warna, dan waktu tiap adegan bisa diubah dari editor. Kalau satu adegan dipanjangkan, adegan sesudahnya ikut bergeser bersama kamera dan letusannya, lalu render menyalin perubahan itu ke `naskah.md` dan membuat ulang suaranya.

## 2026-11-30: Studio: video transparan, dan link Studio langsung

- Klip video **transparan** (WebM VP8 atau VP9 dengan alpha, misalnya judul 3D tanpa latar) sekarang tetap transparan saat diekspor. Sebelumnya mesin render membacanya sebagai gambar penuh, sehingga latar di bawahnya tertutup hitam. Klip transparan juga tidak dibuatkan proxy, karena proxy H.264 menghilangkan transparansinya.
- Alamat `/studio?session=...&project=...` yang dibuka langsung (tab baru atau link dari luar) sekarang membuka video yang dimaksud. Sebelumnya Studio pindah ke chat terakhir dan tampil kosong.

## 2026-11-29: Harness bisa pulih sendiri dari error (610 kasus)

- Setiap tool yang gagal sekarang dikenali dari katalog 610 kasus error di 14 bidang: provider model, jaringan dan TLS, file dan folder (Linux dan Windows), Python, pip/uv/npm/composer/go, git, ffmpeg/yt-dlp/whisper/Chrome, database (SQLite, MySQL, PostgreSQL, Redis, MongoDB, ORM), Telegram Bot API, harness sendiri (guard, worker Go, render, Studio, skill), shell dan sistem, web dev (Node, Vite, Next, React, TypeScript, CORS, FastAPI), PHP/Laravel, dan Docker/sandbox/tunnel.
- Kalau aman, harness memperbaikinya sendiri lalu mengulang: koneksi putus atau timeout pada tool baca, batas 429 (menunggu `retry-after`), database SQLite terkunci, folder tujuan yang belum ada (hanya di folder kerja chat), dan worker Go yang macet. Paling banyak 2 kali, dan agent diberi tahu bahwa panggilan tadi pulih.
- Kalau tidak bisa diperbaiki otomatis, agent menerima penyebab dan langkah perbaikannya yang tepat (misalnya `No module named 'cv2'` artinya pasang `opencv-python-headless`), atau tahu bahwa hanya pengguna yang bisa (key, saldo, password) sehingga bertanya dan tidak mengulang terus.
- Perintah shell tidak pernah diulang otomatis, karena bisa saja sudah mengubah sesuatu sebelum gagal. Model yang kamu pilih tetap tidak diganti. Pengaman perintah tetap berlaku.
- Pesan error model sekarang menyebut langkah perbaikannya (misalnya parameter mana yang harus dibuang). Penolakan Telegram menyebut cara memperbaikinya, dan pesan Telegram yang gagal karena koneksi ditolak dikirim ulang sekali.
- Ringkasan kasus dan kejadian terakhir: `/api/recovery`.

## 2026-11-29: Batal di ekspor Studio tidak lagi mematikan server

- Menekan **Batal** saat ekspor Studio berjalan di server mematikan seluruh server web. Mesin render dan ffmpeg berjalan di process group yang sama dengan server, dan pembatalan membunuh seluruh group itu. Sekarang render berjalan di group sendiri, dan `kill_tree` tidak pernah membunuh group milik prosesnya sendiri (pengaman untuk semua pemanggil).
- Diuji dengan render sungguhan yang dibatalkan di tengah jalan: render berhenti, prosesnya tetap hidup.
- Updater otomatis diuji dari dua versi lama (clone git 9 commit di belakang, dan ZIP download tanpa `.git` 14 commit di belakang): keduanya berakhir 100% sama dengan ZIP terbaru dari GitHub (887 dari 887 file, tanpa file beda, hilang, atau lebih).

## 2026-11-29: Studio: layer 3D

- Setiap lapisan bisa diputar dalam 3D seperti layer 3D After Effects: **Rotasi X**, **Rotasi Y**, dan **Z** (kedalaman) di Properti, semuanya bisa di-keyframe. Jarak kamera diatur di pengaturan video (**Kamera 3D**, bawaan 2000 px; makin kecil makin kuat perspektifnya). Lewat 90 derajat, sisi belakang lapisan terlihat terbalik.
- Lapisan digambar datar dulu (dengan efek dan blur-nya), lalu diproyeksikan per piksel. Rumusnya sama di mesin C (ekspor) dan pratinjau: selisih rata-rata 0,01 sampai 0,06 dari 255, tepi kartu di bawah 0,75 px. Bayangan dan motion blur ikut bekerja pada lapisan 3D.
- Preset gerak baru: Balik 3D, Kartu miring 3D, Putar 3D. AI di chat Studio tahu cara memakai 3D dan resep video tipografi "jedag-jedug".
- Diuji dengan video tipografi beat 12 detik (1080x1920, 120 BPM): dibangun dari naskah, diekspor ke MP4 dalam 70 detik memakai GPU.

## 2026-11-29: Studio: keyframe ala After Effects, goyang, bayangan, dan motion blur

- Keyframe sekarang bisa dipilih banyak (`Shift`/`Ctrl` + klik, seret kotak, `Ctrl+A`), digeser bersama dengan snap ke playhead dan keyframe lain, disalin dan ditempel di playhead (`Ctrl+C`/`Ctrl+V`), dan digeser per frame (`Alt+←/→`).
- Easing langsung dari keyboard atau klik kanan: `F9` Easy Ease, `Shift+F9` pelan di awal, `Ctrl+Shift+F9` pelan di akhir, `Ctrl+Alt+H` tahan. Bentuk diamond di timeline menunjukkan jenisnya: belah ketupat linear, sudut membulat ada easing, kotak tahan.
- `J`/`K` lompat ke keyframe sebelumnya/berikutnya, `[` `]` memindah lapisan ke playhead, `Alt+[` `Alt+]` memotongnya. Keyframe posisi pindah dari `K` ke `P`, seperti After Effects.
- Baris X, Y, Skala, Rotasi, dan Opasitas selalu tampil di timeline untuk lapisan terpilih, masing-masing dengan tombol ◇ untuk menambah keyframe di playhead.
- Angka di Properti bisa diubah dengan menyeret labelnya (`Shift` 10x, `Alt` halus). Satu seretan = satu langkah urungkan.
- Panel baru **Efek gerak**: goyang (wiggle posisi, rotasi, skala), bayangan (warna, jarak, arah, lembut), dan motion blur (sampel, shutter). Dihitung oleh mesin C saat ekspor dan oleh pratinjau dengan rumus yang sama: selisih rata-rata 0,04 sampai 0,2 dari 255.
- AI di chat Studio tahu ketiga efek ini (`wiggle`, `shadow`, `motionBlur` di motion.json).

## 2026-11-29: "kirim lagi file X" lewat Telegram benar-benar mengirim, dengan tombol web app

- Meminta ulang file yang sudah pernah dibuat (misalnya "kirim file html undangan") dulu tidak mengirim apa-apa: AI membagikan file lama yang tidak berubah, dan alur hanya mengenali file baru atau yang baru ditulis ulang. Akibatnya dokumen dan kartu aplikasinya (tombol **Buka aplikasi** yang membuka web app di Telegram) tidak terkirim. Sekarang setiap `share_file` dicatat waktunya, jadi membagikan ulang juga terkirim.
- Baris jawaban yang hanya berisi tautan ke server ini (`[Buka aplikasi](/a/...)`, `[Unduh ...](/api/session/...)`) dibuang dari pesan Telegram. Di Telegram tautan itu hanya teks mati; tombol yang asli datang bersama file dan kartu aplikasinya.

## 2026-11-29: file besar ke Telegram

- File HTML yang diminta lewat Telegram tidak lagi hilang karena batas 30 MB. Dulu batas itu dihitung atas seluruh folder chat, bukan halamannya saja, sehingga halaman kecil di samping sebuah video ikut ditolak, dan file HTML-nya sendiri juga tidak dikirim. Sekarang kartu aplikasi dan file dikirim terpisah: gagal satu tidak menahan yang lain.
- Aplikasi HTML hanya membawa yang dipakai halaman (file yang dirujuk HTML, CSS, dan JS, ditambah aset web sampai 25 MB per file). Video, arsip, dan dokumen yang tidak dipakai tidak ikut. File besar dibuat hard link, tanpa memakan disk lagi. Batasnya naik dari 30 MB ke 1 GB.
- File di atas batas kirim bot Telegram (50 MB) dikompres ZIP dulu bila jenisnya teks (HTML biasanya tinggal seperlima). Bila masih terlalu besar, bot mengirim kartu dengan tombol **Unduh**, dan tautannya berlaku 30 hari.
- Kredensial > Telegram > **Server Bot API**: isi alamat server Bot API lokal (telegram-bot-api dengan `--local`) untuk mengirim dan menerima file sampai 2000 MB. Kosong berarti server resmi seperti sebelumnya.

## 2026-11-29: bagian berat dikerjakan Go, tetap satu run

- Membaca halaman web dan `file_search` sekarang dikerjakan worker Go. Untuk halaman web: 8 halaman asli dibaca dalam 247 ms, dulu 1,5 detik, dengan RAM puncak 74 MB (dulu 90 MB). Halaman 600 KB: 179 ms (dulu 1,7 detik). `file_search` yang menyisir semua file 3 sampai 5 kali lebih cepat.
- Hasilnya sama dengan Python. Ini diuji per kata di 8 halaman asli dan 33 halaman lokal, dan sama byte demi byte di halaman kalibrasi; pencarian file sama jumlah, file, baris, dan teksnya. Satu yang berbeda dengan sengaja: Hacker News, yang di Python hanya menjadi tabel kosong, sekarang terbaca isinya.
- Tetap satu run: Python menyalakan worker sebagai proses anak (tanpa port), membangunnya sendiri bila belum ada atau sesudah update, dan worker ikut berhenti bersama Python. Tanpa Go di mesin, Python yang mengerjakan seperti dulu. `SQUIDWINGS_GO_WORKER=off` mematikannya.

## 2026-11-29: riset tanpa kerja dobel, "selesai" tidak menunggu judul

- Riset (PLAN, SEARCH, COMPILE, EXECUTE) dulu memanggil model di tahap COMPILE untuk menulis ringkasan sekitar 8.700 huruf (69 detik di satu jawaban berita), padahal EXECUTE hanya membaca 1.000 huruf pertamanya, sehingga model mencari di web lagi. Sekarang COMPILE menyusun rencana dan sumber yang sudah dibaca tanpa model (instan), dan EXECUTE menerimanya utuh sampai 9.000 huruf beserta URL-nya.
- Pencarian di tahap SEARCH berjalan bersamaan, tidak lagi satu per satu. Query yang sama hanya dicari sekali.
- Di web, tanda "selesai" pada pesan pertama sebuah chat dulu bisa menunggu sampai 5 detik untuk judul buatan AI. Sekarang "selesai" langsung dikirim, judul diselesaikan di belakang (sampai 30 detik), dan halaman mengambilnya sendiri beberapa detik kemudian.

## 2026-11-29: tiap pesan 3 detik lebih cepat, RAM awal 20 MB lebih hemat

- Penebak jenis tugas cadangan (model murah) ternyata butuh 3 sampai 26 detik untuk satu jawaban pendek, sehingga hampir setiap pesan menunggu 3 detik sampai batas waktunya habis, lalu tetap memakai tebakan kata kunci. Sekarang, setelah gagal dua kali berturut-turut, penebak itu istirahat 15 menit dan pesan langsung jalan. Log menyebut jenis errornya (misalnya `TimeoutError`), tidak lagi kosong.
- numpy (khusus OCR), bs4, lxml, dan markdownify (khusus membaca halaman web) baru dimuat saat pertama dipakai. RAM server saat start turun dari 102 MB ke 82 MB.
- Ukuran yang lain sudah cepat dan tidak diubah: memilih skill sekitar 1,5 ms, memilih tool dari 201 tool sekitar 7 ms, menjalankan tool file 2 sampai 5 ms, perintah shell sekitar 34 ms. Sisa waktu sebuah jawaban hampir seluruhnya waktu tunggu model.

## 2026-11-29: mulai pindah ke Go, fase 0 (gateway)

- SquidWings mulai ditulis ulang dalam Go, bertahap dan tanpa berhenti dipakai. Rencana lengkap, urutan fase, dan aturannya ada di `docs/GO_MIGRATION.md`.
- `./run-go.sh` menjalankan gateway Go di http://127.0.0.1:8080. Gateway menyalakan server Python di port 8090, menyajikan file halaman (`/static`) sendiri dengan gzip, dan meneruskan rute lain, termasuk WebSocket chat dan terminal, ke Python. `./run.sh` tetap jalan seperti biasa.
- Hasil ukur: gateway melayani sekitar 23 ribu request per detik untuk file halaman dengan RAM 37 MB. `app.js` yang dikirim ke browser turun dari 108 KB menjadi 32 KB.
- Keamanan tetap sama: hanya browser di komputer ini yang dilayani langsung oleh Go. Permintaan dari HP, LAN, atau tunnel tetap lewat Python, sehingga PIN akses berlaku. Untuk sementara gateway menolak `--host` selain loopback.
- `scripts/check_all.sh` sekarang juga menjalankan `gofmt`, `go vet`, dan `go test` untuk folder `go/`.

## 2026-11-29: tombol Telegram yang bisa diatur sendiri, dan halaman chat yang lebih rapi

- Bot Telegram sekarang punya keyboard sendiri di bawah kolom ketik, khusus untuk pemilik. Isinya bisa diatur: tombol **Tanya AI** mengirim pertanyaan yang ditulis pemilik (misalnya "📰 Berita hari ini"), jenis lain langsung menjalankan aksi (Menu cepat, Chat baru, Status, Bantuan). Bawaannya enam tombol, paling banyak dua belas.
- Atur dari web di Tim agent › Kredensial › Tombol Telegram, lengkap dengan pratinjau keyboard seperti di HP. "Simpan & kirim ke Telegram" langsung memperbarui keyboard di chat pemilik.
- Atur juga dari Telegram: `/tombol` (daftar), `/tombol tambah Nama = pertanyaan`, `/tombol hapus 3`, `/tombol reset`.
- Perintah baru: `/start` (kartu sambutan, keyboard, dan Menu cepat), `/baru` (kosongkan ingatan chat, file tetap ada), `/status`, `/bantuan`. Semuanya muncul di tombol menu bot. Pelanggan bot publik tidak pernah mendapat keyboard atau perintah ini.
- Halaman chat: nama model tampil pendek (`deepseek-v4.1-flash`, bukan jalur router lengkap), chat dari Telegram dapat badge `TG`, kartu saran sejajar dan rapi di HP, kartu Brief sejajar dengan kolom ketik dan memudar di bawah bila masih ada isi, daftar chat memudar di bawah alih-alih memotong baris, `Ctrl K` tidak tampil di HP.
- Tombol Simpan/Tes di halaman Kredensial turun baris di layar sempit, tidak lagi terdorong keluar layar.

## 2026-11-29: link masuk ke Telegram saat tunnel dibuka

- Begitu `main.py web --tunnel` mendapat alamat publik, harness mengirim pesan ke chat Telegram pemilik dengan tombol "Buka SquidWings". Ketuk sekali, browser langsung masuk tanpa mengetik PIN, lalu tetap masuk selama 30 hari.
- Link berlaku 30 menit dan ditandatangani dengan rahasia yang sama dengan cookie akses. Mengganti PIN mematikan semua link yang sudah terkirim. PIN akses tetap bisa dipakai seperti biasa.
- `TELEGRAM_ACCESS_LINK=0` mematikan pengiriman link.
- `REMOTE_PIN=off` di `.env` mematikan semua PIN (akses jarak jauh dan router). Siapa pun yang punya alamat tunnel bisa langsung memakai agent, dan Telegram hanya menerima alamatnya.

## 2026-11-29: skill redhat dirombak untuk serangan jaman sekarang

- `skills/builtin/redhat/` sekarang gate wajib sebelum "selesai" untuk semua web/API/aplikasi, bukan narasi. Tambah tiga runner baru (stdlib, tanpa DoS, hanya target yang pengguna miliki):
  - `scripts/attack_runner.py` melawan target lokal: dotfiles, security headers, cookie flags, CORS reflection, debug leak, admin unauth, SQLi (time + error), XSS, path traversal, open redirect, SSRF, cmd injection, SSTI, Host-header/cache poisoning, JWT weak (alg none, HS256 wordlist), GraphQL introspection/batching, prototype pollution, API discovery, JS bundle secret scrape, missing auth, IDOR, mass assignment, rate limit, user enumeration. Menulis `security/findings.{json,md}`.
  - `scripts/bot_sim.py` mensimulasi bot farm jaman sekarang: credential stuffing dengan combo list, user enumeration timing + body, scraping sitemap, JS bundle secret scrape, API doc discovery.
  - `scripts/ai_attack.py` untuk app yang memanggil LLM: prompt injection langsung dan indirect, system prompt leak lewat canary, tool abuse, jailbreak lunak, cost drain.
- `scripts/scan_patterns.py` menambah pola modern: default Laravel/Django secrets, `APP_DEBUG=true`, GraphQL introspection, sink prompt injection (`system_prompt + user_input`), lodash.merge pada body, HS256 secret literal, cookie `SameSite=None` tanpa `Secure`, API key AI (`sk-`, `sk-ant-`, `AIza`).
- `references/`: `modern-attackers.md` (empat lawan jaman sekarang), `attack-procedure.md` (runbook enam langkah), `pre-ship-gate.md` (checklist PASS/FAIL), `vuln-classes.md` diperluas sampai kelas 36 termasuk prompt injection, tool abuse, cost drain, credential stuffing, JWT confusion, GraphQL abuse, prototype pollution.
- `build-web.md` dan `build-backend.md` menyebut tiga runner secara eksplisit. Penyebabnya nyata: klien web ter-hack karena gate ini diloncati.

## 2026-11-28: model di luar paket key tidak lagi mematikan key-nya

- Provider seperti Kagiro mendaftar semua model di `/v1/models`, padahal key-nya cuma boleh memakai sebagian. Jawaban 401/403 yang menyebut nama model ("model qwen4-max tidak termasuk paket key ini") dulu dianggap key rusak: akunnya diistirahatkan 30 menit, sehingga model yang sebenarnya boleh pun ikut gagal dengan "Semua akun Kagiro sedang istirahat atau penuh". Sekarang hanya model itu yang diistirahatkan di akun tersebut. Pesannya menyebut bahwa model di luar paket key, dan mode Auto langsung pindah ke model lain.

## 2026-11-28: rtk untuk hemat token, dan skill SquidWings untuk semua AI

- **rtk** (github.com/rtk-ai/rtk, edisi Apache-2.0): keluaran perintah dipadatkan sebelum dibaca model. Tes cuma menampilkan yang gagal, `git status` jadi beberapa baris, `ls` jadi pohon ringkas. Contoh di repo ini: `git status` 667 jadi 254 karakter. Exit code tidak berubah dan kegagalan tidak pernah disembunyikan; `rtk bypass <perintah>` untuk keluaran penuh.
  - `python main.py rtk install` memasang binary resmi dari GitHub dan menolaknya kalau SHA-256 tidak cocok dengan `checksums.txt` rilis, lalu menyambungkannya ke Claude Code, Codex, dan Antigravity (hook rtk sendiri). `rtk gain` menunjukkan yang dihemat.
  - Perintah agent SquidWings (`execute_command`) ikut lewat rtk setelah pemeriksaan keamanan; hasilnya diberi tanda `rtk` dan cara melihat keluaran penuh. `RTK=off` mematikannya.
- **Skill SquidWings untuk semua AI.** Server MCP `squidwings-skills` (tanpa paket tambahan) memberi setiap AI tiga tool: cari skill, baca skill (panduan panjang per bagian), dan daftar skill, untuk semua skill: bawaan, GitHub, add-on, dan unggahanmu. `python main.py skills connect` mendaftarkannya ke Claude Code, Codex, Antigravity, Kilo, dan juga Gemini CLI, Cursor, OpenCode kalau terpasang; sinkron skill harian mengulanginya untuk AI yang baru dipasang. Konfigurasi dibackup dulu, dan file dengan komentar tidak ditimpa.
- Tim "Video lengkap": saran lint tentang memecah file ke sub-komposisi tidak lagi dihitung sebagai peringatan (agent sempat kehabisan langkah karenanya), dan kalau run selesai tanpa video tapi proyek HyperFrames-nya ada, harness merendernya sendiri.
- **Perbaikan untuk Windows** (diuji dengan Python Windows: seluruh suite lolos atau dilewati dengan alasannya):
  - Pemeriksa keamanan perintah error untuk setiap perintah (path `C:\\Users\\...` dibaca sebagai escape regex), dan perintah yang membaca kunci SSH atau kredensial tidak tertahan. Keduanya diperbaiki.
  - Mengganti teks di file ber-CRLF tidak lagi menghasilkan baris kosong ganda.
  - Port yang sedang dipakai tidak lagi terbaca bebas, pesan "port dicadangkan Windows" menggantikan "butuh administrator", dan program pemegang port ditemukan lewat `netstat`.
  - Tunnel mengunduh `cloudflared.exe` sendiri; mode sandbox Docker menjelaskan bahwa ia belum didukung di Windows; rekam suara di terminal mengarahkan ke tombol mikrofon di web.
  - Path di hasil tool, link file, dan daftar panduan skill memakai `/` di semua sistem.
  - Tes: pengaman jaringan menutup jalur koneksi asyncio Windows dan membolehkan socketpair Windows; tes yang butuh Git, torch, atau shell sungguhan dilewati dengan alasan kalau tidak ada; tes tidak lagi bergantung pada `.env` mesin pengembang.

## 2026-11-28: video tim yang lebih rapi dan lebih kaya, template langsung tampil

- **`video_check` mengukur tata letak sendiri** (`brain/utils/video_probe.py`), melengkapi `hyperframes check`. Di tengah setiap adegan videonya diputar di Chrome, lalu diukur: teks yang keluar dari kotaknya (termasuk teks di dalam ilustrasi SVG, seperti "NOMOR 042" yang meluber dari layar tiket di uji coba), teks di luar frame, frame yang hampir kosong tanpa judul besar, dan semua adegan yang memakai kotak yang sama di tempat yang sama. Jeda sesaat antar adegan tidak dihitung kosong.
- **Tim "Video lengkap" diminta membuat video yang tidak polos:** naskah punya kolom tata letak dan visual per adegan, tiap adegan tata letaknya berbeda dan punya visual yang membawa idenya, dan frame dipakai penuh. Probe di atas yang memastikannya.
- **Daftar template Tim agent tidak kosong lagi** tepat setelah server start: halaman menunggu daftar model selesai dimuat, bukan menampilkan daftar kosong.

## 2026-11-28: Menu cepat di web dan Telegram

- **Menu yang muncul sendiri.** Tempel link atau lampirkan file di chat web, chip Menu cepat langsung muncul di atas kotak ketik: link video dapat "Download video" dan "Transkrip", link biasa "Ringkas halaman", PDF dan Word "Analisa dokumen" (Word juga "Jadikan PDF"), ZIP "Perbaiki ZIP", audio dan video "Transkrip". Tombol **Menu** di sebelah lampiran membuka semuanya dengan pilihannya (resolusi, mode analisa, catatan).
- **Download video tanpa AI.** Info video (judul, channel, durasi) dibaca dulu, lalu pilih 360p, 480p, 720p, 1080p (sesuai yang tersedia), MP3, atau subtitle. Berjalan langsung di server, jadi cepat dan tidak memakai token; hasilnya tampil sebagai video di chat dan tersimpan di riwayat.
- **Telegram:** `/menu` (juga di tombol menu bot) menampilkan semua aksi. Link yang dikirim sendirian dibalas kartu info video dan tombol resolusi; file tanpa keterangan dibalas tombol yang cocok, bukan lagi AI yang bertanya mau diapakan. Video dikirim balik sebagai file yang bisa langsung diputar. "Tanya AI saja" selalu ada; pesan dan file dengan keterangan tetap langsung ke AI seperti biasa. Tombol hanya berlaku untuk pemilik dan tetap berfungsi setelah server restart (24 jam).
- **Perbaiki ZIP:** isinya diekstrak dan dipindai seperti biasa, lalu AI menjalankan tes, memperbaiki akar masalahnya, dan mengirim balik `<nama>-diperbaiki.zip` dengan ringkasan perubahan.
- `media_download` sekarang mengutamakan H.264 dan AAC, jadi MP4 hasil download bisa diputar di semua HP dan langsung di Telegram (sebelumnya resolusi kecil YouTube sering AV1).

## 2026-11-28: Video Editor untuk video kode, dan tim video dari rencana sampai editor

- **Video Editor tanpa koding untuk video HyperFrames, React (Remotion), dan HTML.** Buka dari tombol **Video kode** di Studio. Ia menemukan sendiri folder proyek di chat, lalu menampilkan bagian yang bisa diubah sebagai isian: teks, warna (pemilih warna), waktu mulai dan durasi, media, variabel CSS, dan isi JSON. Simpan dengan Ctrl+S; pratinjau HTML langsung diperbarui, dan tombol **Render** membuat MP4 lewat render hub. Struktur dan animasi tetap lewat **Buka di IDE** atau AI.
- **Pembacaan dan penulisan file dikerjakan engine C** (`sqengine blocks` dan `sqengine patch`), jadi backend tetap ringan. Simpanan memeriksa bahwa file belum diubah AI sejak dibuka; kalau sudah, bagian dimuat ulang dan isianmu yang belum tersimpan tetap ada.
- **`video_check` memutar videonya, bukan cuma membaca kodenya.** Untuk HyperFrames ia sekarang memakai `hyperframes check`: selain lint, ia melaporkan error saat berjalan, tata letak, kontras, dan masalah craft (baris yang tampil terlalu singkat untuk dibaca, teks terlalu kecil, frame pertama kosong), ditambah peringatan kalau root tidak punya `data-duration`. Tanpa browser ia kembali ke lint biasa. `video_render` melaporkan durasi MP4 yang sebenarnya (`duration_s`) dan memberi catatan kalau berbeda dari yang dideklarasikan. Ini ditemukan saat uji coba: video yang katanya 15 detik ternyata 13,3 detik dan penutupnya terpotong, tapi pemeriksanya bilang cocok.
- Jawaban tim tidak lagi menampilkan video yang sama dua kali.
- **Template tim baru: "Video lengkap: rencana, video, editor".** Perencana menulis rencana dan naskah final dulu, pembuat video membangun proyek yang bisa diedit tanpa koding lalu merendernya, pemeriksa mencocokkan video dengan naskah. Hasilnya diberi tombol **Edit di Video Editor** dan **Buka kode di IDE**. Template dan mode lama tidak berubah.

## 2026-11-28: satu pengatur render untuk semua video

- Aturan render yang dulu hanya dipakai mesin C Studio (`sqengine.c`) sekarang ada di `brain/utils/render_hub.py` dan dipakai semua render: Studio, `video_render` (HyperFrames dan Remotion), konversi `media_convert`, ekspor skill `animate`, dan perintah render yang dijalankan agent lewat terminal (ffmpeg, `hyperframes render`, `remotion render`).
- **Tidak memberatkan laptop:** render jalan di prioritas rendah (CPU dan disk), jumlah worker Chrome disesuaikan dengan inti CPU dan RAM kosong (paling banyak 4), dan hanya satu render berat yang jalan sekaligus di seluruh mesin (terminal, web, dan Telegram antre bergiliran).
- **GPU kalau ada:** encoder H.264 dipilih lewat uji encode sungguhan (NVENC, Quick Sync, VAAPI, VideoToolbox, AMF). Kalau encoder GPU gagal, render diulang di CPU, jadi video tetap jadi. Hasil uji diulang saat akses ke GPU berubah.
- Kalau GPU ada tapi tidak bisa dibuka user (Linux: belum masuk grup `render`), `python -m brain.utils.render_hub plan` dan hasil render menyebut cara memperbaikinya.
- Pengaturan: `RENDER_WORKERS`, `RENDER_THREADS`, `RENDER_MEM_MB`, `RENDER_GPU` (auto/off/nama), `RENDER_NICE=off`; nama lama `STUDIO_*` tetap berlaku.

## 2026-11-28: Telegram tersambung ke harness sejak start, upload sama di semua tempat, HTML jadi aplikasi

- **Telegram langsung tersambung.** Saat terminal (`python main.py`) atau web start dan bot serta Chat ID sudah diisi di Kredensial, alur "Harness lewat Telegram" dibuat sekali dan jadi chat default: pesan tanpa kata pemicu dikerjakan harness lengkap (alat, skill, file). Matikan atau nyalakan di halaman Tim agent; pilihanmu tidak diubah lagi saat start, dan alur lain tetap menerima pesan dengan kata pemicunya. Terminal dan web bisa jalan bersamaan: hanya satu yang membaca pesan bot. `TELEGRAM_CONNECTOR=off` mematikannya sama sekali.
- **Upload sama di web, terminal, dan Telegram.** File asli disimpan di folder chat (`uploads/`). Di terminal pakai `/upload <path>`; di Telegram kirim dokumen, foto, audio, atau video (maksimal 20 MB, hanya dari pemilik).
- **ZIP diperiksa sebelum diekstrak** (zip-slip, symlink, zip bomb), lalu setiap file dipindai: program biner, perintah berbahaya, prompt injection, karakter tersembunyi, key yang bocor. ZIP berisi `SKILL.md` yang bersih langsung dipasang sebagai skill (di folder data pengguna) dan bisa dipakai mulai pesan berikutnya; temuan berbahaya membuatnya tidak dipasang.
- **HTML jadi aplikasi.** File HTML yang dibagikan agent dibuka sebagai aplikasi: di Telegram berupa kartu dengan tombol **Buka aplikasi** (Mini App di dalam Telegram) plus filenya, di web ada tautan "Buka aplikasi", di terminal muncul link lokal. Aplikasinya salinan dengan sandbox, jadi script di dalamnya tidak bisa membaca cookie atau API SquidWings.
- Perbaikan: halaman hasil Telegram (`/v/...`) sempat ikut diminta PIN akses lewat tunnel; sekarang tidak, karena dilindungi token acak.

## 2026-11-28: panel Terminal tidak muncul sendiri

- Panel Terminal di web sekarang hanya terbuka kalau kamu membukanya (tombol Terminal, Ctrl+`, atau menu perintah). Saat agent menjalankan sesuatu di Terminal, tombolnya cukup diberi titik. Perintah `sudo`, yang mungkin butuh password, memunculkan satu pemberitahuan singkat.

## 2026-11-28: update otomatis lagi, repo dan skill selalu sinkron

- Repo kembali menarik commit baru dari GitHub sendiri saat start dan setiap 12 jam (`AUTO_UPDATE`, bawaan `apply`; `notify` kalau hanya mau diberi tahu, `false` untuk mati). Paket yang berubah ikut terpasang, tetap mengikuti `requirements.lock`.
- Skill GitHub juga mengikuti upstream setiap hari tanpa perlu disetujui. Pin commit tetap mencatat versi yang dipakai, dan setiap perpindahan (dari, ke, file yang berubah) tercatat di `python main.py skills history` untuk audit dan rollback. `SKILL_SOURCES_AUTO_APPROVE=0` mengembalikan mode tahan-dulu.

## 2026-11-28: pengerasan keamanan dan efisiensi setelah review

- **Akses jarak jauh butuh PIN.** Siapa pun yang membuka lewat tunnel atau jaringan harus masuk di `/access` dengan PIN akses, termasuk untuk socket chat. PIN dibuat otomatis dan tampil sekali di konsol saat tunnel dibuka, disimpan sebagai hash, dan cookie-nya batal saat PIN diganti (`PUT /api/access/pin` dari komputer ini). Dari komputer ini tetap tanpa login. Router dan kredensial dari luar juga butuh PIN router.
- **Penjaga perintah membaca isi perintah, bukan pola teks.** `rm -r -f /`, `rm -rf ~`, kode Python yang menghapus home, mengirim kunci SSH, `base64 -d | sh`, `bash <(curl …)`, dan shell root (`sudo -i`) ditolak. `sudo` untuk satu perintah, installer resmi (nvm, bun, composer), dan kerja biasa di folder proyek tetap jalan. `terminal_run` sekarang dijaga sama seperti `execute_command`, dan kalau penjaga gagal dimuat, yang boleh jalan hanya tool baca.
- **Konten dari luar tidak bisa memerintah.** Hasil web, scrape, dan unduhan ditandai tidak tepercaya. Setelah itu, perintah `sudo`, installer dari internet, atau `git push` menunggu jawaban "ya" dari pengguna sendiri.
- **Supply chain.** Skill GitHub dipin ke satu commit. Update upstream menunggu di `python main.py skills pending` sampai `skills approve`. Repo hanya memberi tahu ada commit baru (`python main.py update` untuk menerapkan, atau `AUTO_UPDATE=apply`), dan paket dipasang mengikuti `requirements.lock`.
- **Batas biaya, bukan batas kemampuan.** Satu hasil tool dipotong di 120 ribu karakter (awal dan akhir, sisanya bisa dibaca per bagian), dan satu giliran punya anggaran token (`AGENT_TURN_TOKEN_BUDGET`, bawaan 3 juta; bilang "lanjut" untuk meneruskan). Panduan di atas 12 ribu karakter dikirim sebagai daftar isi dan dibuka per bagian dengan `load_skill(..., section=...)`.
- **Data di luar folder repo.** Chat, memori, vault, kredensial, key router, dan data trading pindah ke `~/.local/share/squidwings` (Windows: `%LOCALAPPDATA%`), dengan link di tempat lama, jadi `git clean` atau clone ulang tidak menghapusnya.
- **Satu sumber aturan.** Aturan ditulis sekali di `.claude/rules/`. Prompt harness (`_rules.txt`), skill `bar-kualitas`, `AGENTS.md`, dan `~/.codex/AGENTS.md` dibangun dari sana oleh `scripts/sync_agent_config.py`.

## 2026-11-28: rencana dulu, naskah dulu, bar kualitas enam aspek, dan folder `.claude` + `.codex`

- **Rencana menyeluruh sebelum eksekusi.** Prompt dasar dan protokol harness sekarang meminta model memetakan kondisi dulu, lalu menulis rencana dari segala segi (tujuan, pemakai, desain, enam aspek kualitas, risiko, langkah, verifikasi, cara mundur), baru dieksekusi.
- **Video: naskah final dulu.** Teks di layar dan narasi dibangun dari satu `naskah.md`, jadi tidak pernah beda. Ada di skill `video-audio` dan `voice-over` (bagian 0, plus pelajaran dari video sebelumnya), dan di playbook vault yang otomatis muncul untuk request video serupa.
- **Bar kualitas enam aspek.** Skill baru `bar-kualitas` ikut setiap kali membangun web, backend, fitur, Laravel, atau memperbaiki bug: keamanan, kualitas kode, keandalan, performa, maintainability, dan usability, masing-masing dilaporkan PASS atau FAIL dengan bukti. Prompt kode juga mewajibkan keenamnya.
- **`.claude/` dan `.codex/` di repo.** Aturan ditulis sekali di `.claude/rules/` dan diimpor `CLAUDE.md`. Isinya: pengaturan bersama Claude Code (izin untuk perintah cek, blokir baca `.env`, kredensial, dan key router), skill `super-plan`, `quality-gate`, `video-script`, dan subagent `quality-reviewer`. Untuk Codex: `.codex/config.toml`, plus `AGENTS.md` dan `.codex/skills/` yang dibangun oleh `scripts/sync_agent_config.py`. Tes gagal kalau salinan Codex tertinggal.

## 2026-11-27: routing Gemini TTS lintas key dan model

- Kredensial > Gemini API key sekarang bisa diisi beberapa key, dipisah koma atau baris baru.
- Gemini TTS memilih pasangan (key, model) yang masih segar. Batas per menit langsung pindah ke key lain di model yang sama; kalau semua key sedang kena, jedanya ditunggu di model yang sama supaya satu trek tetap satu warna suara.
- Batas harian mengistirahatkan key itu untuk model tersebut. Setelah semua key habis di satu model, suara pindah ke model berikutnya: `gemini-3.8-flash-tts`, `gemini-3.8-flash-lite-tts`, `gemini-3.1-flash-tts-preview`, lalu `gemini-2.5-flash-preview-tts`. Key yang ditolak diistirahatkan 30 menit. Key tidak pernah disimpan di status routing, hanya sidik jarinya.
- Skill voice-over menjelaskan routing ini dan mengingatkan bahwa arahan gaya harus di `## Director's notes`, bukan di teks yang dibacakan.

## 2026-11-27: harness lebih tahan kasus pinggir

- Koneksi SQLite (simpan hasil tim, tabel data baru) sekarang ditutup setelah dipakai; sebelumnya hanya di-commit dan file-nya tetap terbuka.
- Sumber skill GitHub: skill dari file selain SKILL.md masuk ke daftar aktif atau simpanan sesuai manifest; `sources.json` yang rusak (bukan objek JSON) tidak lagi membuat pemuatan skill gagal.
- Tunnel: membaca alasan gagal tidak lagi error kalau log tunnel belum ada.
- Add-on trading: status run yang rusak, run yang sudah berhenti, dan stop yang kosong ditangani tanpa error.
- Pemeriksaan kode bersih seluruhnya: ruff, mypy (250 file), dan 2058 tes.

## 2026-11-27: voice-over yang memeriksa dirinya sendiri

- `voice_track` mendengar ulang trek yang sudah jadi (whisper lokal). Baris yang tidak terdengar, terdengar lain, atau katanya kepotong ke baris tetangga diucapkan ulang sendiri satu kali, lalu trek disusun lagi. Hasilnya `ok_audio`, `check`, dan `repaired`.
- Kata yang sudah cocok dengan naskah tidak lagi pindah ke baris berikutnya hanya karena jeda napas sebelumnya lebih panjang (kasus "lunas. Beres.").
- Naskah diperiksa sebelum kuota dipakai: rentang terbalik, tumpang tindih, lewat panjang video, atau terlalu banyak kata untuk rentangnya.
- Baris yang tetap kepanjangan tidak lagi menimpa baris berikutnya; baris berikutnya mundur sedikit dan dilaporkan di `shifted`. Volume antarbaris disamakan.
- Gemini TTS mencoba lagi saat server sibuk (5xx), koneksi putus, jawaban tanpa audio, atau audio yang terpotong jauh dari teksnya.
- `video_add_voice` menolak menimpa video aslinya dan memberi tahu kalau suara masih bicara setelah videonya habis. `mode="recut"` tanpa rekaman utuh menjelaskan apa yang kurang, bukan error mentah.

## 2026-11-27: voice-over video dengan Gemini TTS, tepat di detik adegannya

- **Gemini TTS** sebagai engine suara (`voice_speak` engine `gemini`, suara seperti `Kira`, `Kore`, `Puck`). Suaranya mengikuti arahan gaya, jeda, dan nada, seperti di AI Studio. Key diisi di Kredensial > Gemini API key (atau `GEMINI_API_KEY`). Batas paket gratis (3 permintaan per menit, 10 per hari) ditangani: tunggu otomatis untuk batas per menit, dan pesan jelas saat kuota harian habis.
- **`voice_track`**: naskah bertimestamp (`mic.txt`, atau format "## Transcript" dari AI Studio) menjadi satu trek suara yang tiap barisnya jatuh di detik adegannya. Baris yang terlalu panjang dipercepat sedikit (maks 1,3x). Hasilnya juga berisi caption `.srt` dan `.words.json`. Tanda baca suara seperti (↑) (↓) (...) (//), `*tekanan*`, `[senyum]`, `Gaya suara :`, dan `"Nama" dibaca: ...` dibaca sebagai arahan, tidak ikut diucapkan.
- **Sekali ambil**: dengan Gemini, seluruh naskah diucapkan dalam 1 permintaan (nada menyambung, hemat kuota), lalu dipotong per baris dengan whisper lokal dan pencarian jeda di audio. Rekaman utuhnya disimpan (`voice.take.wav`), jadi `mode="recut"` bisa memotong ulang tanpa memakai kuota.
- **`video_add_voice`**: video yang sudah dirender langsung diberi suara tanpa render ulang; musik bawaannya mengecil saat ada suara.
- **Skill baru `voice-over`**: format naskah, pilihan engine, cara memasukkan suara ke Remotion, HyperFrames, atau Studio, dan cara mengecek hasilnya. Video promosi dan explainer sekarang selalu diberi suara, dan `video_check` mengingatkan bila proyek punya naskah tapi belum punya trek suara.

## 2026-11-26 (malam): pembaruan otomatis tiap 12 jam, dan semua jalur mencatat perubahan file

- **Pembaruan otomatis tiap 12 jam selama terminal atau web menyala, hanya saat online.** Repo SquidWings (dari tiap 30 menit), skill dari GitHub (dari tiap 24 jam), dan alat lokal seperti Agent Reach, graphify, aislop, dan yt-dlp (dulu hanya sekali saat start, sekarang berulang dan ikut jalan di chat terminal). Saat offline tidak ada yang dicoba, start tidak menunggu fetch, dan pembaruan berjalan begitu jaringan kembali. Satu pengaturan untuk semuanya: `UPDATE_EVERY_HOURS` (bawaan 12).
- **Perubahan file dari chat terminal dan run alur juga tercatat**, bukan hanya dari chat web: IDE dan "Perubahan AI" menampilkan dan bisa mengurungkan semuanya, termasuk pekerjaan dari Telegram. Chat terminal menulis ringkasannya di bawah jawaban.

## 2026-11-26 (malam): Agent Reach di harness

- **Agent Reach** ([Panniantong/Agent-Reach](https://github.com/Panniantong/Agent-Reach)) terpasang sebagai alat harness. AI bisa membaca subtitle dan transkrip YouTube, thread Reddit beserta komentarnya, X/Twitter, issue dan PR GitHub, Bilibili, V2EX, lowongan LinkedIn, kurs Xueqiu, dan platform lain yang sulit dibaca pencarian biasa. Tool barunya: `reach_read`, `reach`, `reach_status`, `reach_manage`. Semuanya hanya membaca, tidak pernah posting, dan tidak pernah login atas namamu.
- `web_read` otomatis memakai Agent Reach untuk link YouTube, Reddit, X, Bilibili, Instagram, Facebook, dan LinkedIn, serta sebagai cadangan ketika halaman GitHub atau V2EX gagal dibaca.
- **Diperbarui otomatis tiap hari** bersama graphify, aislop, dan yt-dlp (`agent-reach update` saat ada rilis baru di GitHub).
- Penyesuaiannya ada di harness (`brain/utils/agent_reach.py`), bukan di skill upstream. Skill bawaan Agent Reach dicabut dari folder skill AI lain (Claude Code, Gemini, dan sebagainya); skill untuk Claude Code tetap dipilih lewat `skills/sources.json`.
- Perintah terminal: `python main.py reach install | update | status | add <platform> | remove <platform> | read <link>`. Login ke platform dilakukan sendiri dengan `agent-reach login <platform>` di Terminal. Matikan dengan `AGENT_REACH=off`.

## 2026-11-26 (malam): AI berpikir lebih luas di semua bidang

- **Berpikir lebih luas di setiap giliran yang punya ruang pilihan**: desain, kode, matematika, tulisan, strategi, dan data. AI mendapat daftar jawaban autopilot yang biasa dibuat semua model (hero di tengah dengan gradasi, loop bersarang O(n²), langsung pakai rumus pertama, "Di era digital ini") sebagai patokan yang harus dikalahkan. AI juga mendapat tiga sumbu variasi, tiga lensa sudut pandang yang belum dipakai belakangan di chat mana pun, dan cara membuktikan hasilnya: kode dijalankan, soal matematika diselesaikan dengan cara kedua, halaman dicek terhadap arah desainnya. Permintaan seperti "yang beda" atau "jangan sama" meminta perubahan di paling sedikit dua sumbu.
- Tool baru **`think_wider`** untuk brainstorming atau saat hasil pertama terasa biasa: lebih banyak lensa, semua sumbu, dan aturan memilih satu yang terkuat lalu membangunnya.
- Think prompt untuk kode, matematika, gambar, dan penalaran sekarang meminta membandingkan beberapa cara sebelum memilih.
- Katalognya `input/think/lenses.yaml` (bisa ditambah tanpa restart). `THINK_WIDER=off` mematikannya. Desain dan tulisan memakai temperatur sedikit lebih tinggi; kode dan matematika tetap presisi.

## 2026-11-26 (malam): desain tidak lagi itu-itu saja

- **Aplikasi punya gaya aplikasi.** `style_pick` mengenali aplikasi, dashboard, panel admin, dan sistem sekolah atau toko (`medium="app"`, juga otomatis dari subjeknya). Hasilnya 14 tata letak aplikasi sungguhan, misalnya rail dan workspace, daftar dan detail, tabel dulu, langkah dengan ringkasan, roster foto, form dan pratinjau cetak, satu tugas fokus. Tata letaknya dipilih menurut kegunaan layar (pendaftaran, kamera absensi, stok, jadwal), bukan landing page. Font poster dan tulisan tangan tidak dipakai untuk layar aplikasi.
- **Arah desain membawa kerangka.** Tiap tata letak aplikasi menyertakan `skeleton` (grid CSS layarnya), dan setiap arah web atau aplikasi menyebut struktur bawaan yang harus diganti: hero di tengah, tiga kartu, pita selang-seling, CTA.
- **Hasil dicek setelah giliran.** Kalau halaman yang baru ditulis tidak memakai font atau warna dari arah yang dipilih, atau masih memakai ciri template bawaan (gradasi Tailwind indigo atau ungu, kerangka `max-w-7xl` yang diulang, Inter, kaca buram), verifier meminta AI memperbaikinya di giliran yang sama.
- Permintaan membuat aplikasi, dashboard, atau tampilan apa pun sekarang langsung membawa `style_pick` dan `design_explore`.

## 2026-11-26 (malam): Telegram tidak lagi membuat folder per pesan, harness lewat Telegram, ulangi, garis bisa digeser

- **Satu folder per alur.** Setiap run alur sekarang bekerja di folder alur itu (`[team] <nama alur>`), bukan folder baru per pesan. File dari pesan sebelumnya tetap ada, jadi AI di Telegram bisa melanjutkan pekerjaannya. Di Pemicu ada pilihan **Folder kerja**: folder alur ini (bawaan), folder baru tiap run (untuk alur yang membangun proyek terpisah), atau folder chat web yang sudah ada, supaya Telegram dan web memakai folder yang sama.
- **Satu pesan, satu alur.** Pesan dari kamu tanpa kata pemicu hanya dijawab satu alur Telegram: yang terakhir disimpan. Alur dengan kata pemicu (misalnya `/atur`) tetap menangkap pesannya sendiri. Di Pemicu tampil daftar alur Telegram aktif lain yang juga menangkap semua pesan, dengan tombol Matikan.
- **Node agent "Harness penuh".** Agent memakai harness yang sama dengan chat: semua alat dan skill, tanpa batas langkah, model boleh Auto, dan seluruh percakapan diingat (tersimpan sebagai chat, bisa dilanjutkan di web dengan tag tg). Template baru **Harness lewat Telegram (seperti chat lokal)**.
- **File dikirim ke Telegram.** File yang dibagikan AI (`share_file`) selama run dikirim ke chat Telegram sebagai file: gambar sebagai foto, video dan audio diputar langsung, lainnya sebagai dokumen (batas bot 50 MB). Tiap file dikirim sekali.
- **Ulangi dari node sebelumnya.** Jalur IF atau Switch bisa mengirim pekerjaan kembali ke node sebelumnya, misalnya "bila hasil belum lolos, agent penulis mengerjakan ulang", dengan batas 1 sampai 20 kali. Node yang diulang mendapat isi yang dicek dan alasan dari AI kenapa belum lolos. Buat dengan menarik garis dari jalur itu ke node sebelumnya, atau lewat bagian Ulangi di panel node. Garisnya putus-putus dengan label jumlah ulangannya.
- **Garis bisa digeser.** Seret garis ke node lain untuk memindah ujungnya; klik untuk memilih, lalu sisipkan node atau putus.
- **Node Database bisa memakai sumber dari Tabel data** (file, Google Sheets, PostgreSQL, MySQL, MongoDB, tabel bawaan), dengan tombol **+ Sumber** di node itu. Sumber yang baru dibuat langsung dipakai node itu, dan tabel log dibuat otomatis bila belum ada.

## 2026-11-26 (malam): add-on IDE, perubahan file AI tercatat, tampilan chat

- **Add-on baru: IDE** (`python main.py addon install ide`, menu IDE atau Alt+6). Semua folder chat dan proyek buatan AI dalam satu tempat: pohon file, editor CodeMirror dengan warna sintaks untuk puluhan bahasa, cari di semua file, buka cepat (Ctrl+P), pratinjau halaman HTML, Markdown, dan server pengembangan yang sedang jalan, unduh .zip, serta file baru, folder, ganti nama, dan hapus ke sampah proyek.
- **Setiap perubahan AI tercatat per giliran**, siapa pun alat yang menulisnya (tool file, perintah shell, build). Di IDE ada tab Perubahan AI: diff per file, kembalikan satu file atau satu giliran, dan "Minta AI jelaskan". Edit tangan di antara giliran tidak dianggap perubahan AI.
- **IDE mengikuti AI langsung**: file yang terbuka ikut diperbarui saat AI mengubahnya. Kalau kamu sedang mengedit file yang sama, kamu memilih versi mana yang dipakai, jadi tidak ada yang tertimpa diam-diam.
- **Tanya AI dari IDE** (Ctrl+I): pertanyaan tentang file atau bagian yang dipilih dikirim ke chat proyek itu, dengan tombol cepat Jelaskan, Cari bug dan perbaiki, Rapikan, dan Tulis tes.
- **Chat: kartu "file diubah AI"** di bawah setiap jawaban yang mengubah file, dengan +/− baris per file, tombol Buka di IDE (langsung ke diff-nya), dan Urungkan perubahan. Kartunya muncul lagi saat chat lama dibuka.
- **Chat: blok kode** menunjukkan jumlah baris, punya tombol Bungkus untuk baris panjang, dan blok di atas 30 baris diringkas dengan tombol Tampilkan semua.
- **Chat: file yang dibagikan AI** tampil sebagai kartu (jenis, nama, Unduh, buka di IDE), berjajar rapi, bukan deretan tautan.

## 2026-11-26 (malam): template Harness lengkap

- **Template "Harness lengkap lewat Telegram (semua node)"**: satu alur yang memakai kesepuluh jenis node. `/catat` dirapikan AI jadi catatan berlabel lalu disimpan ke Tabel data, `/lihat` menampilkan 10 catatan terakhir beserta arti labelnya lewat relasi, `/kurs` membaca kurs dari API publik (node HTTP), `/fokus` mulai sesi fokus 25 menit dan mengabari saat habis. Pesan lain dinilai AI: kerja berat direncanakan, dikerjakan dengan semua alat, lalu diperiksa; selain itu dijawab Asisten. Semua jawaban lewat satu Merge ke Telegram dan tercatat di database. Tabel `catatan`, `label`, dan relasinya dibuat otomatis saat template dipakai.
- Jeda di alur Telegram tidak lagi mengunci chat: selama alur menunggu (misalnya 25 menit fokus), pesan berikutnya tetap dijawab.
- Agent sebelum Merge yang menuju Telegram sekarang dianggap langkah terakhir, jadi ia menjawab seperti di chat.
- Node Tabel data bisa memilih relasi lewat namanya, dan JSON di dalam blok ```json dari AI tetap terbaca oleh `{{json.kolom}}`.

## 2026-11-26 (malam): Telegram jadi chat biasa, bukan cuma bot toko

- **Chatmu ke bot selalu dilayani sebagai pemilik.** Pesan dari chat di Kredensial tidak lagi diperlakukan sebagai pelanggan, juga saat menulis ke alur publik: agent memakai semua alat dan data, tanpa batas pesan per menit atau per hari, dan tanpa aturan untuk orang asing.
- **Ingat obrolan.** Alur Telegram "Hanya saya" sekarang juga mengingat giliran terakhir tiap chat (bawaan 6, isi 0 untuk perintah yang berdiri sendiri), jadi "kalau besok?" nyambung dengan pertanyaan sebelumnya.
- **Pesan berikutnya antre, tidak ditolak.** Pesan yang datang saat jawaban sebelumnya belum selesai menunggu gilirannya, bukan dibalas "masih berjalan". Kalau alur gagal, alasannya dikirim ke chatmu.
- **Agent yang membalas tahu ia sedang chat** denganmu: jawaban mengikuti percakapan, panjangnya secukupnya, Markdown dirapikan untuk Telegram. Alur tanpa node Telegram tetap membalas dengan hasil akhirnya.
- Template baru **Ngobrol lewat Telegram**: Pemicu Telegram, satu Asisten dengan semua alat, lalu balas di chat yang sama.
- Pilihan penerima sekarang "Hanya saya" dan "Siapa saja (publik)"; penanda untuk agent jadi netral ([PENGIRIM], [PESAN BARU]), tidak lagi menganggap setiap pengirim pelanggan toko.

## 2026-11-26 (sore): pesan Telegram rapi, jendela web di Telegram, run langsung terlihat di web

- **Run dari Telegram dan jadwal tampil di web.** Editor yang sedang membuka sebuah alur sekarang ikut menampilkan setiap run alur itu, apa pun pemicunya: node menyala satu per satu, hasilnya muncul, dan baris status menyebut asalnya ("dari Telegram (nama pengirim)", "dari jadwal"). Sebelumnya kanvas hanya bergerak untuk run yang dimulai dari tombol Jalankan alur, jadi pesan Telegram terlihat seperti tidak berefek padahal sudah dijalankan dan dibalas.
- **Pesan Telegram yang rapi.** Mode "Rapi otomatis" (bawaan) mengubah Markdown jadi huruf tebal, miring, daftar berpoin, kutipan, dan kode. Tabel dibuat muat di layar HP. Data JSON, misalnya hasil Tabel data, jadi daftar singkat dengan angka yang mudah dibaca (75.000). Kalau Telegram menolak format, pesan dikirim ulang sebagai teks biasa, jadi tidak ada yang hilang. Mode "Teks biasa" tetap ada.
- **Isi pesan sendiri**: node Telegram punya kotak Isi pesan dengan `{{input}}`, `{{json.kolom}}`, `{{date}}` dan lainnya, plus pratinjau berbentuk gelembung chat di editor tanpa mengirim apa pun. Bisa juga dikirim tanpa bunyi notifikasi.
- **Tombol dan jendela web.** Tombol "Buka jendela web" membuka isi lengkap sebagai halaman di dalam Telegram: tabel untuk data, teks rapi untuk jawaban, mengikuti tema terang atau gelap Telegram. Tombol "Tautan" membuka alamat apa pun (boleh pakai `{{json.kode}}`). Pesan yang terlalu panjang otomatis dikirim sebagai ringkasan dengan tombol "Buka lengkap".
- **Alamat publik untuk jendela web**: isi "Alamat web publik" di Kredensial > Telegram bila punya domain sendiri. Kalau kosong, dipakai tunnel web server (`--tunnel`), atau dibuat otomatis lewat Cloudflare Tunnel milik server kecil yang hanya berisi halaman hasil, jadi aplikasi lainnya tidak ikut terbuka ke internet. Halaman memakai tautan acak dan dihapus setelah 60 hari.

## 2026-11-26: Tim agent dirombak seperti n8n

- **Yang tersambung itulah yang jalan.** Tidak ada lagi Lead dan Reviewer tersembunyi atau garis putus-putus otomatis. Pemicu menjalankan node yang ditarik garis darinya, tiap node menerima isi dari garis yang masuk, dan node yang tidak tersambung tidak dijalankan (tampil pudar di kanvas). Hasil akhir adalah output langkah terakhir.
- **Alur lama tetap jalan.** Alur yang dibuat dengan model Lead/Reviewer berjalan seperti biasa sampai dibuka dan disimpan lagi. Saat dibuka, sambungannya ditampilkan sebagai garis biasa: Lead menerima hasil semua agent, Reviewer menjadi agent sesudahnya yang memperbaiki jawaban sendiri.
- **Halaman depan alur kerja**: daftar alur dengan pencarian, saklar Aktif (jadwal dan pemicu Telegram bisa diistirahatkan tanpa kehilangan pengaturan), duplikat, ekspor dan impor JSON, hapus, plus kartu template. Tab Tabel data dan Kredensial pindah ke halaman ini.
- **Node Tabel data** (pengganti "simpan ke database" yang hanya menulis log): pilih sumber dan tabel dari daftar, atau buat tabel baru langsung dari node. Operasi Ambil, Tambah, Ubah, Upsert, Hapus dengan syarat (AND/OR), urutan, batas baris, dan pemetaan kolom. Nilai bisa memakai `{{json.kolom}}` dari input. Hasilnya JSON, jadi node berikutnya bisa membaca kolomnya. Isian yang tidak ada di input ditolak dengan pesan jelas, tidak ditulis mentah ke tabel.
- **Relasi antar tabel**: tandai kolom yang menunjuk ke tabel lain (misalnya `pesanan.kode_produk` ke `produk.kode`), juga lintas sumber. Node Tabel data bisa ikut mengambil baris yang berelasi (`{{json.produk.nama}}`), dan agent melihat relasinya lewat `db_schema`. Diatur dari tombol Relasi di tab Tabel data atau dari node.
- **Tabel data bawaan**: tabel baru tanpa perlu membuat file atau mengisi URL database, disimpan di SQLite milik aplikasi.
- **Tes langkah**: jalankan satu node saja dengan input yang terlihat di panel kiri, tanpa menjalankan seluruh alur. Panel input menampilkan kolom JSON yang bisa diklik untuk dimasukkan ke kotak yang sedang aktif. Output JSON tampil sebagai tabel atau JSON.
- **Kanvas**: node berbentuk kotak dengan nama di bawahnya, garis bisa diklik untuk menyisipkan node atau memutusnya, menghapus node di tengah menyambung ulang garisnya, urungkan dan ulangi (Ctrl+Z, Ctrl+Shift+Z), salin, tempel, duplikat (Ctrl+C, Ctrl+V, Ctrl+D), klik sekali memilih dan klik lagi membuka node. Tanda merah menunjukkan node yang belum lengkap, dan daftar "perlu diisi" di atas membawa langsung ke node itu. Posisi node disimpan di server, jadi sama di HP dan laptop.
- **Batas dihapus**: tidak ada lagi batas 12 node dan 6 agent per alur. Alur boleh tanpa agent, misalnya hanya Tabel data dan Telegram. Syarat IF sampai 20, jam harian sampai 48.
- Garis di kanvas sebelumnya tidak bisa diklik karena tertutup lapisan node; sudah diperbaiki.

## 2026-11-26: video hasil ekspor bisa ditonton, unduh otomatis

- **Perbaikan**: video, audio dan gambar yang dibagikan di chat (termasuk hasil ekspor Studio) gagal diputar saat dibuka di tab sendiri. Header `sandbox` membuat Chrome menolak pemutarnya memuat file itu sendiri. Media sekarang dikirim dengan kebijakan ketat tanpa `sandbox`; file lain (HTML dan sebagainya) tetap `sandbox` dan diunduh.
- **Unduh otomatis**: ekspor yang dimulai dari Studio langsung mengunduh MP4-nya begitu selesai. Dialog ekspor juga memberi tautan Tonton dan Unduh. `?download=1` di tautan file mana pun memaksa unduh.

## 2026-11-26: keyframe sendiri, template gerak, filter

- **Atur keyframe sendiri**: bagian "Keyframe" di panel Properti menampilkan semua keyframe lapisan (waktu, nilai, gerak) dan bisa diedit langsung. Tombol Haluskan semua, Pelan awal-akhir, Linear.
- **Gerak "Halus"**: gerak mengalir melewati semua keyframe tanpa berhenti di setiap titik (kurva Catmull-Rom), sama di pratinjau dan ekspor.
- **Jalur gerak di kanvas**: lapisan yang bergerak menampilkan jalurnya dengan titik per keyframe posisi; titiknya bisa diseret.
- **Template gerak**: Muncul naik, Pop, Geser dari kiri, Jatuh memantul, Ketik / gambar garis, Zoom pelan, Melayang, Denyut, Goyang, Keluar pudar, Hapus semua gerak. Dihitung dari posisi dan waktu lapisan itu, lalu tetap bisa diatur keyframe demi keyframe.
- **Filter** dengan pratinjau kecil dari frame saat ini: Hangat, Dingin, Sinematik, Vintage, Senja, Cerah, Pastel, Pudar, Dramatis, Hitam putih, Noir. Bisa untuk seluruh video (dengan vinyet) atau per lapisan, dengan slider kekuatan; angkanya tetap bisa disetel sendiri. Properti warna baru: Pudar.

## 2026-11-25 (malam): jalankan tanpa venv

- `./run.sh` (Linux, macOS) dan `run.bat` (Windows) menjalankan SquidWings tanpa mengaktifkan venv. Tanpa argumen membuka web; `./run.sh chat`, `./run.sh addon list` dan perintah lain diteruskan ke `main.py`. Kalau `.venv` belum ada, setup dijalankan dulu.

## 2026-11-25 (malam): Studio tahap 2, efek dan editor yang lebih lengkap

- **Transisi** per lapisan, masuk dan keluar: pudar, geser (4 arah), zoom, blur, sapu (4 arah), lingkaran. Durasi dan gerak bisa diatur; batang di timeline menunjukkan panjang transisinya. Silang antar klip = pudar keluar ditumpuk pudar masuk.
- **Warna**: kecerahan, kontras, saturasi, rona, suhu warna. Semuanya bisa diberi keyframe.
- **Chroma key** (green screen) dengan kemiripan, kehalusan tepi, dan pembuang pantulan warna.
- **LUT .cube** (color grading 3D) dengan kekuatan 0 sampai 1. Unggah lewat tombol "Unggah .cube".
- **Mask** kotak atau elips dengan tepi lembut dan opsi balik, ikut bergerak bersama lapisannya.
- **Editor kurva easing**: pilih keyframe, seret dua titik kurva (cubic-bezier). Gerak baru: ambil ancang-ancang, memantul jatuh.
- **Track**: jalur di timeline untuk beberapa klip sekaligus, bisa disembunyikan, dikunci, atau dibisukan bersama. Batang yang digeser menempel ke tepi klip lain di track yang sama dan ke playhead (Alt untuk lepas).
- **Proxy media**: klip video besar (lebih dari 960 px atau 40 MB) otomatis dibuatkan salinan kecil saat diunggah, supaya editor lancar di HP. Tombol Proxy di bawah pratinjau. Ekspor tetap memakai file asli.
- **Sinkron push**: editor tidak lagi polling tiap 2,5 detik. Satu aliran Server-Sent Events (`/api/studio/{sesi}/events`) mengirim simpanan AI, progres render, dan progres proxy begitu terjadi. Setelah HP bangun, browser menyambung lagi sendiri.
- Semua efek dihitung dengan rumus yang sama di pratinjau (`render.js`) dan engine C (`sqengine.c`). Tes membandingkan keduanya lewat node: warna selisih maksimal 2 dari 255, posisi kurang dari 0,6 piksel. Build Windows (dijalankan lewat Wine) menghasilkan piksel yang sama persis dengan Linux.
- Agent tahu format barunya (skill `studio`, protokol Studio, ringkasan efek per lapisan di konteks).

## 2026-11-25 (sore): Studio video dengan engine C

- **Render di server dengan engine C** (`addons/studio/engine/sqengine.c`): rasterizer anti-alias sendiri, teks, path SVG, stroke, blur, gambar, klip video, mixer audio. Aturannya sama dengan pratinjau editor. Ekspor tidak lagi di browser: HP boleh tidur, render tetap jalan, editor yang dibuka lagi menampilkan progresnya; bisa dibatalkan.
- **Kontrol sumber daya**: `STUDIO_THREADS` (thread), `STUDIO_MEM_MB` (batas memori, thread dikurangi supaya muat), `STUDIO_NICE` (prioritas rendah), `STUDIO_GPU` (auto/off/nama encoder). GPU dipilih lewat tes encode sungguhan: NVENC, Quick Sync, VAAPI, VideoToolbox, AMF; gagal di tengah jalan pindah ke CPU.
- **Lintas OS tanpa repot**: engine dikompilasi saat `addon install studio` dengan cc/gcc/clang/MSVC atau `ziglang` dari pip (tanpa admin, juga Windows). Diuji: Linux, build Windows dijalankan lewat Wine, build macOS arm64/x86_64.
- **Caption otomatis** dari voice-over atau klip video (Whisper, waktu per kata): tool `studio_captions`.
- **Agent bisa melihat hasilnya** tanpa Chrome: `studio_still` memakai engine.
- **Potong di playhead** (tombol Potong, tombol S) di editor.
- Batas 300 lapisan / 600 keyframe / 2 MB dokumen dilonggarkan jadi batas pengaman saja.

## 2026-11-25: rombak struktur, otak/harness, model, web di HP

### Struktur folder
- Kode dibagi per segmen dan setiap folder punya `README.md`: `brain/` (otak + harness: `agent/`, `harness/`, `classifier/`, `memory/`, `model/`, `system_prompt/`, `config/`, `utils/`, `security/`), `input/`, `skills/`, `tools/`, `web/`, `addons/`, `scripts/`, `tests/`, `docs/`.
- Dulu terpisah: `agent/`, `core/` (config, utils, security), `model/`, `tool/`, `trading/`, `knowledge/`, `config/`, `utils/`, `security/`. Semua import sudah diganti.
- Data saat jalan pindah ke `data/` (log, `audit.jsonl`, laporan, arsip). File lama di root dipindah otomatis saat start (`brain/config/paths.py`); nama yang bentrok diberi nomor, tidak ditimpa.
- `cli.py` dihapus (cukup `main.py`), `tunnel.sh` ke `scripts/`, config pyright/pyrefly masuk `pyproject.toml`.
- `CLAUDE.md` di-publish: konteks proyek untuk siapa pun yang fork lalu membuka Claude Code.

### Add-on
- Trading dan Studio jadi add-on di `addons/`, **mati bawaan**. `python main.py addon list | install | enable | remove`. Tiap add-on punya `addon.json` (file, paket, program, langkah manual per OS) dan README.

### Skill
- Skill asli dari GitHub tidak diubah; penyesuaian kita di `skills/adapters/<nama>.md`. Baru: Ponytail (DietrichGebert/ponytail), Obsidian (kepano/obsidian-skills), graphify (safishamsi/graphify), Google Maps (googlemaps/agent-skills). Google Maps dan graphify tetap jalan walau repo belum ter-clone.
- Skill desain digilir antar chat (design-ui, ui-ux-pro-max, impeccable, accessibility) supaya tidak itu-itu saja.
- Skor trigger berbobot IDF, frasa tumpang tindih dihitung sekali, pencarian skill dan `find_tools` pakai BM25 (`brain/harness/relevance.py`).
- `skills/__init__.py` dipecah: `loader.py`, `selection.py`, `design.py`, `runtime.py`. File skill yang diedit langsung berlaku tanpa restart.

### Model
- **Pilih sendiri:** model yang dipilih dikunci. Kalau error, alasannya ditampilkan (key, saldo, rate limit, model tidak ada, konteks, timeout, server) dan tidak diganti model lain (`brain/harness/model_errors.py`).
- **Auto:** autopilot hemat token (`brain/harness/autopilot.py`, `ROUTING_QUALITY=smart`): tier dari tingkat kesulitan, model termurah yang andal, naik satu tier setelah giliran gagal. Alasan pilihan tampil di chat dan terminal. `.env`: `ROUTING_QUALITY` dari `max` ke `smart`.

### Konteks dan cache
- Tanpa batas buatan: model yang tidak menyebut ukuran konteks dianggap 1 juta token (`DEFAULT_CONTEXT_WINDOW`), riwayat dan jumlah pesan tidak dipotong harness (`.env`: `HISTORY_MAX_TOKENS=0`), indeks skill memuat semua skill dengan yang paling relevan di atas.
- Cache terpusat `brain/utils/cache.py` (batas ukuran, kedaluwarsa, statistik `GET /api/cache`, bersih per chat). Hasil klasifikasi LLM di-cache supaya pesan yang sama tidak memanggil model dua kali. Prompt `.txt` yang diedit langsung berlaku.

### Web dan terminal
- **Web di HP:** jawaban tidak berhenti lagi saat layar mati atau pindah aplikasi. Jawaban jalan di server sampai selesai dan tersimpan; halaman menyambung lagi sendiri dan melanjutkan tampilan dari awal (`web/live_turns.py`). Hanya tombol stop yang menghentikan.
- Selector model: "Auto (hemat)" atau model terkunci (🔒). Alasan Auto tampil di langkah jawaban.
- Terminal: `/model auto`, `/model <id>`, `/cache [clear]`; baris rute menampilkan 🔒 atau alasan Auto.

### Lintas OS
- Satu bahasa (Python) untuk Windows, macOS, Linux: `brain/utils/platform_compat.py`, panel Terminal Windows lewat `pywinpty`, `python scripts/setup.py`.
