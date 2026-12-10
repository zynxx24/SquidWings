# skills/

Panduan kerja untuk AI. Skill yang cocok dengan permintaan dimasukkan ke prompt secara otomatis; sisanya bisa dibuka dengan `load_skill`.

| File / folder | Isi |
|---|---|
| `builtin/` | Skill buatan sendiri: `fix-bug`, `build-web`, `design-ui`, `aislop`, `redhat`, `exiftool`, `laravel`, `build-rust`, `teman-curhat`, `game-3d`, `sutradara`, `adegan-3d`, `warna`, `gerak`, `baca-gambar`, `asisten-pribadi`, ... |
| `sources.json` | Skill dari GitHub: repo, skill yang aktif, trigger, tool, scope |
| `.sources/` | Clone repo GitHub (otomatis, tidak ikut Git, **tidak pernah diubah**) |
| `adapters/` | Penyesuaian kita untuk skill GitHub, satu file per skill |
| `loader.py` | Membaca skill dan `load_all` (ter-refresh sendiri saat file skill berubah) |
| `selection.py` | Skor trigger berbobot, membangunkan skill, `select`, indeks skill yang dibatasi |
| `design.py` | Rotasi partner desain |
| `runtime.py` | Catatan peta tool untuk skill GitHub, instal file skill ke folder chat |
| `sources.py` | Clone, pull harian, aktif atau tersimpan, link ke Claude Code, pencarian BM25 |
| `adapters.py` | Menggabungkan adapter dengan skill aslinya |
| `mcp_server.py` | Semua skill untuk AI lain di mesin ini lewat MCP (stdio, tanpa paket tambahan): `skills_search`, `skill_read` (panduan panjang per bagian, file di folder skill), `skills_list` |
| `connect.py` | Mendaftarkan server itu ke setiap AI yang terpasang (Claude Code, Codex, Antigravity, Gemini CLI, Cursor, Kilo, OpenCode): `python main.py skills connect`, juga saat sinkron harian. `SKILLS_MCP_CONNECT=0` mematikannya |
| `__init__.py` | API publik (`skills.select`, `skills.load_all`, ...) |

## Scope

- `core`: selalu ada di indeks skill.
- `contextual`: tidur sampai trigger-nya muncul, lalu aktif untuk chat itu saja.
- `always`: aturan pendek yang selalu masuk prompt.
- `stored`: skill GitHub yang tidak aktif, dibuka dengan nama persisnya. Alasannya ada di `off` pada `sources.json`; `python main.py skills audit` menyebut yang belum diputuskan.

## Adapter

Skill asli dari GitHub tetap utuh. Penyesuaian kita ditulis di `adapters/<nama>.md`:

```markdown
---
skill: google-maps
upstream: guide      # inline: adapter lalu teks asli; guide: adapter saja, teks asli lewat load_skill(file="SKILL.md")
fallback: true       # adapter tetap jalan walau repo belum ter-clone
---
Tool mana yang dipakai di harness ini, kapan panduan aslinya berlaku, ...
```

Sekarang ada adapter untuk Ponytail, Obsidian (markdown, canvas, bases), graphify, Google Maps, dan Forma (model 3D: alur ringkas untuk model murah, panduan upstream sekali `load_skill`).

## Rotasi desain

Skill dengan `pool: design` (design-ui, ui-ux-pro-max, impeccable, accessibility, frontend-design) bergiliran: tiap chat desain mendapat satu, yang paling lama tidak dipakai di semua chat, dan chat itu memakainya terus. Menyebut namanya ("pakai impeccable") memilih yang itu.

## Satu pemimpin per permintaan

Banyak panduan yang datang setara membuat model bingung mana yang diikuti. Dua kolom header mengaturnya:

- `leads: a, b, c`: panduan ini memimpin pekerjaannya, dan `a`, `b`, `c` adalah krunya. Saat terpilih bersama mereka, pemimpin dikirim utuh dan paling depan, kru dikirim sebagai daftar bagian yang dibuka saat langkahnya tiba (`load_skill(name, section=...)`), dan partner desain web tidak ikut karena pemimpin yang memegang tampilannya. Pemimpin hanya berlaku kalau ia panduan paling relevan (anggota pool desain tidak dihitung) atau memimpin panduan itu, dan punya kerja untuk dipimpin: "landing page warna hangat" tetap pekerjaan web. Yang ada sekarang: `sutradara` (video, film, iklan: memimpin video-audio, studio, animate, motlab, adegan-3d, warna, gerak, baca-gambar, voice-over, Remotion), `adegan-3d` (Forma, motlab-assets, warna, gerak, baca-gambar; game tetap dipimpin `game-3d`), `warna` (grading di studio, video-audio, motlab, animate), `gerak` (timing, easing, dan kamera di studio, animate, motlab, GSAP, Remotion), `baca-gambar` (memeriksa gambar dan frame lewat `image_look`, memimpin studio saat mengecek frame), `asisten-pribadi` (asisten-digital, web-research, buat-dokumen, jawab-tugas).
- `solo: true`: panduan untuk saat tidak ada pekerjaan lain (`teman-curhat`). Ia mundur kalau panduan kerja lain ikut terpilih, jadi "pusing, error npm terus" mendapat panduan perbaikan bug, bukan mode curhat.

Prompt menuliskan perannya dalam blok `[HOW TO USE THE GUIDES FOR THIS REQUEST]`: siapa pemimpin, siapa kru, dan gerbang mana (aislop, bar-kualitas) yang tetap wajib. Logikanya di `rust/core/src/skills/book.rs` (`lead`, `conducts`), tesnya `tests/test_skill_leads.py`.

## Menambah skill

- Buatan sendiri: `builtin/<nama>.md`, atau `builtin/<nama>/SKILL.md` kalau butuh file pendamping.
- Dari GitHub: tambah repo ke `sources.json`, lalu `python main.py skills sync`. Kalau perlu penyesuaian, tulis `adapters/<nama>.md`.
- Cari skill tersimpan: `python main.py skills search "<kebutuhan>"`.
