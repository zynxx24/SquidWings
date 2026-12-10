# Berkontribusi

*Contributions are welcome. Code and comments are in English; the interface, prompts and docs are in Indonesian. Run `bash scripts/check_all.sh` before opening a pull request.*

## Lapor bug atau usul fitur

Pakai templat di [Issues](https://github.com/zynxx24/SquidWings/issues/new/choose). Celah keamanan dilaporkan privat, lihat [SECURITY.md](SECURITY.md).

## Menyiapkan kode

```bash
git clone https://github.com/zynxx24/SquidWings.git
cd SquidWings
./linux.sh setup                       # Windows: windows.bat setup
git config squidwings.dev true         # launcher tidak menarik dari GitHub di checkout ini
./linux.sh --no-update
```

Peta kode ada di [README](README.md#-struktur) dan `README.md` di setiap folder.

## Sebelum membuka pull request

1. Tambahkan tes untuk logika baru (tes harus offline, lihat `tests/conftest.py`).
2. Jalankan `bash scripts/check_all.sh` sampai lulus: ruff, mypy, pytest, Go, dan Rust. CI memakai rustc 1.96.0; versi lebih baru bisa menambah peringatan clippy.
3. Catat perubahan yang terlihat pengguna di [docs/CHANGELOG.md](docs/CHANGELOG.md).
4. Teks untuk pengguna dalam bahasa Indonesia yang lugas, tanpa tanda em dash.
5. Jangan pernah commit `.env`, `data/`, `workspace/`, `vault/`, atau riwayat chat.

Dengan mengirim pull request, kamu setuju kontribusimu dilisensikan di bawah [AGPL-3.0-only](LICENSE). Ikuti juga [Kode Etik](CODE_OF_CONDUCT.md).
