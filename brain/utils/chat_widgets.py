"""Cards a tool hands to the chat page: places to pick from, a route on a map.

A tool saves what the card shows here and gets a short block back to put in its answer::

    ```tempat
    3f9c1a7b2e
    Buka di Google Maps: https://www.google.com/maps/search/...
    ```

The chat page reads the id on the first line and draws the card from ``/api/session/<chat>/widget/<id>``;
Telegram and the terminal show the lines after it. Cards belong to one chat (per-chat isolation) and go
when the chat is deleted.
"""

from __future__ import annotations

import json
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Any

from brain.config.paths import data_dir
from brain.utils.helpers import is_valid_session_id
from brain.utils.workspace_context import get_active_session

# The block's language names what the page draws.
FENCES = {"places": "tempat", "route": "rute"}
CHOICES = "pilihan"
LOCATION = "@lokasi"
_BLOCK = re.compile(r"^```(pilihan|tempat|rute)[ \t]*\n(.*?)^```[ \t]*$", re.M | re.S)
_ID = re.compile(r"^[0-9a-f]{10}$")
# The newest cards of a chat that stay; an older answer then shows its fallback lines.
KEEP_PER_CHAT = 200
MAX_BYTES = 600_000


def _folder(session_id: str) -> Path:
    return data_dir() / "widgets" / session_id


def save(kind: str, payload: dict[str, Any], fallback: list[str], session_id: str | None = None) -> str:
    """Store a card for the active chat and return the block the answer carries."""
    fence = FENCES[kind]
    session = session_id or get_active_session() or ""
    lines = [line.replace("`", "'").strip() for line in fallback if line and line.strip()]
    if not is_valid_session_id(session):
        # No chat to keep it in (a script, a test without a session): the text alone still reads well.
        return "\n".join(lines)
    body = json.dumps({"type": kind, "made": int(time.time()), **payload}, ensure_ascii=False)
    if len(body.encode()) > MAX_BYTES:
        raise ValueError(f"{kind} card is too large to show ({len(body)} characters)")
    folder = _folder(session)
    folder.mkdir(parents=True, exist_ok=True)
    widget_id = secrets.token_hex(5)
    tmp = folder / f"{widget_id}.json.tmp"
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(folder / f"{widget_id}.json")
    _prune(folder)
    return "\n".join([f"```{fence}", widget_id, *lines, "```"])


def _prune(folder: Path) -> None:
    cards = sorted(folder.glob("*.json"), key=lambda p: p.stat().st_mtime)
    for old in cards[:-KEEP_PER_CHAT]:
        old.unlink(missing_ok=True)


def load(session_id: str, widget_id: str) -> dict[str, Any] | None:
    """A chat's card, or None when the id is not one of its cards."""
    if not is_valid_session_id(session_id) or not _ID.match(widget_id or ""):
        return None
    path = _folder(session_id) / f"{widget_id}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def as_text(markdown: str) -> str:
    """The answer for a place that cannot draw cards (Telegram, the terminal): choices become a list, a card
    its fallback lines."""

    def plain(match: re.Match[str]) -> str:
        kind, body = match.group(1), match.group(2)
        lines = [line.strip() for line in body.splitlines() if line.strip()]
        if kind == CHOICES:
            return "\n".join("- " + ("Kirim lokasimu, atau tulis alamatnya" if line.lower() == LOCATION else line)
                             for line in lines)
        if lines and _ID.match(lines[0]):
            lines = lines[1:]
        return "\n\n".join(lines)

    return _BLOCK.sub(plain, markdown or "")


def forget(session_id: str) -> None:
    """Remove a deleted chat's cards."""
    if is_valid_session_id(session_id):
        shutil.rmtree(_folder(session_id), ignore_errors=True)
