# brain/harness/

Lapisan yang membuat model murah terasa pintar dan menjaga prompt tetap hemat saat skill dan tool terus bertambah.

| File | Isi |
|---|---|
| `autopilot.py` | Mode Auto: tier dari tingkat kesulitan, filter (konteks, tool, vision, sehat), lalu biaya per jawaban sukses terendah. Eskalasi satu tier setelah giliran gagal, turun lagi setelah berhasil |
| `model_errors.py` | Menamai kegagalan model (auth, billing, rate_limit, not_found, context, timeout, connection, server, empty) dan menjelaskannya ke pengguna |
| (Rust) `rust/core/src/relevance.rs` | `TriggerWeights` (trigger yang jarang bobotnya besar, frasa panjang mengalahkan kata yang tumpang tindih) dan `Index` (BM25 dengan bobot per field). Sudah pindah ke Rust; dipanggil lewat `rust_core.core()` |
| `briefing.py` | Skill, partner desain bergilir, dan catatan vault yang masuk prompt, dalam anggaran karakter per tier |
| `tool_select.py` | Tool yang ditawarkan: yang disebut, yang dibutuhkan skill aktif, inti per jenis tugas, lalu toolbox yang cocok, dibatasi per tier |
| `tiers.py` | Tier model (lite, standard, frontier) dan batasnya: jumlah tool, putaran, anggaran skill dan briefing. Pola, batas, dan pembacaan `AGENT_MAX_ROUNDS`/`AGENT_TURN_TOKEN_BUDGET` di Rust (`rust/core/src/tiers.rs`); file ini tinggal tipe `Tier` dan `Scaffold` |
| `references.py` | Gerbang referensi: cari dulu baru tulis, setiap sumber di jawaban dan dokumen dicocokkan dengan yang dibaca atau indeks ilmiah (`tools/web_search/scholar.py`), pembahasan, kebaruan, dan kontribusi diperiksa. Membaca dan membandingkan teks: `rust/core/src/references.rs` |
| `verifier.py`, `guards.py` | Memeriksa hasil (termasuk arah desain, di Rust: `rust/core/src/design_check.rs`), memutus loop, memperbaiki argumen tool (teksnya dibaca Rust: `rust/core/src/repair.rs`; tool call yang ditulis di teks balasan: `toolcall.rs`) |
| `divergence.py` | Blok "think wider": jalan pintas yang harus dikalahkan, tiga sumbu, tiga lensa yang belum dipakai belakangan (`input/think/lenses.yaml`). Kerjanya di Rust (`rust/core/src/divergence.rs`, riwayat gaya di `style_history.rs`); file ini tinggal menunjuk file katalog dan riwayat |
| `advisor.py` | Model kedua untuk konsultasi (hanya Auto) |
| `playbooks.py` | Pelajaran dari chat lama yang relevan |
| `runtime.py` | Statistik dan batas satu giliran |
| `turn_notes.py` | Catatan yang berubah tiap giliran (jam, memori vault, chat lama, think wider, panduan skill, briefing, video Studio) dikirim di depan pesan user terbaru, bukan di pesan system |
| `recovery/` | Pulih sendiri: katalog 600+ kasus error (`cases/*.yaml`, satu baris per kasus), pencocok, dan aksi otomatis yang aman |

## Supaya tetap pintar saat skill dan tool ditumpuk

- **Indeks skill diurutkan menurut relevansi.** Yang aktif di chat dulu, lalu yang dipanggil permintaan, lalu hasil BM25. Semua skill tetap terdaftar (tanpa batas buatan); `SKILL_INDEX_MAX` > 0 memendekkan daftar kalau suatu saat perlu.
- **Trigger berbobot IDF.** Kata yang dimiliki banyak skill ("desain") bobotnya kecil, kata khusus ("gsap") besar. Skill khusus yang dibangunkan permintaan ini bobotnya dua kali lipat.
- **Tool tersembunyi.** 100+ tool toolbox tidak dikirim ke model sampai diminta; `find_tools` mencarinya dengan BM25.
- **Anggaran per tier.** Model lite mendapat tool dan panduan lebih sedikit dan lebih pendek.
- **Satu pemimpin per permintaan.** Panduan dengan `leads:` (sutradara, adegan-3d, warna, asisten-pribadi) memimpin kalau ia yang paling relevan: dikirim utuh dan paling depan, panduan krunya hanya sebagai daftar bagian, dan `briefing.py` menulis blok peran (pemimpin, kru, gerbang yang tetap wajib). Panduan `solo:` (teman-curhat) mundur kalau ada pekerjaan lain. Rinciannya di `skills/README.md`.

