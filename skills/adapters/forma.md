---
skill: forma
upstream: guide
fallback: true
---
# Model 3D dengan Forma

Forma membuat model 3D dari skrip pendek (bahasa `Forma-Pipe`) dalam hitungan milidetik, tanpa GPU. Hasilnya model yang rapat (watertight) dalam format `.glb`, `.stl`, `.3mf`, `.obj`, atau `.step`, plus pratinjau PNG empat sisi. Pakai untuk objek, part mesin, aset game, dan bahan video 3D.

## Langkah kerja

1. **Pastikan terpasang:** `forma --version` lewat `execute_command`. Kalau tidak ada, `program_install("forma")`, lalu cek lagi.
2. **Baca acuan bahasanya dulu:** `forma spec` (sekitar 500 token). Untuk deform, kurva, UV, remesh, atau scene multi-part: `forma spec --topic deform` (atau `curves`, `uv`, `remesh`, `scene`). Jangan menebak nama fungsi.
3. **Tulis satu skrip utuh** dengan `file_write`, misalnya `model.forma`:
   - parameter di atas (`lebar = 1.2`), lalu part bernama, satu per baris;
   - bagian bantu diberi awalan `_` (`_lubang = cyl(...)`) supaya tidak ikut diekspor;
   - warna dan bahan dengan `mat("nama", color=(r,g,b), metallic=, roughness=)`;
   - Z ke atas, satuan meter. Untuk barang yang dicetak, baris pertama `units("mm")`.
4. **Jalankan sekali untuk semuanya:**
   `forma eval --strict --critique --scene --out model.glb --render pratinjau.png model.forma`
   Setiap part harus `WT=ok NM=0`. Kalau gagal, baca pesan errornya, ubah skrip, jalankan lagi. Setelah tiga kali masih gagal, laporkan apa adanya, jangan kirim model yang rusak.
5. **Periksa dengan angka, bukan tebakan:** cocokkan `size` dan `bbox` tiap part dengan ukuran yang diminta, dan baca catatan `--critique`. Untuk rakitan beberapa part, `forma lint --json model.forma` memberi `contacts` antar-part (`kind`: `Intersecting` menembus, `Contact` bersentuhan, `NearGap` hampir bersentuhan, `Disjoint` terpisah) dan `findings` seperti `PART_INTERSECTION` atau `FLOATING_SHELL`. Part yang seharusnya menempel tapi `Disjoint` berarti posisinya salah.
6. **Kirim** `pratinjau.png` dan file modelnya dengan `share_file`, lalu sebut ukuran dan jumlah part dari output `eval`. Kamu tidak bisa melihat gambarnya, jadi minta pengguna mengecek pratinjau itu dan bilang apa yang perlu diubah.

## Pilih jalur sesuai kebutuhan

| Kebutuhan | Yang dibuat |
|---|---|
| Objek atau part untuk dicetak 3D | `units("mm")`, `segs=64` untuk lubang dan silinder yang diukur, ekspor `.stl` atau `.3mf` |
| Aset game | `.glb` per aset. Model game harus ringan: `decimate(ratio=0.5)` kalau poligonnya banyak, dan bentuk low poly lebih baik daripada `subsurf` |
| Game 3D di browser | Model dari Forma (`.glb`), lalu halaman three.js yang memuatnya dengan `GLTFLoader`. Ikuti skill `build-web` untuk struktur proyek, lalu buka dengan `preview_url`. Model juga bisa dibuat saat game berjalan dengan pustaka WASM `forma-3d` (`load_skill(name="forma", file="docs/how-to/embed-wasm-js.md")`) |
| Video animasi 3D | Model `.glb` dimuat three.js di komposisi HyperFrames, kamera dan gerak dihitung dari waktu, lalu dirender ke MP4 (`load_skill("hyperframes")`). Video bernarasi tetap naskah dulu (skill `video-script`) |
| Gambar teknik | `forma draw --out blueprint.svg model.forma` (SVG berukuran) |

Mekanisme yang bergerak dengan engsel atau sendi dan render frame-by-frame (planner `achieve` dengan Hullyeah, BoneDry, Jolteon) butuh empat program lain. Pakai hanya kalau pengguna memintanya, dan baca dulu `load_skill(name="forma", file="examples/rigid-stack/README.md")`.

## Aturan yang sering terlupa

- Pemotong (`cut`) harus lebih tinggi dari benda yang dipotong, misalnya pelat 0.4 dipotong silinder setinggi 1.0.
- Dua benda yang disambung dengan `add` dibuat sedikit tumpang tindih (0.02), jangan pas bersentuhan.
- `bevel(vertical, w)` sebelum `shell(t)`.
- Banyak lubang sekaligus: `cut(cyl(r, h), at=[...])`, bukan `cut` berantai.
- Jangan menggabungkan part dengan `add` hanya supaya ikut dirender. `--scene` sudah mengekspor semua part bernama beserta bahannya.
- Tanpa `--scene`, hanya part terakhir yang diekspor.

Panduan lengkap Forma (resep roda gigi, baut, mug, semua primitif dan operasi): `load_skill(name="forma", file="SKILL.md")`.
