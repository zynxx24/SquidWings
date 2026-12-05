"""Programs fetched from their own GitHub releases into the user's bin folder: no sudo, and only when the
file's SHA-256 matches the digest GitHub lists for that release asset.

Used for cloudflared (the Cloudflare tunnel behind ``--tunnel`` and ``preview_url``): the official binary for
this system and processor goes to ``~/.local/bin`` (``cloudflared.exe`` on Windows; macOS gets the ``.tgz``,
unpacked). The file is written next to its place and moved in at once, so a cut download never leaves half a
program behind, and a running cloudflared keeps its old file until it restarts.
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import os
import platform
import re
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from pathlib import Path

import httpx

_API = "https://api.github.com/repos/{repo}/releases/latest"
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_MAX_BYTES = 300 * 1024 * 1024
_ARCH = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64", "armv7l": "arm", "armv6l": "arm",
         "i686": "386", "i386": "386", "x86": "386"}


class FetchError(RuntimeError):
    """The program could not be fetched or did not match its digest; the message says why, in Indonesian."""


@dataclass(frozen=True)
class Release:
    tag: str
    asset: str
    url: str
    sha256: str


def user_bin() -> Path:
    """Where fetched programs go: ``~/.local/bin`` (also on Windows, where tunnel.py looks for them)."""
    return Path.home() / ".local" / "bin"


def cloudflared_asset(system: str | None = None, machine: str | None = None) -> str:
    """The cloudflared release asset for this system, or "" when Cloudflare builds none for it."""
    system = (system or sys.platform).lower()
    arch = _ARCH.get((machine or platform.machine()).lower(), "")
    if not arch:
        return ""
    if system.startswith("linux"):
        return f"cloudflared-linux-{arch}"
    if system == "darwin" and arch in {"amd64", "arm64"}:
        return f"cloudflared-darwin-{arch}.tgz"
    if system in {"win32", "windows", "cygwin"} and arch in {"amd64", "386"}:
        return f"cloudflared-windows-{arch}.exe"
    return ""


def latest(repo: str, asset: str, client: httpx.Client | None = None) -> Release:
    """The newest release's ``asset`` of GitHub ``repo``, with the SHA-256 GitHub lists for it."""
    own = client is None
    client = client or httpx.Client(timeout=_TIMEOUT, follow_redirects=True)
    try:
        response = client.get(_API.format(repo=repo), headers={"Accept": "application/vnd.github+json"})
        if response.status_code in {403, 429}:
            raise FetchError("GitHub menolak sementara (batas permintaan). Coba lagi beberapa menit lagi.")
        response.raise_for_status()
        data = response.json()
    except httpx.HTTPError as exc:
        raise FetchError(f"Tidak bisa membaca rilis {repo} di GitHub ({type(exc).__name__}). Cek internet.") from None
    finally:
        if own:
            client.close()
    found = next((a for a in data.get("assets") or [] if a.get("name") == asset), None)
    if found is None:
        raise FetchError(f"Rilis terbaru {repo} tidak punya {asset}.")
    digest = str(found.get("digest") or "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest):
        raise FetchError(f"GitHub tidak mencantumkan SHA-256 untuk {asset}, jadi tidak dipasang.")
    return Release(str(data.get("tag_name") or ""), asset, str(found["browser_download_url"]), digest[7:])


def download(release: Release, client: httpx.Client | None = None) -> bytes:
    """The asset's bytes, refused unless their SHA-256 is the listed one."""
    own = client is None
    client = client or httpx.Client(timeout=_TIMEOUT, follow_redirects=True)
    digest = hashlib.sha256()
    chunks: list[bytes] = []
    size = 0
    try:
        with client.stream("GET", release.url) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(1 << 20):
                size += len(chunk)
                if size > _MAX_BYTES:
                    raise FetchError(f"{release.asset} lebih besar dari {_MAX_BYTES >> 20} MB; dibatalkan.")
                digest.update(chunk)
                chunks.append(chunk)
    except httpx.HTTPError as exc:
        raise FetchError(f"Unduhan {release.asset} terputus ({type(exc).__name__}). Coba lagi.") from None
    finally:
        if own:
            client.close()
    if digest.hexdigest() != release.sha256:
        raise FetchError(f"SHA-256 {release.asset} tidak cocok dengan yang dicantumkan GitHub; file dibuang.")
    return b"".join(chunks)


def unpack_tgz(data: bytes, member: str) -> bytes:
    """One regular file of a .tgz, found by its base name (no path from the archive is ever used)."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        for item in archive.getmembers():
            if item.isfile() and Path(item.name).name == member:
                handle = archive.extractfile(item)
                if handle is not None:
                    return handle.read()
    raise FetchError(f"{member} tidak ada di dalam arsip.")


def place(data: bytes, name: str, folder: Path | None = None) -> Path:
    """Write ``data`` as the program ``name`` in ``folder``: executable, moved in at once."""
    folder = folder or user_bin()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    handle, temp = tempfile.mkstemp(prefix=f".{name}-", dir=folder)
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.chmod(temp, 0o755)
        os.replace(temp, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    return target


def install_cloudflared(folder: Path | None = None, client: httpx.Client | None = None) -> tuple[Path, str]:
    """The newest official cloudflared, checked, in the user's bin folder. Returns its path and release tag."""
    asset = cloudflared_asset()
    if not asset:
        raise FetchError(f"Cloudflare tidak membuat cloudflared untuk {sys.platform} {platform.machine()}.")
    release = latest("cloudflare/cloudflared", asset, client)
    data = download(release, client)
    if asset.endswith(".tgz"):
        data = unpack_tgz(data, "cloudflared")
    name = "cloudflared.exe" if asset.endswith(".exe") else "cloudflared"
    return place(data, name, folder), release.tag


__all__ = ["FetchError", "Release", "cloudflared_asset", "download", "install_cloudflared", "latest", "place",
           "unpack_tgz", "user_bin"]
