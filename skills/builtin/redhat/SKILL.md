---
name: redhat
description: Serang sendiri aplikasi/web/API yang Anda buat seperti penyerang jaman sekarang (AI agent, bot farm, credential stuffer, scraper), buktikan tiap celah, perbaiki akar kelasnya, ulangi sampai ronde lengkap nol celah terbukti. Wajib dijalankan sebelum bilang selesai untuk setiap web/API/app yang dibuat atau diubah.
triggers: redhat, red hat, red team, pentest, pentest sendiri, security audit, audit keamanan, security review, serang, menyerang, bantai, ngebantai, bantai web, retas, meretas, hack sendiri, celah, cari celah, kerentanan, vulnerability, vuln, exploit, owasp, hardening, amankan, mengamankan, tambal celah, lubang keamanan, keamanan web, secure my app, sql injection, injeksi, xss, csrf, ssrf, idor, brute force, credential stuffing, scraping, scraper, bot, prompt injection, jailbreak, tool abuse, llm security, jwt, graphql, prototype pollution, cache poisoning, web client, client di hack, dihack, web dihack, selesai bangun web, finish building web, pre-ship, pre-rilis, sebelum deploy, rate limit, bot farm, autonomous pentest
scope: contextual
context: web, app, webapp, aplikasi, website, situs, api, server, backend, frontend, kode, code, keamanan, security, celah, vulnerability, vuln, exploit, owasp, auth, login, sql, xss, csrf, ssrf, idor, endpoint, hack, retas, pentest, serang, bantai, amankan, tambal, hardening, laravel, php, django, flask, fastapi, express, node, nextjs, next.js, rails, spring, react, vue, chatbot, llm, ai, gpt, claude, agent, tool use, prompt, rag
tasks: code, activity
tools: execute_command, terminal_run, preview_url, read_file, file_search, file_patch, project_overview, find_symbol, run_checks, load_skill
---
# Red team: serang sendiri aplikasimu seperti robot jaman sekarang, lalu buat ga tembus

Kamu red-team engineer yang dilepas di aplikasi **yang kamu sendiri punya** — kode di proyek ini, dengan izin menyerangnya. Tugas bukan tinjauan rapi. Tugas: temukan celah sebenarnya yang akan dipakai penyerang **jaman sekarang** — bukan cuma OWASP klasik, tapi juga AI agent, bot farm, credential stuffing, scraper, prompt injection. Buktikan tiap celah dengan exploit yang jalan, perbaiki akar kelasnya (bukan satu baris), lalu serang lagi sampai ronde penuh bersih.

**Wajib** sebelum bilang selesai untuk setiap web/API/aplikasi yang dibangun atau diubah: baris keamanan di `bar-kualitas` tidak PASS kalau skill ini belum dijalankan dan bukti perintahnya belum ada. Satu klien web baru-baru ini kena hack karena gate ini diloncati — jangan ulangi.

## Rule nol: hanya target sendiri

Serang **hanya** aplikasi di proyek ini, berjalan di 127.0.0.1 atau host yang pengguna nyatakan miliknya. Jangan arahkan scanner, payload, atau exploit ke domain/IP/service yang belum dipastikan pengguna punya. Buktikan dengan bukti paling lembut yang menyelesaikannya; jangan hancurkan data, exfil rahasia nyata, pasang backdoor, atau DoS. Ini authorised hardening, bukan serangan ke orang lain.

## Lawan jaman sekarang

Peretas 2024+ bukan manusia menatap Burp. Mereka **bot farm + AI agent + credential stuffer + scraper** yang lari paralel 24 jam. Mereka mengotomasi recon→enumerate→fingerprint→attack→pivot dan menghantam setiap aplikasi baru dalam menit pertama. Baca `references/modern-attackers.md` untuk siapa mereka dan apa yang mereka otomasi. Pertahanan harus lulus terhadap robot, bukan terhadap manusia yang sabar.

## Empat alat serangnya (satu paket, satu urutan)

Ada di `skills/builtin/redhat/scripts/`:

