# site/: situs publik SquidWings

Halaman perkenalan SquidWings untuk mesin pencari dan orang yang belum kenal: apa itu, cara kerjanya, cara memasang. Isinya diambil dari README utama, jadi kalau README berubah (fitur, perintah, angka), ubah juga halaman di sini.

Situsnya statis: HTML, CSS, dan sedikit JavaScript, tanpa build. Semua mesin pencari (Google, Bing, DuckDuckGo, Yahoo, Yandex) dan mesin pencari AI bisa membacanya tanpa menjalankan JavaScript.

| File | Isi |
|---|---|
| `public/index.html` | Halaman bahasa Indonesia (`/`) |
| `public/en/index.html` | Halaman bahasa Inggris (`/en/`) |
| `public/cara-pasang/`, `public/cara-pakai/` | Panduan memasang dan memakai. Pasangan Inggrisnya `public/en/install/` dan `public/en/usage/` |
| `public/agent-ai/`, `harness-ai/`, `ai-murah/`, `alternatif-claude-code/`, `ai-lokal/` | Halaman topik untuk hal yang dicari orang (agent AI, harness, AI murah, alternatif Claude Code, AI lokal), masing-masing dengan pertanyaan umum (data FAQPage) dan link ke topik lain. Pasangan Inggrisnya di `public/en/ai-agent/`, `agent-harness/`, `cheap-ai/`, `claude-code-alternative/`, `local-ai/` |
| `public/shots/` | Tangkapan layar asli untuk pratinjau (WebP, versi desktop 1280 dan 640 px, versi HP 600 px) |
| `public/.well-known/security.txt` | Ke mana celah keamanan dilaporkan (laporan privat di GitHub). Perbarui `Expires` sebelum lewat; tes gagal kalau sudah lewat |
| `public/style.css`, `public/site.js` | Tampilan dan tombol salin perintah. Halaman tetap utuh tanpa `site.js` |
| `public/fonts/` | IBM Plex Mono dan IBM Plex Serif (subset latin, lisensi OFL di `OFL.txt`), disajikan sendiri tanpa Google Fonts |
| `public/robots.txt`, `public/sitemap.xml` | Izin crawl untuk semua mesin pencari dan daftar halaman beserta pasangan bahasanya |
| `public/<kunci>.txt` | Kunci IndexNow (32 karakter hex), bukti bahwa situs ini milik kita saat memberi tahu Bing dan Yandex |
| `public/og-id.png`, `public/og-en.png` | Gambar preview link (1200 x 630) untuk Google, Telegram, WhatsApp, X |
| `public/favicon.*`, `public/apple-touch-icon.png` | Ikon tab dan layar utama HP |
| `public/404.html` | Halaman alamat yang tidak ada (`noindex`) |
| `og.html` | Sumber gambar preview link |
| `public/google883e5530b2a11ed9.html` | Bukti kepemilikan untuk Google Search Console. Jangan dihapus: Google mengeceknya ulang, dan tanpa file ini propertinya lepas |
| `public/_redirects` | Menyajikan file bukti Google di alamat persisnya (Pages biasanya mengalihkan alamat `.html` ke versi tanpa `.html`, dan Google tidak menerima itu) |
| `public/_headers` | Header keamanan dan cache untuk Cloudflare Pages (dibaca saat deploy, tidak ikut disajikan) |
| `../.github/workflows/site-uptime.yml` | Cek setiap jam dari server GitHub: semua halaman (dikenali dari judulnya), header keamanan, sitemap |

Tampilannya memakai arah desain `g06-5e6008` dari `style_pick` ("Tech precise, IBM Plex Mono / IBM Plex Serif, product sheet"): lembar spesifikasi dengan garis tipis dan garis keterangan, dial ENERGY 2, RHYTHM 2, MOTION 2.

Pasangan halaman Indonesia dan Inggris dicatat di `PAIRS` di `tests/test_site.py`. Halaman baru masuk ke sana, ke `sitemap.xml`, dan ke daftar `check` di workflow uptime; tes gagal kalau salah satunya tertinggal.

## Lihat di komputer sendiri

```bash
python3 -m http.server 8790 --bind 127.0.0.1 -d site/public
```

