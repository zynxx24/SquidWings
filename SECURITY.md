# Keamanan

*Report security holes privately through [GitHub's private report](https://github.com/zynxx24/SquidWings/security/advisories/new), not in a public issue. Indonesian or English are both fine.*

## Melaporkan celah

Pakai **[laporan privat GitHub](https://github.com/zynxx24/SquidWings/security/advisories/new)** (tab Security, "Report a vulnerability"). Jangan buka issue publik untuk celah yang belum diperbaiki.

Sertakan, sebisanya:

- apa yang bisa dilakukan penyerang dan dari mana (komputer ini, jaringan, link tunnel, isi dari web atau file);
- langkah untuk mengulanginya, dengan versi (`git rev-parse --short HEAD`) dan sistem operasi;
- log atau tangkapan layar, **tanpa** API key, token, atau data orang lain.

## Yang tercakup

Aplikasi (web, terminal, bot Telegram), gateway Go, add-on di `addons/`, dan situs squidwings.pages.dev. Perbaikan masuk ke branch `main`; yang didukung hanya versi terbaru.

Beberapa hal memang pilihan pengaturan, bukan celah: `REMOTE_PIN=off` membuka akses tanpa PIN, `SANDBOX_MODE=off` menjalankan perintah tanpa isolasi, dan sandbox punya akses internet secara bawaan (`SANDBOX_NETWORK=false` mematikannya).