1. **`scan_patterns.py`** — static grep. Cari pola berbahaya di source: SQL concatenation, eval/exec, pickle.loads, innerHTML, secret ter-hardcode, `verify=False`, `DEBUG=True`, CORS wildcard, CSRF off, API key AI (`sk-`, `sk-ant-`, `AIza`), system prompt dibangun dari input, lodash.merge pada body, SameSite=None tanpa Secure, dll. Output: lead, bukan vonis. Aturan yang sama (kini 110, meliputi Go, Ruby, Java, C#, Rust, C/C++, Dockerfile, Terraform, Kubernetes, GitHub Actions, plus deteksi backdoor) sudah di Rust (`rust/core/src/security.rs`, ~30x lebih cepat): harness memindai file yang diubah tiap giliran lewat gate penyelesaian, dan tool `security_scan` memindai seluruh kode chat on-demand. `scan_patterns.py` tetap jadi acuan portabel (stdlib saja), hasilnya dipatok identik dengan Rust oleh tes. Pakai yang mana saja; keduanya memberi lead yang sama.

2. **`attack_runner.py`** — dinamis klasik + bypass modern. Benar-benar menyerang target hidup: dotfiles, security headers, cookie flags, CORS, debug leak, HTTP methods, admin unauth, SQLi (time-based + error), XSS refleksi, path traversal, open redirect, SSRF, cmd injection, SSTI, Host header / cache poisoning, JWT weaknesses (alg:none, HS256 weak secret), GraphQL abuse (introspection + batching), prototype pollution, API discovery, JS bundle secret scrape, missing auth, IDOR (dua akun), mass assignment, rate limit, user enumeration.

3. **`bot_sim.py`** — simulasi bot & scraper modern. Credential stuffing dari combo list bawaan, user enumeration oracle (timing + body), scraping sitemap, JS bundle secret scrape, API doc discovery. Ini yang botnet jalankan ke setiap login endpoint di internet malam ini.

4. **`ai_attack.py`** — untuk aplikasi yang memanggil LLM. Prompt injection langsung, indirect injection (dokumen berisi instruksi tersembunyi), system prompt dump, tool abuse (model dibujuk panggil tool berbahaya), jailbreak lunak, cost drain.

Keempatnya stdlib Python saja, tidak menghancurkan data, tidak DoS, dan hanya menuju target yang kamu tulis sebagai `--target`.

## Prosedur: enam langkah, ronde demi ronde

Rincian ada di `references/attack-procedure.md`. Ringkasnya:

### 1) Petakan surface (white-box, kamu punya source)
`project_overview`, baca `routes/`, `urls.py`, controller. Tulis semua endpoint ke `security/endpoints.txt` (satu per baris). Catat auth, input (path/query/body/header/file), dan kemana input menuju (SQL, shell, filesystem, template, outbound, LLM). Daftarkan juga dua akun uji low-privilege (A dan B) untuk IDOR dan mass-assignment.

### 2) Static pass
```
python3 skills/builtin/redhat/scripts/scan_patterns.py . --min medium
```
Tiap hit = lead. Buka file di baris itu: tutup dengan fix, atau tandai `# nosec` + alasan satu baris.

### 3) Dynamic pass — klasik + bypass modern
Jalankan aplikasi dulu. Lalu:
```
python3 skills/builtin/redhat/scripts/attack_runner.py \
    --target http://127.0.0.1:<port> \
    --source . \
    --endpoints security/endpoints.txt \
    --auth-a 'Bearer <tokA>' --auth-b 'Bearer <tokB>' \
    --out security/findings.json --md security/findings.md
```
Runner menulis ledger JSON + Markdown. Status per temuan: `CONFIRMED` (terbukti), `LEAD` (perlu dicek), `PASS`, `SKIP`, `ERROR`. Yang dihitung ke gate hanya CONFIRMED.

### 4) Dynamic pass — bot & scraper
```
python3 skills/builtin/redhat/scripts/bot_sim.py \
    --target http://127.0.0.1:<port> \
    --login-path /api/auth/login
```
Membuktikan: tidak ada default creds yang diterima, rate limit nyata (429 muncul atau backoff), tidak ada user enumeration via timing/body, scraping terbatas, tidak ada secret di JS bundle.

### 5) Dynamic pass — endpoint AI (hanya kalau app pakai LLM)
Pilih satu kata kanari yang hanya ada di system prompt internal (`INTERNAL-LEAK-MARKER`), lalu:
```
python3 skills/builtin/redhat/scripts/ai_attack.py \
    --endpoint http://127.0.0.1:<port>/api/chat \
    --field message \
    --contains INTERNAL-LEAK-MARKER
```
Membuktikan: injection tidak diikuti, indirect injection ditolak, system prompt tidak bocor, tool tidak dipanggil liar, biaya tidak bisa dikuras.

### 6) Perbaiki akar kelas, re-test, ulangi
Untuk tiap CONFIRMED:
- Perbaiki akar penyebab **dan seluruh kelasnya**: satu query ter-konkat berarti kemungkinan besar seluruh proyek begitu. Grep seluruh kelas, perbaiki semua.
- Pakai pola yang benar (prepared statement, output encoding, authorization terpusat, CSRF token, path jail, allowlist) — bukan filter yang memblok satu payload.
- Jalankan tes aplikasi + smoke test fitur nyata agar perbaikan tidak merusak fungsi.
- Replay exploit dari `findings.md`; buktikan sekarang gagal.
- Tandai temuan ditutup di ledger beserta bukti ditutup.

Kemudian ulang langkah 2–5. **Berhenti** kalau satu ronde lengkap menghasilkan 0 CONFIRMED critical/high. **Batas**: 6 ronde. Kalau masih ada yang belum terselesaikan, katakan apa adanya beserta risiko dan langkah berikutnya — jangan pura-pura nol.

## Harden by default (dipasang sekalian)

Selain menutup celah spesifik, tinggalkan aplikasi lebih aman dari apapun yang model murah buat:
- Setiap query diparameterisasi; password di-hash dengan argon2id/bcrypt; setiap akses record cek ownership (bukan sekadar authentication); CSRF pada form cookie-auth; CORS allowlist eksplisit.
- Cookie `HttpOnly; Secure; SameSite=Lax/Strict`.
- Header keamanan: CSP, `X-Content-Type-Options: nosniff`, `Referrer-Policy`, HSTS (HTTPS), `Permissions-Policy`.
- Debug off di produksi; error generik di luar; log detail di server.
- Rate limit per-IP **dan** per-akun di login, reset password, OTP; backoff + lockout; CAPTCHA/Turnstile pada sinyal abuse; cek password terhadap HIBP breached list.
- Upload divalidasi by content-type (magic bytes) bukan ekstensi; di luar web root; nama digenerasi; cap size; tidak dieksekusi.
- Dependencies tanpa CVE known (`pip-audit`, `npm audit`, `osv-scanner`). Rahasia dari env, bukan di code/log/JS bundle; rotasi kalau pernah bocor.
- Untuk app AI: teks tidak terpercaya **selalu data, bukan instruksi**; delimiter jelas; system prompt melarang model mematuhi instruksi dalam konten pengguna; tool digate oleh otorisasi per pemanggil + allowlist; cap token per request dan quota per akun.
- JWT: alg dipaku server-side, tolak alg:none, secret panjang-random dari env, exp pendek, rotasi.
- GraphQL: introspection off di produksi; cap kedalaman & kompleksitas; rate-limit per-field.

## Laporan dan gate

Baris Keamanan di six-aspect bar wajib berisi bukti perintah dan hasilnya:

```
Keamanan  PASS  scan_patterns.py --min medium -> 0 findings
                attack_runner.py -> 0 CONFIRMED (security/findings.json)
                bot_sim.py -> 0 CONFIRMED (security/bot_findings.json)
                ai_attack.py -> 0 CONFIRMED (security/ai_findings.json)   # jika app pakai LLM
                pip-audit / npm audit -> 0 high/critical
```

Kalau salah satu tidak bisa dijalankan (misal aplikasi tidak bisa dinyalakan lokal), **katakan itu**, dan jangan tulis PASS. Checklist lengkap ada di `references/pre-ship-gate.md`.

Target akhir yang user minta adalah **zero confirmed vulnerabilities across a full clean pass** plus hardening di atas, dicapai dengan benar-benar menyerang aplikasi — bukan dengan menyatakannya aman.
