"""Email and password per site, encrypted, for the assistant to log in with.

The user types them on a form of this app (``/browser/login``); they never pass through the chat or the model.
Each entry is sealed with AES-256-GCM (the site and email are the associated data, so an entry cannot be moved
to another site). The key is a random file next to the store, both owner-only (0600) in SquidWings' data
folder and listed in ``secret_stores`` so no command the agent runs may read them. This protects against the
store leaking through git, logs, backups of the checkout or the chat; like any keyring that opens at login, it
does not protect against another program running as the same user.

A secret is only typed into a page whose site belongs to the entry (``allowed``), so a look-alike page cannot
collect it.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from brain.config.paths import user_data_root

# A Google, Microsoft or Apple account logs in on its own domain whatever the site is.
SSO = {"google.com": ("accounts.google.com",), "microsoft.com": ("login.microsoftonline.com", "login.live.com"),
       "apple.com": ("appleid.apple.com",)}
_SECOND_LEVEL = {"co", "ac", "sch", "go", "or", "web", "my", "net", "com", "org", "edu", "gov", "mil", "biz", "ponpes", "desa"}
_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[A-Za-z]{2,24}$")
_lock = threading.Lock()


class LoginError(ValueError):
    """A login that cannot be saved or used, with the reason in words a person can act on."""


def folder() -> Path:
    return user_data_root() / "browser"


def store_path() -> Path:
    return folder() / "logins.json"


def key_path() -> Path:
    return folder() / "logins.key"


def site_of(host_or_url: str) -> str:
    """The registrable site of a host or URL: ``classroom.google.com`` -> ``google.com``, ``a.sch.id`` stays."""
    host = re.sub(r"^[a-z]+://", "", (host_or_url or "").strip().lower()).split("/")[0].split(":")[0].strip(".")
    if host == "localhost" or re.fullmatch(r"[\d.]+|\[?[0-9a-f:]+\]?", host):
        return host                       # an address, not a name: the whole of it is the site
    labels = [x for x in host.split(".") if x]
    if len(labels) <= 2:
        return ".".join(labels)
    if len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def _private_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)
    fresh = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    fd = os.open(fresh, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    os.replace(fresh, path)


def _key() -> bytes:
    path = key_path()
    if path.is_file():
        data = path.read_bytes()
        if len(data) == 32:
            return data
        raise LoginError("Kunci penyimpanan login rusak. Hapus folder browser di data SquidWings lalu simpan login lagi.")
    data = AESGCM.generate_key(bit_length=256)
    _private_write(path, data)
    return data


def _load() -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        data = json.loads(store_path().read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("entries"), dict):
            return data
    return {"version": 1, "entries": {}}


def _aad(site: str, email: str) -> bytes:
    return f"{site}\n{email}".encode()


def save(site: str, email: str, password: str) -> dict[str, str]:
    """Store (or replace) the login for ``site`` and ``email``. Returns the public view of the entry."""
    site, email = site_of(site), (email or "").strip()
    if not site or "." not in site:
        raise LoginError("Isi alamat situsnya, misalnya classroom.google.com.")
    if not _EMAIL.match(email) and not re.fullmatch(r"[^\s]{2,120}", email):
        raise LoginError("Isi email atau nama pengguna untuk situs ini.")
    if not password or len(password) > 512:
        raise LoginError("Isi password (paling panjang 512 karakter).")
    with _lock:
        data = _load()
        nonce = os.urandom(12)
        sealed = AESGCM(_key()).encrypt(nonce, json.dumps({"email": email, "password": password}).encode(), _aad(site, email))
        entry_id = re.sub(r"[^a-z0-9]+", "-", f"{site}-{email}".lower()).strip("-")[:120]
        data["entries"][entry_id] = {"site": site, "email": email, "nonce": base64.b64encode(nonce).decode(),
                                     "sealed": base64.b64encode(sealed).decode(), "updated": time.time()}
        _private_write(store_path(), json.dumps(data, indent=1).encode())
    return public_entry(entry_id, data["entries"][entry_id])


def public_entry(entry_id: str, entry: dict[str, Any]) -> dict[str, str]:
    email = str(entry.get("email", ""))
    name, _, domain = email.partition("@")
    shown = f"{name[:2]}***@{domain}" if domain else f"{email[:2]}***"
    return {"id": entry_id, "site": str(entry.get("site", "")), "email": shown,
            "updated": time.strftime("%Y-%m-%d %H:%M", time.localtime(float(entry.get("updated") or 0)))}


def entries() -> list[dict[str, str]]:
    return [public_entry(k, v) for k, v in sorted(_load()["entries"].items())]


def find(host_or_url: str, email_hint: str = "") -> list[str]:
    """Ids of the logins usable on this page's site (an account's SSO domain counts as its site)."""
    page = site_of(host_or_url)
    host = re.sub(r"^[a-z]+://", "", (host_or_url or "").lower()).split("/")[0]
    out = []
    for entry_id, entry in _load()["entries"].items():
        usable = allowed(entry["site"], host) or entry["site"] == page
        if usable and (not email_hint or email_hint.lower() in entry["email"].lower()):
            out.append(entry_id)
    return out


def allowed(entry_site: str, host: str) -> bool:
    """Whether a secret saved for ``entry_site`` may be typed on a page at ``host``."""
    host = (host or "").lower().split(":")[0]
    if site_of(host) == entry_site:
        return True
    # A site that logs in with a big account (Classroom with Google) shows the account's own login page.
    return any(host == sso or host.endswith("." + sso) for sso in SSO.get(entry_site, ()))


def secret(entry_id: str, field: str) -> tuple[str, str]:
    """``(site, value)`` of ``field`` ("email" or "password") for typing into a page. Never returned to the model."""
    if field not in ("email", "password"):
        raise LoginError("field harus email atau password.")
    entry = _load()["entries"].get(entry_id)
    if not entry:
        raise LoginError("Login itu tidak ada lagi. Minta pengguna menyimpannya lewat formulir login.")
    try:
        plain = AESGCM(_key()).decrypt(base64.b64decode(entry["nonce"]), base64.b64decode(entry["sealed"]),
                                       _aad(entry["site"], entry["email"]))
    except Exception as exc:     # the library raises its own InvalidTag; any failure means the same to the user
        raise LoginError("Login tersimpan tidak bisa dibuka (kunci berubah atau data rusak). Simpan lagi lewat formulir.") from exc
    return entry["site"], json.loads(plain)[field]


def delete(entry_id: str) -> bool:
    with _lock:
        data = _load()
        if data["entries"].pop(entry_id, None) is None:
            return False
        _private_write(store_path(), json.dumps(data, indent=1).encode())
    return True
