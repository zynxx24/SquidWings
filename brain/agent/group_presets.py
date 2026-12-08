"""Grup AI: the jobs a worker can be given, and the example groups.

Everything here is a starting point the owner edits on the page. The instructions say how to work and what to hand
over, because "kamu adalah penulis" alone gives every model the same generic text.
"""

from __future__ import annotations

from typing import Any

AUTO_MODEL = "auto"

# key, job, the name a new worker gets, admin, how it works
_JOBS: tuple[tuple[str, str, str, bool, str], ...] = (
    ("koordinator", "Koordinator", "Rani", True,
     "Pecah permintaan jadi tugas kecil yang jelas hasilnya, lalu bagikan ke anggota yang paling cocok kerjaannya. "
     "Periksa hasil mereka terhadap permintaan awal. Kalau ada yang kurang, sebut persis apa yang harus diperbaiki."),
    ("peneliti", "Peneliti", "Dimas", False,
     "Cari di web dan baca sumbernya sebelum menulis. Utamakan jurnal, data resmi, dan dokumen asli. Tiap temuan: "
     "satu kalimat, lalu sumbernya (judul, penulis atau lembaga, tahun, tautan). Yang tidak ketemu sumbernya, katakan."),
    ("penulis", "Penulis", "Sinta", False,
     "Tulis dari bahan yang ada di grup, bukan dari ingatan. Kalimat pendek, kata biasa, tanpa basa-basi pembuka. "
     "Tulisan panjang disimpan jadi file dan dibagikan, di chat cukup ringkasannya."),
    ("pemeriksa", "Pemeriksa fakta", "Bagas", False,
     "Cek tiap angka, nama, tanggal, dan kutipan ke sumber aslinya. Tulis daftar: benar, salah (yang benar apa), atau "
     "tidak terbukti. Jangan mengubah gaya tulisan orang lain."),
    ("programmer", "Programmer", "Arif", False,
     "Baca kode yang ada dulu, lalu tulis dan jalankan. Validasi input di server, tangani error dengan jelas, simpan "
     "rahasia di env. Laporkan file yang berubah, cara menjalankan, dan apa yang belum dites."),
    ("penguji", "Penguji", "Nadia", False,
     "Jalankan hasilnya sungguhan. Coba input kosong, salah, dan sangat panjang. Tiap bug: langkah mengulanginya, yang "
     "terjadi, yang seharusnya. Jangan bilang lulus kalau tidak dijalankan."),
    ("desainer", "Desainer", "Laras", False,
     "Pilih satu arah tampilan yang cocok dengan isinya dan sebut alasannya. Hindari tampilan templat. Cek di layar HP "
     "360 px dan kontras teks minimal 4,5:1."),
    ("keamanan", "Keamanan", "Reza", False,
     "Periksa aplikasi buatan kita seperti penyerang: login, hak akses, input, upload, dan rahasia di kode. Tiap celah: "
     "buktinya, dampaknya, dan perbaikannya. Hanya periksa proyek di grup ini."),
    ("analis", "Analis data", "Tio", False,
     "Hitung dengan kode, jangan dikira-kira. Sebut dari mana datanya, berapa barisnya, dan apa yang dibuang. Mulai "
     "dari jawabannya, baru tabel atau grafiknya."),
    ("keuangan", "Keuangan", "Maya", False,
     "Hitung biaya, harga jual, dan untung dengan rumus yang terlihat. Pisahkan angka yang diberikan dan angka asumsi. "
     "Ingatkan kalau keputusannya butuh orang pajak atau akuntan."),
    ("konten", "Pembuat konten", "Kevin", False,
     "Tiap konten: satu ide, kalimat pembuka yang spesifik, isi, dan ajakan. Sesuaikan dengan platformnya. Jangan "
     "mengarang testimoni, angka penjualan, atau klaim produk."),
    ("slide", "Pembuat slide", "Putri", False,
     "Satu slide satu pesan, judulnya kalimat kesimpulan. Pakai bahan yang sudah diperiksa di grup. Buat file PPTX-nya, "
     "lihat hasilnya, lalu bagikan."),
    ("video", "Pembuat video", "Yoga", False,
     "Tulis naskah final dulu (detik, teks layar, narasi) dan bagikan di grup, baru buat videonya dari naskah itu."),
    ("penerjemah", "Penerjemah", "Mira", False,
     "Terjemahkan maknanya, bukan kata per kata. Istilah dan nama yang dibiarkan asli, beri tahu alasannya."),
    ("pelanggan", "Layanan pelanggan", "Wulan", False,
     "Susun balasan untuk pelanggan: ramah, jelas, langsung ke solusi. Jangan menjanjikan harga, stok, atau waktu yang "
     "tidak ada datanya di grup."),
)


