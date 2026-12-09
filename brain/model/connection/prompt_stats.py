"""What one model request is made of, and how much of its front equals the chat's previous request.

Measured locally, before the request leaves, so it does not depend on whether a provider reports
cached tokens (several proxies report none). Two numbers per request:

* ``parts``: characters per part of the prompt: tools, system, riwayat (earlier turns), catatan
  (the harness's per-turn notes), pesan_user, kerja_giliran (this turn's tool calls and results).
* ``reused``: characters at the front that are byte-for-byte the same as the chat's previous request
  to the same model, counted in whole items (the tool list, then message by message). That is the most
  a provider's prefix cache can serve, and it is the part the harness controls.

Each request's shape is kept for its chat (``recent``) and handed to the usage log through a context
variable (``current``), which stores ``est_input`` and ``reused`` next to the provider's own counts.
``PROMPT_STATS=off`` turns it off. Token figures are estimates: characters / 4.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from contextvars import ContextVar
from dataclasses import asdict, dataclass, field
from typing import Any

from brain.utils import cache

CHARS_PER_TOKEN = 4
RECENT_PER_CHAT = 30
NOTES_HEAD = "[Catatan harness untuk giliran ini."   # brain/harness/turn_notes.HEAD starts like this
NOTES_TAIL = "[Akhir catatan harness]"

_LAST = cache.cache("prompt_shape_last", max_entries=512, ttl=6 * 3600)
_RECENT = cache.cache("prompt_shape_recent", max_entries=512, ttl=24 * 3600)
_current: ContextVar[Shape | None] = ContextVar("prompt_shape", default=None)


@dataclass
class Shape:
    model: str
    session: str
    parts: dict[str, int] = field(default_factory=dict)
    total: int = 0
    reused: int = 0
    images: int = 0
    first: bool = True          # no earlier request of this chat to this model to compare with
    ts: float = 0.0

    @property
    def est_tokens(self) -> int:
        return -(-self.total // CHARS_PER_TOKEN)

    @property
    def reused_tokens(self) -> int:
        return self.reused // CHARS_PER_TOKEN

    @property
    def reused_pct(self) -> float:
        return round(self.reused / self.total * 100, 1) if self.total else 0.0

    def as_dict(self) -> dict[str, Any]:
        out = asdict(self)
        out.update(est_tokens=self.est_tokens, reused_tokens=self.reused_tokens, reused_pct=self.reused_pct,
                   parts_tokens={k: -(-v // CHARS_PER_TOKEN) for k, v in self.parts.items()})
        return out


def enabled() -> bool:
    return os.getenv("PROMPT_STATS", "on").strip().lower() not in {"0", "off", "false", "no"}


def _text(content: Any) -> tuple[str, int]:
    """The text of a message's content, and how many images it carries."""
    if isinstance(content, str):
        return content, 0
    if not isinstance(content, list):
        return ("" if content is None else str(content)), 0
    texts: list[str] = []
    images = 0
    for part in content:
        if not isinstance(part, dict):
            texts.append(str(part))
        elif part.get("type") == "text":
            texts.append(str(part.get("text") or ""))
        else:
            images += 1
            url = (part.get("image_url") or {}).get("url") if isinstance(part.get("image_url"), dict) else ""
            texts.append(f"<{part.get('type')}:{hashlib.blake2b(str(url).encode(), digest_size=8).hexdigest()}>")
    return "".join(texts), images


def _item(message: dict[str, Any]) -> tuple[str, int, str, int]:
    """(digest, size in characters, text, images) of one message. Cache marks do not count: they are not prompt text."""
    text, images = _text(message.get("content"))
    extra = ""
    if message.get("tool_calls"):
        extra = json.dumps(message["tool_calls"], sort_keys=True, ensure_ascii=False, default=str)
    key = json.dumps([message.get("role"), text, extra, message.get("tool_call_id") or "", message.get("name") or ""],
                     ensure_ascii=False)
    return hashlib.blake2b(key.encode("utf-8", "replace"), digest_size=16).hexdigest(), len(text) + len(extra), text, images


def _anchor(messages: list[dict[str, Any]]) -> int:
    """Index of this turn's user message: the one carrying the harness notes, else the last user message."""
    last_user = -1
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.get("role") != "user":
            continue
        if last_user < 0:
            last_user = index
        if NOTES_HEAD in _text(message.get("content"))[0][:200]:
            return index
    return last_user


def measure(model: str, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None,
            session: str = "") -> Shape:
    """The shape of one request; compared with, then stored as, the chat's previous request to ``model``."""
    shape = Shape(model=model, session=session, ts=time.time())
    parts = dict.fromkeys(("tools", "system", "riwayat", "catatan", "pesan_user", "kerja_giliran"), 0)
    items: list[tuple[str, int]] = []
    tools_text = json.dumps(tools or [], sort_keys=True, ensure_ascii=False, default=str) if tools else ""
    parts["tools"] = len(tools_text)
    items.append((hashlib.blake2b(tools_text.encode(), digest_size=16).hexdigest(), len(tools_text)))
    anchor = _anchor(messages)
    for index, message in enumerate(messages):
        digest, size, text, images = _item(message)
        items.append((digest, size))
        shape.images += images
        if message.get("role") in ("system", "developer"):
            parts["system"] += size
        elif anchor < 0 or index < anchor:
            parts["riwayat"] += size
        elif index > anchor:
            parts["kerja_giliran"] += size
        else:
            notes = 0
            if text.startswith(NOTES_HEAD) and NOTES_TAIL in text:
                end = text.index(NOTES_TAIL) + len(NOTES_TAIL)
                notes = end + len(text[end:]) - len(text[end:].lstrip("\n"))   # its blank line belongs to it
            parts["catatan"] += notes
            parts["pesan_user"] += size - notes
    shape.parts = parts
    shape.total = sum(size for _, size in items)
    if session:
        key = (session, model)
        previous: list[tuple[str, int]] = _LAST.get(key) or []
        shape.first = not previous
        for (now_digest, size), (then_digest, _) in zip(items, previous, strict=False):
            if now_digest != then_digest:
                break
            shape.reused += size
        _LAST.set(key, items)
        recent: list[dict[str, Any]] = list(_RECENT.get((session,)) or [])
        recent.append(shape.as_dict())
        _RECENT.set((session,), recent[-RECENT_PER_CHAT:])
    return shape


def begin(shape: Shape | None) -> None:
    """Make ``shape`` the request in flight for this task, for the usage log."""
    _current.set(shape)


def current() -> Shape | None:
    return _current.get()


def recent(session: str) -> list[dict[str, Any]]:
    """This chat's latest request shapes, oldest first."""
    return list(_RECENT.get((session,)) or []) if session else []


__all__ = ["Shape", "measure", "begin", "current", "recent", "enabled", "CHARS_PER_TOKEN"]
