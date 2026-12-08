---
name: tulisan-ilmiah
description: Menulis makalah, artikel, skripsi, esai, atau tinjauan pustaka dengan referensi yang terbukti ada, argumen kuat, pembahasan mendalam, serta kebaruan dan kontribusi yang jelas.
tasks: school_task, reason, activity
scope: contextual
triggers: skripsi, tesis, disertasi, makalah, karya ilmiah, karya tulis ilmiah, artikel ilmiah, jurnal ilmiah, artikel jurnal, cari jurnal, carikan jurnal, cari referensi, referensi, daftar pustaka, sitasi, tinjauan pustaka, kajian pustaka, literature review, penelitian terdahulu, latar belakang penelitian, proposal penelitian, rumusan masalah, metode penelitian, kebaruan, novelty, research gap, celah penelitian, kontribusi penelitian, paper ilmiah, esai argumentatif, scientific paper, research paper
tools: reference_search, reference_check, web_research, web_read
---
# Tulisan ilmiah: cari dulu, baru tulis

Harness memeriksa setiap referensi ke indeks ilmiah. Dokumen dengan referensi salah ditolak, dan tugas bersumber yang ditulis tanpa pencarian dikembalikan. Kerjakan urut.

## 1. Cari

1. Pecah topik jadi 3 sampai 5 subtopik: konsep, penyebab, data Indonesia, metode, pandangan yang berlawanan.
2. `reference_search` untuk tiap subtopik, dalam bahasa Indonesia dan Inggris, 3 sampai 8 kata kunci. `year_from` untuk lima tahun terakhir; teori dasar boleh lama. `books=true` untuk buku.
3. `web_research` dan `web_read` untuk data terbaru, dan untuk hukum dari teks resmi (peraturan.go.id, JDIH). Kutip pasal apa adanya.
4. Baca abstraknya. Angka atau kutipan langsung hanya diambil setelah halamannya dibuka.

Hasil kosong: ganti kata kunci atau bahasa. Tetap kosong: katakan begitu, jangan mengarang.

## 2. Catat sebelum menulis

Satu baris per sumber: siapa, tahun, temuan, metode, dan dipakai untuk klaim mana. Klaim tanpa sumber ditandai sebagai pendapatmu, atau dibuang.

## 3. Argumen

Tiap paragraf inti memuat empat hal:

- **Klaim:** satu kalimat yang bisa dibantah.
- **Bukti:** temuan dari sumber, dengan sitasi.
- **Alasan:** kenapa bukti itu mendukung klaim. Bagian ini paling sering hilang.
- **Keberatan:** bantahan terkuat dan jawabannya, atau batas berlakunya klaim.

Hubungan bukan sebab-akibat. Temuan satu sekolah bukan temuan Indonesia.

## 4. Pembahasan

Jangan mengulang hasil. Jawab: kenapa hasilnya begini, sama atau beda dengan penelitian siapa dan kenapa, apa artinya bagi teori dan praktik, apa batasnya. Paling sedikit dua penelitian dibandingkan dengan menyebut namanya.

Dangkal: "Media sosial berpengaruh terhadap prestasi. Hal ini sesuai dengan penelitian terdahulu."

Cukup dalam: "Pengaruhnya negatif, sejalan dengan [Penulis A, tahun], tetapi berbeda dari [Penulis B, tahun] yang menemukan pengaruh positif. Perbedaannya bisa berasal dari ukuran yang dipakai: B menghitung pemakaian untuk belajar, sedangkan di sini semua jam pemakaian dihitung."

## 5. Kebaruan dan kontribusi (penelitian, skripsi, artikel)

- **Kebaruan:** sebut 2 sampai 4 penelitian terdekat, apa yang sudah mereka lakukan, apa yang belum, lalu apa yang dilakukan tulisan ini. Tulis "dari penelitian yang ditelusuri", bukan "belum pernah ada".
- **Kontribusi:** untuk teori, metode, atau praktik; siapa yang terbantu dan bagaimana.
- Data penelitian pengguna tidak boleh dikarang. Belum ada data: beri tempat kosong yang jelas, misalnya `[isi: jumlah responden]`.

## 6. Referensi

- Salin `apa` dari hasil `reference_search` apa adanya. Gaya lain (IEEE, Harvard) hanya mengubah susunan, bukan datanya.
- Setiap sitasi ada di daftar pustaka, dan setiap isi daftar pustaka disitasi.
- Referensi dari pengguna: periksa dengan `reference_check`, lalu laporkan yang bermasalah. Jangan menggantinya diam-diam.

Untuk file Word, ikuti `buat-dokumen`. Di jawaban, sebutkan jumlah sumber dan apa yang belum terbukti atau harus diisi sendiri.
