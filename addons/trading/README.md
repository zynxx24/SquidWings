# Add-on trading

Halaman `/trading` dengan satu tombol Start/Stop: model Rust dan dewan 12 analis memutuskan setiap bar tutup, mulai dari trade uji. Termasuk jembatan EA MT4, adapter MT5, dan tool chat trading (program Rust). Mati bawaan.

## Pasang

```bash
python main.py addon install trading
```

Perintah ini memasang `requirements.txt` add-on ini (MetaTrader5 khusus Windows), membangun program tool chat dengan cargo, menyalakan add-on, lalu menampilkan langkah manual untuk OS kamu. Restart `python main.py web` sesudahnya.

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
| `quant/` | `ai_trading` (alur Start/Stop, keputusan, trade uji, syarat 10/3), `ai_orders` (order sungguhan dan batasnya), `trade_court` (sidang hasil 12 kursi, pemangkasan aturan), `trade_teacher` (5W1H Claude dan perbandingannya), `council` + `evidence` (dewan dan buktinya), `market_view` + `memory` (pandangan pasar), `rust_trader` (model Rust), `candle_boost` (model candle Rust), `autotrain` (latihan otomatis), `freedata` (data gratis), dan ukuran pasarnya (`levels`, `cycles`, `regime`, `daily`, `riskmath`) |
| `mt4/` | EA bridge untuk MetaTrader 4 |
| `web/` | API (`quant_api`, `mt4_bridge`, `mt5_api`), server port 80, halaman (`web/static/`) |
| `rust/` | program `trading`: tool chat agent (`trading_snapshot`, order, close, SL/TP, koneksi, AI trading), dibangun ke `bin/`; aksi ke akun menunggu ya dari pengguna ([docs/trading.md](../../docs/trading.md#agent-chat)) |
| `tools/` | kalkulator risiko untuk agent |
| `skills/` | skill `analis-trading` |
| `data/` | trade uji, jurnal, histori candle, model (tidak ikut Git) |

Matikan lagi dengan `python main.py addon remove trading`. File dan data tetap.