Lalu buka http://127.0.0.1:8790. Header dari `_headers` hanya berlaku di Cloudflare Pages.

## Terbitkan ke Cloudflare Pages

```bash
npx wrangler login                                                   # sekali saja, lewat browser
cd site && npx wrangler pages deploy public --project-name squidwings --branch main --commit-dirty=true
```

Proyek Pages-nya bernama `squidwings` (dibuat sekali dengan `wrangler pages project create squidwings --production-branch main --force`; `--force` memakai Pages klasik, bukan Workers), jadi alamatnya `https://squidwings.pages.dev`. Deploy ke cabang `main` langsung menjadi versi produksi. Cloudflare Pages tidak membatasi bandwidth dan jumlah request untuk file statis, jadi situs tidak dihentikan karena kuota seperti di paket Hobby Vercel.

Pages menyajikan `cara-pasang/index.html` di `/cara-pasang/` dan mengalihkan alamat tanpa garis miring ke versi bergaris miring. `404.html` dipakai untuk alamat yang tidak ada.

## Alamat lama: squidwings.vercel.app

Situs ini sempat terbit di Vercel. Proyek Vercel `squidwings` sekarang hanya mengalihkan setiap alamat ke alamat yang sama di `squidwings.pages.dev` (308, setara 301 bagi Google), supaya link yang sudah tersebar tetap sampai. Konfigurasinya satu file, dideploy dari folder sementara di luar git (Vercel menolak deploy dari repo ini karena penulis commit-nya bukan anggota tim Vercel):

```bash
D=$(mktemp -d) && mkdir "$D/public" && cp -r site/.vercel "$D"/ && echo '<!DOCTYPE html><title>SquidWings</title>' > "$D/public/index.html"
echo '{"outputDirectory":"public","redirects":[{"source":"/(.*)","destination":"https://squidwings.pages.dev/$1","permanent":true}]}' > "$D/vercel.json"
(cd "$D" && vercel deploy --prod --yes) && rm -rf "$D"
```

`site/.vercel/` (link ke proyek) dan `site/.env.local` (token Vercel) tidak masuk git. Menghapus proyek Vercel-nya sama sekali dilakukan di dashboard Vercel, kalau link lama sudah tidak perlu.

## Pindah ke hosting atau domain sendiri

1. Salin isi `public/` ke hosting. Situsnya statis, jadi hosting apa pun bisa: nginx, Caddy, Netlify, atau shared hosting. Domain sendiri juga bisa dipasang di proyek Pages yang sekarang (Pages > squidwings > Custom domains).
2. Ganti domainnya di semua file sekaligus:

   ```bash
   grep -rl 'https://squidwings.pages.dev' site/public | xargs sed -i 's#https://squidwings.pages.dev#https://domain-baru.id#g'
   ```

3. Pasang header yang sama dengan `public/_headers` di server barunya (Netlify membaca file itu apa adanya) (Content-Security-Policy, HSTS, nosniff, Referrer-Policy), lalu jadikan `404.html` halaman untuk alamat yang tidak ada. Ganti juga alamat di `.github/workflows/site-uptime.yml`.
4. Jalankan `pytest tests/test_site.py`. Tes ini gagal kalau masih ada domain lama yang tertinggal, ada link atau file yang hilang, judul atau deskripsi terlalu panjang, atau ada em dash.
5. Di Google Search Console, pakai fitur Change of Address supaya peringkat ikut pindah.

## Supaya masuk mesin pencari

