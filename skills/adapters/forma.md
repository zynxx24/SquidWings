---
skill: forma
upstream: guide
fallback: true
---
# Model 3D dengan Forma

Forma membuat model 3D dari skrip pendek (bahasa `Forma-Pipe`) dalam hitungan milidetik, tanpa GPU. Hasilnya model yang rapat (watertight): `.glb` untuk game, video, dan web, `.stl` atau `.3mf` untuk cetak 3D, `.obj`, `.step`, gambar teknik `.svg`, plus pratinjau PNG empat sisi.

## Langkah kerja

1. **Baca bahasanya sekali:** `model_3d_spec()` (sekitar 500 token). Untuk deform, kurva, UV, remesh, atau scene multi-part: `model_3d_spec(topic="deform")` (atau `curves`, `uv`, `remesh`, `scene`). Jangan menebak nama fungsi.
2. **Tulis satu skrip utuh**, lalu `model_3d(script=..., name="models/<nama>", formats=["glb"])`:
   - parameter di atas (`lebar = 1.2`), lalu part bernama, satu per baris;
   - bagian bantu diberi awalan `_` (`_lubang = cyl(...)`) supaya tidak ikut diekspor;
   - warna dan bahan: `mat("nama", color=(r,g,b), metallic=, roughness=)`;
   - Z ke atas, satuan meter. Untuk barang yang dicetak, baris pertama `units("mm")` dan `formats=["stl"]` atau `["3mf"]`.
3. **Baca jawabannya:** `ok`, lalu `parts` (ukuran `size` dan `volume` tiap part) dan `check` (`findings` seperti `PART_INTERSECTION` atau `FLOATING_SHELL`, dan `contacts` antar-part: `Intersecting` menembus, `NearGap` hampir bersentuhan, `Disjoint` terpisah). Cocokkan ukuran dengan permintaan. Part yang seharusnya menempel tapi `Disjoint` berarti posisinya salah.
4. **Kalau `ok` false**, ubah baris yang disebut error lalu panggil lagi. Setelah tiga kali masih gagal, laporkan apa adanya. Jangan kirim model yang rusak.
5. **Pratinjau dan file model tampil sendiri di chat.** Kamu tidak bisa melihat gambarnya, jadi sebut ukuran dan jumlah part ke pengguna dan minta dia mengecek pratinjaunya.

Kalau `model_3d` menjawab forma belum terpasang: `program_install(name="forma")`, lalu ulangi. Tanpa tool itu, perintah yang sama lewat `execute_command`: `forma spec`, lalu `forma eval --strict --critique --scene --out model.glb --render pratinjau.png model.forma`.

## Pilih jalur sesuai kebutuhan

| Kebutuhan | Jalur |
|---|---|
| Objek atau part untuk dicetak 3D | `units("mm")`, `segs=64` untuk lubang dan silinder yang diukur, `formats=["stl"]` atau `["3mf"]` |
| Aset game | Satu skrip, satu part bernama per objek, `formats=["glb"]`. Bentuk low poly, `decimate(ratio=0.5)` kalau poligonnya banyak |
| Game 3D di browser | `load_skill("game-3d")`: kerangka game three.js lengkap yang memakai `assets.glb` dari `model_3d`. Ubah aturannya, jangan mulai dari kosong |
| Video animasi 3D | `.glb` dari `model_3d`, lalu skill `motlab` dengan `templates/template-three.html`: isi `MODEL = 'models/<nama>.glb'`, gerak kamera dihitung dari `t`. Video bernarasi tetap naskah dulu (skill `video-script`) |
| Gambar teknik | `formats=["svg"]` (tiga pandangan berukuran) |

Mekanisme yang bergerak dengan engsel atau sendi dan render frame-by-frame (planner `achieve` dengan Hullyeah, BoneDry, Jolteon) butuh empat program lain. Pakai hanya kalau pengguna memintanya, dan baca dulu `load_skill(name="forma", file="examples/rigid-stack/README.md")`. Model yang dibuat saat game berjalan (pustaka WASM `forma-3d`): `load_skill(name="forma", file="docs/how-to/embed-wasm-js.md")`.

## Aturan yang sering terlupa

- Pemotong (`cut`) harus lebih tinggi dari benda yang dipotong, misalnya pelat 0.4 dipotong silinder setinggi 1.0.
- Dua benda yang disambung dengan `add` dibuat sedikit tumpang tindih (0.02), jangan pas bersentuhan.
- `bevel(vertical, w)` sebelum `shell(t)`.
- Banyak lubang sekaligus: `cut(cyl(r, h), at=[...])`, bukan `cut` berantai.
- Jangan menggabungkan part dengan `add` hanya supaya ikut dirender. `model_3d` sudah mengekspor semua part bernama beserta bahannya.

Panduan lengkap Forma (resep roda gigi, baut, mug, semua primitif dan operasi): `load_skill(name="forma", file="SKILL.md")`.
