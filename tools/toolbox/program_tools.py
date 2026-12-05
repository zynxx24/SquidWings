"""Programs the tools and skills need, checked and installed without sudo (brain/utils/toolkit.py).

* ``programs_status``: every program the app knows, whether it is there, its version, how to install it.
* ``program_install``: install one (or ``all`` that are missing) with Homebrew, winget for the user, pip, npm,
  or the official GitHub build checked against its SHA-256 (cloudflared). Never asks for a password, so it
  works from Telegram as well.
"""

from __future__ import annotations

import asyncio
from typing import Any

from brain.utils import toolkit

from .catalog import group, param, spec

group("programs", "Programs on this machine: check and install without sudo",
      "install, pasang, instal, belum terpasang, not installed, command not found, perintah tidak ditemukan, "
      "apt install, apt-get, sudo apt, brew install, winget, dependency, dependensi, program, aplikasi terminal, "
      "cloudflared, tunnel, tesseract, ocr, pandoc, imagemagick, exiftool, metadata foto, jq, sqlite, github cli, "
      "uipro, aislop, graphify, forma, ffmpeg, yt-dlp, node, deno")


@spec("programs_status", "Every program the tools and skills use (ffmpeg, yt-dlp, whisper, Node, cloudflared, "
      "Tesseract, Pandoc, ImageMagick, ExifTool, jq, SQLite, GitHub CLI, uipro, aislop, graphify, forma, Homebrew): "
      "installed or not, version, and how to install what is missing. Check it before saying a program is missing.",
      "programs", [], keywords="cek program, program apa saja, yang terpasang, versi program", lead=True)
async def programs_status() -> dict[str, Any]:
    entries = await asyncio.to_thread(toolkit.status)
    return {"ok": True, "programs": entries, "missing": [e["key"] for e in entries if not e["ready"]]}


@spec("program_install", "Install a program without sudo (no password, works from Telegram): Homebrew, winget for "
      "this user, pip, npm, or the official GitHub build checked against its SHA-256 (cloudflared). Use it instead "
      "of 'sudo apt install'. name: a key from programs_status (cloudflared, tesseract, pandoc, imagemagick, "
      "exiftool, jq, sqlite, gh, ffmpeg, node...), an apt package name (tesseract-ocr), or 'all' for everything "
      "missing.",
      "programs", [param("name", description="Program key, apt package name, or 'all'.")],
      keywords="pasang program, install program, install tanpa sudo, tesseract-ocr, cloudflared install", lead=True,
      network=True, read_only=False)
async def program_install(name: str) -> dict[str, Any]:
    wanted = (name or "").strip().lower()
    if wanted == "all":
        keys = [e["key"] for e in await asyncio.to_thread(toolkit.status) if not e["ready"] and e["key"] != "homebrew"]
    else:
        key = wanted if wanted in toolkit.BY_KEY else toolkit.SYSTEM_PACKAGES.get(wanted, "")
        if not key:
            return {"ok": False, "error": f"'{name}' tidak dikenal. Pilih: {', '.join(toolkit.BY_KEY)}, atau 'all'."}
        keys = [key]
    results = []
    for key in keys:
        found = await asyncio.to_thread(toolkit.BY_KEY[key].probe)
        if found is not None and wanted != "all":
            results.append({"ok": True, "key": key, "version": found.version, "note": "sudah terpasang"})
            continue
        results.append(await asyncio.to_thread(toolkit.install, key))
    return {"ok": all(r["ok"] for r in results), "results": results,
            "note": "" if results else "Semua program sudah terpasang."}