## Awalan prompt yang tetap (cache provider)

Cache prompt di provider mencocokkan dari byte pertama: tools, lalu pesan system, lalu riwayat. Satu byte yang berubah di depan membuat semua yang di belakangnya tidak kena cache.

- **Pesan system hanya berisi yang tetap untuk satu chat:** prompt dasar, think prompt, aturan always-on, protokol tier, dan protokol tool teks. Yang berubah tiap giliran masuk `turn_notes` dan diletakkan di depan pesan user terbaru, sesudah riwayat. Catatan ini tidak disimpan di chat.
- **Set tool tetap per chat** (`tool_select.steady`, kunci `(session, model)`): kalau tool giliran ini sudah ada di set sebelumnya, set yang sama dikirim lagi. Tool baru bergabung selama masih di bawah batas tier. Tool yang dimatikan langsung keluar.
- **Diukur, bukan ditebak:** `brain/model/connection/prompt_stats.py` mencatat tiap request per bagian (tools, system, riwayat, catatan, pesan user, kerja giliran) dan berapa bagian depannya sama dengan request sebelumnya di chat yang sama. Angkanya masuk `usage.db` (`est_input`, `reused`) dan `/api/prompt-stats` (`?session=<id>` untuk rincian satu chat). `PROMPT_STATS=off` mematikannya.

## Pulih sendiri (`recovery/`)

Setiap tool yang gagal (error atau `ok: false`, termasuk stdout perintah) dicocokkan dengan katalog di `recovery/cases/`. Satu file per bidang: model, network, filesystem, python, packages, git, media, database, telegram, harness, system, webdev, laravel, container. Kasus yang polanya paling panjang cocok menang, jadi kasus khusus (`No module named 'cv2'`) mengalahkan kasus umum.

| Aksi | Yang terjadi |
|---|---|
| `retry`, `wait` | Harness mengulang panggilan (jeda 1 lalu 3 detik, atau `retry-after` sampai 30 detik), paling banyak 2 kali |
| `mkdir` | Folder induk yang hilang dibuat, hanya di dalam folder kerja chat, lalu diulang |
| `worker` | Worker Go dinyalakan ulang, lalu diulang |
| `hint` | Agent menerima penyebab dan langkah perbaikannya (`[pulih:<id>] ...`) dan memperbaikinya sendiri |
| `ask` | Hanya pengguna yang bisa (key, pembayaran, password, izin): agent bertanya, tidak mengulang |
| `stop` | Tidak bisa diperbaiki di giliran ini: dilaporkan apa adanya |

Batas yang tidak bisa ditawar: perintah shell tidak pernah diulang harness (mungkin sudah mengubah sesuatu sebelum gagal). Tool yang mengubah sesuatu hanya diulang kalau kegagalannya menjamin belum ada yang terjadi (`safe: true`, misalnya koneksi ditolak). Model pilihan pengguna tidak diganti. Pengaman (`command_risk`, taint) tidak pernah diakali.

Menambah kasus: satu baris `{id, re, ex, act, fix}` di file bidangnya. `ex` adalah contoh error asli. Tes memastikan contoh itu dikenali sebagai kasusnya sendiri (`pytest tests/test_recovery.py`). Teks `fix` untuk aksi otomatis tidak boleh mengklaim "diulang otomatis", karena apa yang terjadi ditulis oleh kode. Status dan kasus terakhir ada di `/api/recovery`.

## Menambah logika

Kode baru di sini punya test di `tests/` (lihat `test_model_modes.py`, `test_skill_adapters.py`). Jangan menambah fallback ke model lain untuk model yang dipilih pengguna.