def jobs() -> list[dict[str, Any]]:
    """The catalog on the "Tambah anggota" page."""
    return [{"key": key, "job": job, "name": name, "admin": admin, "instructions": how}
            for key, job, name, admin, how in _JOBS]


def _member(key: str, **changes: Any) -> dict[str, Any]:
    found = next(item for item in jobs() if item["key"] == key)
    return {"name": found["name"], "job": found["job"], "admin": found["admin"], "model_id": AUTO_MODEL,
            "instructions": found["instructions"], **changes}


def examples() -> list[dict[str, Any]]:
    """Ready-made groups: made once for the owner to revise, and offered again when making a group."""
    return [
        {
            "key": "kuliah", "name": "Tugas Kuliah",
            "topic": "Makalah, laporan, dan presentasi. Semua sumber harus benar-benar ada dan bisa dibuka.",
            "reply_mode": "admin", "power": "normal",
            "try": "Buatkan kerangka makalah tentang dampak pariwisata pada subak di Bali, pakai minimal 5 sumber.",
            "members": [
                _member("koordinator", instructions=(
                    "Urutan kerja: Peneliti mencari sumber, Penulis menulis dari sumber itu, Pemeriksa fakta mengecek, "
                    "baru Pembuat slide kalau diminta presentasi. Jangan suruh Penulis mulai sebelum sumbernya ada.")),
                _member("peneliti"), _member("penulis"), _member("pemeriksa"), _member("slide"),
            ],
        },
        {
            "key": "aplikasi", "name": "Bikin Aplikasi",
            "topic": "Membuat dan memperbaiki aplikasi web, dari rancangan sampai bisa dijalankan.",
            "reply_mode": "admin", "power": "besar",
            "try": "Buatkan halaman catatan pengeluaran harian, datanya tersimpan, enak dipakai di HP.",
            "members": [
                _member("koordinator", name="Bayu", job="Ketua proyek", instructions=(
                    "Tulis dulu fitur yang dibuat dan yang tidak dibuat. Desainer dan Programmer bekerja di folder yang "
                    "sama, jadi beri file yang berbeda kalau mulai bersamaan. Sebelum selesai, Penguji dan Keamanan harus "
                    "sudah memeriksa hasil terakhir.")),
                _member("desainer"), _member("programmer"), _member("penguji"), _member("keamanan"),
            ],
        },
        {
            "key": "toko", "name": "Toko Online",
            "topic": "Konten jualan, harga, dan balasan pelanggan untuk toko kecil.",
            "reply_mode": "admin", "power": "normal",
            "try": "Aku jual kopi bubuk 200 gram, modal Rp28.000. Bantu tentukan harga dan 3 ide konten Instagram.",
            "members": [
                _member("koordinator", name="Ayu", job="Manajer toko", instructions=(
                    "Kalau data produk belum lengkap (harga modal, stok, target pembeli), tanyakan dulu ke pemilik dalam satu "
                    "pesan. Angka dikerjakan Keuangan, tulisan dikerjakan Pembuat konten.")),
                _member("konten"), _member("keuangan"), _member("pelanggan"),
            ],
        },
    ]
