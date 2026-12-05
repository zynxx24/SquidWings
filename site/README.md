# site/: situs publik SquidWings

Halaman perkenalan SquidWings untuk mesin pencari dan orang yang belum kenal: apa itu, cara kerjanya, cara memasang. Isinya diambil dari README utama, jadi kalau README berubah (fitur, perintah, angka), ubah juga halaman di sini.

Situsnya statis: HTML, CSS, dan sedikit JavaScript, tanpa build. Semua mesin pencari (Google, Bing, DuckDuckGo, Yahoo, Yandex) dan mesin pencari AI bisa membacanya tanpa menjalankan JavaScript.

| File | Isi |
|---|---|
| `public/index.html` | Halaman bahasa Indonesia (`/`) |
| `public/en/index.html` | Halaman bahasa Inggris (`/en/`) |
| `public/cara-pasang/`, `public/cara-pakai/` | Panduan memasang dan memakai. Pasangan Inggrisnya `public/en/install/` dan `public/en/usage/` |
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
| `vercel.json` | Folder yang disajikan (`public`), URL tanpa `.html`, header keamanan, cache font dan gambar |
| `../.github/workflows/site-uptime.yml` | Cek setiap jam dari server GitHub: keenam halaman, header keamanan, sitemap |

Tampilannya memakai arah desain `g06-5e6008` dari `style_pick` ("Tech precise, IBM Plex Mono / IBM Plex Serif, product sheet"): lembar spesifikasi dengan garis tipis dan garis keterangan, dial ENERGY 2, RHYTHM 2, MOTION 2.

Pasangan halaman Indonesia dan Inggris dicatat di `PAIRS` di `tests/test_site.py`. Halaman baru masuk ke sana, ke `sitemap.xml`, dan ke daftar `check` di workflow uptime; tes gagal kalau salah satunya tertinggal.

## Lihat di komputer sendiri

```bash
python3 -m http.server 8790 --bind 127.0.0.1 -d site/public
```

Lalu buka http://127.0.0.1:8790. Header dari `vercel.json` hanya berlaku di Vercel.

## Terbitkan ke Vercel

```bash
npm install -g vercel     # sekali saja, tanpa sudo
vercel login              # sekali saja
cd site && vercel deploy --prod
```

Proyek Vercel-nya bernama `squidwings`, jadi alamatnya `https://squidwings.vercel.app`.

Kalau Vercel menolak dengan "The commit author doesn't have access to this team", penyebabnya penulis commit terakhir di repo ini bukan anggota tim Vercel (paket Hobby hanya satu anggota). Deploy dari salinan di luar git, supaya data commit tidak ikut terkirim:

```bash
D=$(mktemp -d) && cp -r site/public site/vercel.json site/.vercel "$D"/ && (cd "$D" && vercel deploy --prod --yes) && rm -rf "$D"
```

`.env.local` sengaja tidak disalin: isinya token Vercel, dan situs statis tidak membutuhkannya.

## Pindah ke hosting atau domain sendiri

1. Salin isi `public/` ke hosting. Situsnya statis, jadi hosting apa pun bisa: nginx, Caddy, Cloudflare Pages, Netlify, atau shared hosting.
2. Ganti domainnya di semua file sekaligus:

   ```bash
   grep -rl 'https://squidwings.vercel.app' site/public | xargs sed -i 's#https://squidwings.vercel.app#https://domain-baru.id#g'
   ```

3. Pasang header yang sama dengan `vercel.json` di server barunya (Content-Security-Policy, HSTS, nosniff, Referrer-Policy), lalu jadikan `404.html` halaman untuk alamat yang tidak ada. Ganti juga alamat di `.github/workflows/site-uptime.yml`.
4. Jalankan `pytest tests/test_site.py`. Tes ini gagal kalau masih ada domain lama yang tertinggal, ada link atau file yang hilang, judul atau deskripsi terlalu panjang, atau ada em dash.
5. Di Google Search Console, pakai fitur Change of Address supaya peringkat ikut pindah.

## Supaya masuk mesin pencari

| Mesin pencari | Caranya |
|---|---|
| Bing, Yandex, Seznam, Naver (lewat IndexNow) | Setelah situs berubah, kirim daftar halamannya. Bing juga memasok hasil DuckDuckGo, Yahoo, dan Ecosia. Perintahnya ada di bawah tabel ini. |
| Google | Daftarkan situs di [Search Console](https://search.google.com/search-console) (butuh akun Google pemilik), lalu kirim `sitemap.xml`. Google juga menemukan situs ini lewat link di repo GitHub. |
| Bing Webmaster Tools | Bisa mengimpor situs langsung dari Search Console. |

Perintah IndexNow:

```bash
KEY=$(basename -s .txt site/public/*.txt | grep -v robots)
URLS=$(grep -o '<loc>[^<]*' site/public/sitemap.xml | sed 's/<loc>//' | python3 -c 'import json, sys; print(json.dumps(sys.stdin.read().split()))')
curl -s -X POST https://api.indexnow.org/indexnow -H 'Content-Type: application/json' \
  -d "{\"host\":\"squidwings.vercel.app\",\"key\":\"$KEY\",\"urlList\":$URLS}"
```

Setelah isi halaman berubah, perbarui `<lastmod>` di `sitemap.xml`.

## Supaya tidak tiba-tiba mati

Situsnya hanya file statis di CDN Vercel: tidak ada server, database, fungsi, atau skrip pihak ketiga yang bisa rusak saat dipakai. Risiko yang tersisa ada di luar kode:

| Risiko | Penangkal |
|---|---|
| Kuota paket Hobby habis (100 GB transfer per bulan, juga batas jumlah request). Vercel lalu menghentikan proyek (503 `DEPLOYMENT_PAUSED`), dan proyek tidak hidup lagi sendiri | Halaman dijaga ringan: tes gagal kalau satu halaman beserta gambarnya melewati 400 KB, dan HP hanya mengunduh gambar versi HP. Pantau di Vercel > Usage |
| Banjir bot | Vercel > Firewall > Attack Challenge Mode saat ada lonjakan. Permintaan yang di-challenge belum tentu gratis di Hobby, jadi pindah host kalau serangannya lama |
| Situs mati tanpa ketahuan | Workflow `site-uptime.yml` mengecek setiap jam. Run yang gagal dikirim GitHub ke email pemilik workflow. Jalankan manual: `gh workflow run site-uptime.yml` |
| Akun Vercel atau GitHub dibobol | Nyalakan verifikasi dua langkah di kedua akun. Siapa pun yang memegang akun bisa mengganti isi situs |

Kalau Vercel menghentikan situsnya: salin `public/` ke host lain (bagian berikut). Cloudflare Pages, misalnya, tidak membatasi bandwidth untuk situs statis. Lalu arahkan domain ke sana.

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
