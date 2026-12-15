# Add-on trading

Panel `/trading`, jembatan EA MT4, adapter MT5, model kuant, LLM analyst, simulasi, dan tool chat trading (program Rust: baca akun, order, close, SL/TP, putus koneksi, auto trade, lab). Mati bawaan.

## Pasang

```bash
python main.py addon install trading
```

Perintah ini memasang `requirements.txt` add-on ini (torch, dan MetaTrader5 khusus Windows), membangun program tool chat dengan cargo, menyalakan add-on, lalu menampilkan langkah manual untuk OS kamu. Restart `python main.py web` sesudahnya.

## Langkah manual

| OS | Yang perlu dilakukan sendiri |
|---|---|
| Windows | Pasang MetaTrader 4/5 dari broker. MT4: salin `mt4/Mt4Bridge.mq4` ke `MQL4/Experts`, compile, izinkan WebRequest ke `http://127.0.0.1` |
| Linux | MT4 lewat Wine (`sudo apt install wine64`), compile EA dengan `metaeditor.exe`, buka port 80 sekali: `sudo sysctl -w net.ipv4.ip_unprivileged_port_start=80` |
| macOS | MT4 lewat Wine atau CrossOver (`brew install --cask wine-stable`), compile EA, izinkan WebRequest |

Daftar lengkapnya ada di `addon.json` (`manual`), dan panduan fitur di [docs/trading.md](../../docs/trading.md). Pengaturan ada di `env.enterprise.example`.

## Isi folder

| Folder | Isi |
|---|---|
| `quant/` | model kuant, model candle (`candle_boost` di Rust, besar atau cepat; `candle_lm` GPT yang belajar dari tebakan out-of-fold-nya), simulasi, auto trade, dan lab latihan: `freedata` (data gratis), `tournament` (latih banyak kandidat, buang yang lemah), `rollback` (uji mundur, simpan bobot yang untung), `ensemble` (suara berbobot), `autotrain` (latihan otomatis), `rust_trader` (pohon Rust yang dipilih dari untung uji mundur, dengan pembanding dan untung sejak dilatih; menuntut 10 transaksi paling banyak 3 rugi dengan peluang menang yang dikalibrasi; pencariannya tak berhenti: tiap 15 menit satu putaran dengan setelan acak baru, dan t ujian yang dituntut naik bila banyak setelan diuji pada ujian yang sama), `candle_features` (prakiraan candle AI sebagai kolom untuk `rust_trader`), `pipeline` (prosedur sampai GPT), `tradereview` (LLM membaca trade pengguna), `council` (dewan 12 analis LLM dengan Claude sebagai guru: suara berbobot di setiap bar tutup, kursi yang berbeda dari kunci Claude dilatih ulang tiap bar, 24 buku learning rate, diikuti sebagai simulasi, order asli hanya setelah lolos 10/3) |
| `mt4/` | EA bridge untuk MetaTrader 4 |
| `web/` | API (`quant_api`, `mt4_bridge`, `mt5_api`), server port 80, halaman panel (`web/static/`) |
| `rust/` | program `trading`: tool chat agent (`trading_snapshot`, order, close, SL/TP, koneksi, auto trade, simulasi, lab), dibangun ke `bin/`; aksi ke akun menunggu ya dari pengguna ([docs/trading.md](../../docs/trading.md#agent-chat-dan-data-trading)) |
| `tools/` | kalkulator risiko untuk agent |
| `skills/` | skill `analis-trading` |
| `data/` | jurnal, histori candle, bobot model (tidak ikut Git) |

Matikan lagi dengan `python main.py addon remove trading`. File dan data tetap.
