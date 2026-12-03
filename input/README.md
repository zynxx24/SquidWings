# input/

Pengaturan input yang diterima AI: apa yang dikirim ke model, seberapa panjang, dan bagaimana model diminta berpikir.

| Folder | Isi |
|---|---|
| `context/` | `context_assembler.py`: menyusun pesan untuk satu giliran (prompt sistem, think prompt, riwayat yang muat, ringkasan riwayat yang tidak muat). Perekat Python yang tersisa; pindah ke Rust bersama `brain/memory` |
| (Rust) `rust/core/src/input/` | Sudah pindah dari Python (2026-12-03): hitung token cl100k (`tokens.rs`), anggaran input/output dan batas token jawaban (`budget.rs`), ranking riwayat (`ranker.rs`), pemangkas pesan (`optimizer.rs`), penanda cache prompt (`cache.rs`), pemuat think prompt (`think.rs`). Dipanggil lewat `brain.utils.rust_core.core()` |
| `prompt_must_think/` | Cara berpikir per jenis tugas (`for_code.txt`, `for_math.txt`, ...), dibaca `think.rs` |
| `styles/` | `styles.yaml` (31 arah desain) dan `genome.yaml` (kombinasi font, warna, layout) untuk `style_pick` |
| `think/` | `lenses.yaml`: cara berpikir lebih luas per bidang (desain, kode, matematika, tulisan, strategi, data): jawaban autopilot yang harus dikalahkan, sumbu variasi, lensa, dan cara membuktikan |

Mau mengubah gaya jawaban untuk satu jenis tugas: sunting file `.txt` di `prompt_must_think/`. Mau AI berpikir ke arah yang lebih beragam: tambah lensa atau sumbu di `think/lenses.yaml` (berlaku tanpa restart, `THINK_WIDER=off` mematikannya). Prompt sistemnya sendiri ada di `brain/system_prompt/`. Keduanya berlaku di permintaan berikutnya tanpa restart.

## Hemat token

- **Tanpa batas buatan.** Riwayat dan pesan tidak dibatasi harness: jendela model (1 juta token; `DEFAULT_CONTEXT_WINDOW` untuk model yang tidak menyebut ukurannya) yang menentukan, jadi sesi panjang yang butuh banyak putaran tetap ingat semuanya. Riwayat yang tetap tidak muat diringkas, bukan dibuang diam-diam. `HISTORY_MAX_TOKENS` atau `HISTORY_MESSAGES` > 0 memasang batas kalau suatu saat diperlukan.
- **Prompt caching.** Prompt sistem dan riwayat lama ditandai `cache_control` untuk provider yang mendukung (Claude, Gemini, GPT); estimasi token yang ter-cache dicatat di log.
- **Anggaran input/output proporsional** per jenis tugas (`rust/core/src/input/budget.rs`), jadi jawaban selalu punya ruang.
