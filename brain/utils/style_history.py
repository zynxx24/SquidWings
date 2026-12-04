"""Which looks were used lately, across every chat, so a new chat does not get the same design again.

Unlike most state (see per-session isolation), this is shared on purpose: the point is that
two chats asking for "a landing page" or "slides" come out different. Only style names are
kept, per medium (web, slides, image, video, document, office), the last ``KEEP`` of each.

The file is read and written by the Rust core (``rust/core/src/style_history.rs``); this module finds it.
``STYLE_HISTORY_FILE`` moves the file; tests point it at a temporary folder.
"""

from __future__ import annotations

import os
from pathlib import Path

from brain.utils import rust_core

KEEP = 10


def path() -> Path:
    override = os.getenv("STYLE_HISTORY_FILE", "").strip()
    if override:
        return Path(override)
    from brain.config.settings import get_settings

    return get_settings().project_root / ".agent_memory" / "style_history.json"


def recent(medium: str) -> list[str]:
    """Oldest first."""
    return rust_core.core().harness.style_recent(str(path()), medium)


def remember(medium: str, name: str) -> None:
    """Note ``name`` as the newest look for ``medium``. A read-only disk only costs the variety, never the request."""
    rust_core.core().harness.style_remember(str(path()), medium, name)