| Mesin pencari | Caranya |
|---|---|
| Bing, Yandex, Seznam, Naver (lewat IndexNow) | Setelah situs berubah, kirim daftar halamannya. Bing juga memasok hasil DuckDuckGo, Yahoo, dan Ecosia. Perintahnya ada di bawah tabel ini. |
| Google | Properti [Search Console](https://search.google.com/search-console) jenis Awalan URL `https://squidwings.pages.dev/`, diverifikasi dengan file HTML di atas. Jenis Domain tidak bisa dipakai, karena DNS `pages.dev` milik Cloudflare. Setelah terverifikasi, kirim `sitemap.xml` di menu Peta Situs. |
| Bing Webmaster Tools | Bisa mengimpor situs langsung dari Search Console. |

Perintah IndexNow:

```bash
KEY=$(basename -s .txt site/public/*.txt | grep -v robots)
URLS=$(grep -o '<loc>[^<]*' site/public/sitemap.xml | sed 's/<loc>//' | python3 -c 'import json, sys; print(json.dumps(sys.stdin.read().split()))')
curl -s -X POST https://api.indexnow.org/indexnow -H 'Content-Type: application/json' \
  -d "{\"host\":\"squidwings.pages.dev\",\"key\":\"$KEY\",\"urlList\":$URLS}"
```

Setelah isi halaman berubah, perbarui `<lastmod>` di `sitemap.xml`.

Halaman baru dan situs baru butuh waktu: Bing biasanya beberapa hari setelah IndexNow, Google beberapa hari sampai beberapa minggu setelah sitemap dikirim di Search Console. Kata umum seperti "agent AI" atau "AI murah" diperebutkan banyak situs besar, jadi peringkat di sana naik pelan, terutama dari link situs lain (repo GitHub, daftar awesome, artikel, forum). Nama "SquidWings" sendiri biasanya muncul paling dulu.

Halaman topik menjawab satu pertanyaan yang dicari orang dengan jujur, memakai SquidWings sebagai contoh. Topik baru: satu pasang halaman (Indonesia dan Inggris) dengan judul 30 sampai 60 karakter, deskripsi 110 sampai 160 karakter, pertanyaan umum yang sama persis dengan data `FAQPage`-nya, link ke semua topik lain, lalu masuk `PAIRS`, `sitemap.xml`, footer setiap halaman, dan workflow uptime.

## Supaya tidak tiba-tiba mati

Situsnya hanya file statis di jaringan Cloudflare: tidak ada server, database, fungsi, atau skrip pihak ketiga yang bisa rusak saat dipakai, dan tidak ada kuota bandwidth yang bisa habis. Risiko yang tersisa ada di luar kode:

| Risiko | Penangkal |
|---|---|
| Banjir bot atau DDoS | Ditahan perlindungan DDoS Cloudflare. Under Attack Mode baru bisa dinyalakan sendiri setelah situs memakai domain milikmu yang dikelola di Cloudflare |
| Deploy yang rusak | Tes `tests/test_site.py` dijalankan sebelum deploy. Versi lama bisa dipulihkan di Pages > squidwings > Deployments > Rollback |
| Situs mati tanpa ketahuan | Workflow `site-uptime.yml` mengecek setiap jam. Run yang gagal dikirim GitHub ke email pemilik workflow. Jalankan manual: `gh workflow run site-uptime.yml` |
| Akun Cloudflare atau GitHub dibobol | Nyalakan verifikasi dua langkah di kedua akun. Siapa pun yang memegang akun bisa mengganti isi situs |

Halaman tetap dijaga ringan (tes gagal kalau satu halaman beserta gambarnya melewati 400 KB), dan HP hanya mengunduh gambar versi HP, supaya cepat dibuka di jaringan seluler.

## Pratinjau dan tangkapan layar

Gambar di `public/shots/` diambil dari Web UI yang sungguhan dengan Playwright, dari chat demo yang dihapus lagi sesudahnya. Daftar chat dan panel samping disembunyikan (`#shell` diberi kelas `no-rail no-panel`) supaya nama chat pemilik tidak ikut, lalu gambarnya dipotong dan dikompres dengan `cwebp -q 78`. Periksa setiap gambar sebelum dipakai: tidak boleh ada nama chat, isi chat lain, path rumah, atau kunci. Output `./linux.sh check` di beranda dan panduan juga asli, dengan path rumah diganti `~`.

## Gambar preview link

`og.html` dirender dengan Chrome tanpa jendela, lalu dikompres:

```bash
cd site
google-chrome --headless=new --hide-scrollbars --window-size=1200,630 --virtual-time-budget=3000 --screenshot=og-id-raw.png "file://$PWD/og.html?lang=id"
convert og-id-raw.png -strip -colors 64 public/og-id.png && rm og-id-raw.png
```

Untuk versi Inggris, ganti `lang=id` dengan `lang=en` dan nama filenya dengan `og-en`.
