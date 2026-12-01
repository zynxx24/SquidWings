"""Files picked in the web chat wait here until the message is sent; only then are they read.

Picking a file used to read it on the spot (text, images, OCR), before the user had even sent the
message: a slow pick, a page that had to stay open, and work thrown away when the chip was removed.
Now ``/api/upload`` only checks the file and keeps it here under a random token. The message carries
``<file name="..." pending="TOKEN"></file>``, and the chat turn reads the file on the server
(web/server.py ``_read_pending``), where a phone going to sleep no longer matters.

The token is 32 hex characters checked before any path is built, so a message cannot point at another
file. Files are kept at most ``TTL_S`` and ``MAX_TOTAL_BYTES`` in all, oldest dropped first.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from brain.config import paths

TTL_S = 6 * 3600
MAX_TOTAL_BYTES = 512 * 1024 * 1024
TOKEN = re.compile(r"^[0-9a-f]{32}$")
# The block the browser puts in the message for a file still waiting.
BLOCK = re.compile(r'<file name="([^"]*)" pending="([0-9a-f]{32})">\s*</file>')

_lock = threading.Lock()


def folder() -> Path:
    return paths.data_dir() / "uploads-pending"


def put(name: str, data: bytes) -> str:
    """Keep one file; the token that takes it back."""
    token = secrets.token_hex(16)
    with _lock:
        _prune(len(data))
        place = folder() / token
        place.mkdir(parents=True, exist_ok=True)
        (place / "data").write_bytes(data)
        (place / "meta.json").write_text(json.dumps({"name": name, "size": len(data), "at": time.time()}),
                                         encoding="utf-8")
    return token


def take(token: str) -> tuple[str, bytes] | None:
    """The file kept under this token, removed from the queue. None when it is gone or never was."""
    if not TOKEN.match(token):
        return None
    with _lock:
        place = folder() / token
        try:
            meta = json.loads((place / "meta.json").read_text(encoding="utf-8"))
            data = (place / "data").read_bytes()
        except (OSError, ValueError):
            return None
        finally:
            shutil.rmtree(place, ignore_errors=True)
    return str(meta.get("name") or "file"), data


def _prune(incoming: int) -> None:
    """Drop files past their time, then the oldest until the new one fits."""
    root = folder()
    if not root.is_dir():
        return
    kept: list[tuple[float, int, Path]] = []
    now = time.time()
    for place in root.iterdir():
        try:
            meta = json.loads((place / "meta.json").read_text(encoding="utf-8"))
            at, size = float(meta["at"]), int(meta["size"])
        except (OSError, ValueError, KeyError, TypeError):
            shutil.rmtree(place, ignore_errors=True)
            continue
        if now - at > TTL_S:
            shutil.rmtree(place, ignore_errors=True)
        else:
            kept.append((at, size, place))
    total = sum(size for _, size, _ in kept) + incoming
    for _, size, place in sorted(kept):
        if total <= MAX_TOTAL_BYTES:
            break
        shutil.rmtree(place, ignore_errors=True)
        total -= size
