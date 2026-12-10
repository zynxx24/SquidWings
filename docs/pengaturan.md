# Pengaturan SquidWings

Pengaturan ada di tiga tempat. Yang di web langsung berlaku tanpa restart.

| Tempat | Untuk apa |
|---|---|
| `.env` | Semua pengaturan dasar. Contoh lengkap di [.env.example](../.env.example). Tulis komentar di baris sendiri |
| Web → **Router & token** | Provider, URL, API key, model default, dan rotasi |
| Web → **Tim agent → Kredensial** | Token Telegram, Brave/SearXNG, dan URL database |
| `brain/config/models_config.yaml` | Batas konteks per model dan aturan routing tetap |
| `brain/config/providers.yaml` | Beberapa endpoint sekaligus |

## Variabel `.env` utama

| Kelompok | Variabel |
|---|---|
| API | `API_BASE_URL`, `API_KEY`, `TIMEOUT_SECONDS`, `MAX_RETRIES` |
| Model | `DEFAULT_MODEL` (boleh kosong), `DEFAULT_TEMPERATURE`, `DEFAULT_MAX_TOKENS`, `MODEL_SYNC_EVERY_S` |
| Web UI | `WEB_HOST`, `WEB_PORT`, `WEB_ALLOWED_HOSTS` (domain tunnel sendiri), `WEB_ALLOWED_ORIGINS`, `WEB_TEAMS_ENABLED` |
| Akses dari luar | `REMOTE_PIN` (`off` mematikan PIN), `TELEGRAM_ACCESS_LINK` (`0` berhenti mengirim link ke Telegram) |
| Agent | `AGENT_TOOLS_ENABLED`, `AGENT_DISABLED_TOOLS`, `HARNESS_ADVISOR`, `SKILLS_DIR`, `SKILLS_DISABLED` |
| Sandbox | `SANDBOX_MODE`, `SANDBOX_NETWORK`, `SANDBOX_MEMORY_MB`, `SANDBOX_RO_PATHS` |
| Riset web | `SEARXNG_URL`, `BRAVE_SEARCH_API_KEY`, `WEB_BROWSER_ENABLED` |
| Memori | `HISTORY_SUMMARY_CHARS`, `HISTORY_MAX_TOKENS`, `OBSIDIAN_VAULT_PATH` |
| Ponytail | `PONYTAIL_MODE`, `PONYTAIL_TASKS` |
| Tim agent | `WEB_TEAMS_ENABLED`. Selebihnya (batas tim, Telegram, database, Google Sheets, SQLite) diatur di UI: Tim agent > Kredensial. Nama env lama tetap berlaku sebagai cadangan |
| Upload | `MAX_UPLOAD_MB`, `UPLOAD_INLINE_CHARS`, `DOCUMENT_OCR`, `OCR_MAX_IMAGES`, `OCR_TIER`, `OCR_IMAGE_S`, `OCR_TOTAL_S`, `SEND_IMAGES` |
| Alat lokal | `GRAPHIFY_AUTO`, `AISLOP_AUTO`, `TOOLS_AUTO_UPDATE` |
| Suara dan brief | `VOICE_LANG`, `VOICE_STT_MODEL`, `ELEVENLABS_API_KEY`, `DAILY_BRIEF`, `BRIEF_TIME` |
| Add-on | `ADDON_TRADING`, `ADDON_STUDIO`, `ADDON_WIFI` (`1` nyala, `0` mati; mengalahkan `python main.py addon …`). `ENTERPRISE_*=0` lama tetap mematikan |
| Wi-Fi rumah | `WIFI_ROUTER_TYPE`, `WIFI_ROUTER_HOST`, `WIFI_ROUTER_USER`, `WIFI_ROUTER_PASSWORD`, `WIFI_TELEGRAM` (contoh di `addons/wifi/env.example`) |

## Menghubungkan provider

SquidWings memakai endpoint apa pun yang kompatibel dengan OpenAI Chat Completions. Isi dua baris ini di `.env`, atau tambahkan lewat halaman Router:

```bash
API_BASE_URL=https://openrouter.ai/api/v1
API_KEY=kunci-kamu
```

Lalu jalankan `python main.py models`. Tidak ada nama model yang tertanam di kode: daftarnya diambil dari `/models`, dan mode Auto memilih di antaranya.

| Provider | `API_BASE_URL` |
|---|---|
| OpenAI | `https://api.openai.com/v1` |
| OpenRouter | `https://openrouter.ai/api/v1` |
| Groq | `https://api.groq.com/openai/v1` |
| 9Router | `http://localhost:20128/v1` |
| Ollama | `http://localhost:11434/v1` |
| LM Studio | `http://localhost:1234/v1` |

Ollama dan LM Studio tetap butuh `API_KEY`, tetapi isinya boleh apa saja.

Nama model yang berisi `flash`, `mini`, atau `lite` dianggap murah dan dipakai untuk tugas mudah. Nama seperti `opus` dipakai untuk tugas sulit. Untuk memaksa satu model, isi `DEFAULT_MODEL`, atau tulis di `routing` pada `brain/config/models_config.yaml`. Bila endpoint tidak melaporkan batasnya, agent memakai perkiraan aman: konteks 32 ribu token dan output 4 ribu token.

## Mode Auto

`ROUTING_QUALITY=max` mengirim semua ke model terkuat, `balanced` memakai tabel di `brain/config/models_config.yaml`.

Supaya tetap pintar dan hemat saat skill dan tool makin banyak: indeks skill diurutkan dari yang paling relevan (tanpa batas buatan; konteks sampai 1 juta token), trigger dibobot menurut kelangkaannya, tool toolbox baru dikirim saat diminta, dan semua cache (klasifikasi, halaman web, indeks) dikelola di satu tempat dengan statistik di `/api/cache`. Detail di [brain/harness/README.md](../brain/harness/README.md).

- Kandidat diambil dari `brain/config/models_config.yaml` dan dari daftar model yang sedang dikembalikan API. Model baru dari provider ikut dicoba tanpa mengubah konfigurasi.
- Tugas mudah memakai model murah. Tugas sedang memakai semua model kecuali tier frontier. Tugas sulit memakai model yang dikonfigurasi.
- Tiap pilihan melihat catatan sukses, gagal, dan latensi model, ditambah sedikit acak supaya model baru tetap kebagian giliran.

Router menilai keandalan dan kecepatan, bukan mutu jawaban. Catatannya ada di `.agent_memory/model_stats.json`, hanya berisi angka per model, tanpa isi chat. Daftar model diambil ulang tiap 30 menit lewat `MODEL_SYNC_EVERY_S`.

## Hasil riset web yang lebih baik

Tanpa API pencarian, agent memakai halaman hasil publik yang sering lemah. Pakai salah satu:

- **SearXNG:** gratis dan berjalan di mesinmu. Aktifkan `json` di `search.formats` pada `settings.yml`, lalu isi `SEARXNG_URL`.
- **Brave Search API:** isi `BRAVE_SEARCH_API_KEY`. Query dikirim ke Brave.

Agent tidak menembus CAPTCHA atau blokir bot. Situs yang menolak dilaporkan apa adanya.

## Alat opsional

Alat opsional yang aktif otomatis setelah terpasang:

```bash
npm install -g aislop        # skor kualitas kode
uv tool install graphifyy    # graph kode
```
