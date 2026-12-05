"""The owner's Telegram, proven to the page opened inside it (a Mini App).

Telegram gives a page opened from a bot's web-app button ``initData``, signed with the bot's token; the Rust
core checks the signature (rust/core/src/webapp.rs). When the data names the owner (Kredensial
``telegram_chat_id``) and is at most a day old, the server gives the page a cookie of its own for 12 hours.
With it the owner opens, from the phone, what otherwise opens only on this computer: the Terminal panel,
to type a sudo password the agent's command is waiting for.

* The cookie is ``<expiry>.<HMAC(secret, "tg:" + expiry)>``: HttpOnly, Secure, SameSite=Strict, so another
  site can never send it, and the web edge refuses foreign origins anyway (brain/security/web_access.py).
* The secret lives in data/telegram_webapp.json (mode 600), made on first use.
* A wrong signature, another Telegram user, or data older than a day gets nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

from brain.config import credentials, paths

COOKIE = "squidwings_tg"
MAX_AGE_S = 12 * 3600
INIT_MAX_AGE_S = 24 * 3600

_lock = threading.Lock()


def _file() -> Path:
    return paths.data_dir() / "telegram_webapp.json"


def _secret() -> bytes:
    """The cookie's signing key, made once."""
    path = _file()
    with _lock:
        with contextlib.suppress(OSError, ValueError, TypeError):
            return bytes.fromhex(json.loads(path.read_text(encoding="utf-8"))["secret"])
        secret = secrets.token_hex(32)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"secret": secret}), encoding="utf-8")
        with contextlib.suppress(OSError):
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
        return bytes.fromhex(secret)


def _sign(expiry: int) -> str:
    return hmac.new(_secret(), f"tg:{expiry}".encode(), hashlib.sha256).hexdigest()


def owner(init_data: str, now: float | None = None) -> tuple[bool, str]:
    """Whether ``init_data`` is Telegram's signed word that the owner opened this page; the reason when not."""
    from brain.utils import rust_core, telegram_webview

    token = str(credentials.get("telegram_bot_token") or "")
    chat = telegram_webview.owner_chat()
    if not token or not chat:
        return False, "Telegram belum disiapkan: isi bot token dan chat id pemilik di Tim agent > Kredensial."
    clock = int(time.time() if now is None else now)
    user, why = rust_core.core().terminal.verify_webapp(init_data or "", token, clock, INIT_MAX_AGE_S)
    if user is None:
        return False, why
    if str(user) != chat:
        return False, "akun Telegram ini bukan pemilik SquidWings"
    return True, ""


def issue(now: float | None = None) -> str:
    expiry = int(time.time() if now is None else now) + MAX_AGE_S
    return f"{expiry}.{_sign(expiry)}"


def valid(value: str | None, now: float | None = None) -> bool:
    if not value or "." not in value:
        return False
    raw_expiry, signature = value.split(".", 1)
    if not raw_expiry.isdigit() or int(raw_expiry) < (time.time() if now is None else now):
        return False
    return hmac.compare_digest(_sign(int(raw_expiry)), signature)


__all__ = ["COOKIE", "INIT_MAX_AGE_S", "MAX_AGE_S", "issue", "owner", "valid"]
