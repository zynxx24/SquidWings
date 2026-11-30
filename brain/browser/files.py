"""Find the file a task names, in any of the user's folders.

The walk starts at the home folder and at the chats' folders (they live under a hidden data folder). It skips
hidden folders, build and package folders, SquidWings' secret stores and every browser profile, and it stops
after a fixed number of entries or seconds, so a huge disk answers with what it found so far.
"""

from __future__ import annotations

import contextlib
import os
import re
import time
from pathlib import Path
from typing import Any

from brain.config.paths import secret_stores, user_data_root

SKIP_DIRS = frozenset({"node_modules", "__pycache__", "venv", ".venv", "site-packages", "dist-packages", "build", "dist",
                       "target", "vendor", "snap", "proc", "sys", "AppData", "Library", "$RECYCLE.BIN", "proxies",
                       "renders-cache"})
MAX_ENTRIES = 300_000
MAX_SECONDS = 8.0


def _roots() -> list[Path]:
    override = os.getenv("SQ_FILE_ROOTS", "").strip()
    if override:
        return [Path(p) for p in override.split(os.pathsep) if p]
    roots = [Path.home(), user_data_root() / "workspace"]
    return [r for r in roots if r.is_dir()]


def _blocked() -> list[Path]:
    blocked = [user_data_root() / "browser"]
    with contextlib.suppress(Exception):
        blocked += secret_stores()
    from .profiles import chrome_roots

    blocked += chrome_roots()
    return [b.resolve() for b in blocked]


def _kinds(types: str) -> set[str]:
    """".pdf,.docx", "pdf docx" or "image/*" style lists to a set of extensions ('' = any)."""
    out: set[str] = set()
    for part in re.split(r"[\s,]+", (types or "").lower()):
        part = part.strip()
        if not part or part.endswith("/*"):
            out |= {"image/*": {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic"},
                    "video/*": {".mp4", ".mov", ".webm", ".mkv"}, "audio/*": {".mp3", ".wav", ".m4a", ".ogg"}}.get(part, set())
            continue
        out.add(part if part.startswith(".") else f".{part}")
    return out


def _words(text: str) -> list[str]:
    return [w for w in re.split(r"[^a-z0-9]+", text.lower()) if len(w) >= 2]


def search(query: str, types: str = "", limit: int = 5) -> dict[str, Any]:
    """Files whose names fit ``query`` (and whose extension is in ``types``), best first."""
    wanted = _words(query)
    kinds = _kinds(types)
    if not wanted and not kinds:
        return {"files": [], "note": "Sebutkan nama atau jenis filenya."}
    blocked = _blocked()
    started, seen, found = time.monotonic(), 0, []
    stack = [r.resolve() for r in _roots()]
    visited: set[Path] = set()
    complete = True
    while stack:
        folder = stack.pop()
        if folder in visited or any(folder == b or folder.is_relative_to(b) for b in blocked):
            continue
        visited.add(folder)
        try:
            entries = list(os.scandir(folder))
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > MAX_ENTRIES or time.monotonic() - started > MAX_SECONDS:
                complete = False
                stack.clear()
                break
            name = entry.name
            if name.startswith("."):
                continue
            try:
                if entry.is_dir(follow_symlinks=False):
                    if name not in SKIP_DIRS:
                        stack.append(Path(entry.path))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            stem, ext = os.path.splitext(name)
            if kinds and ext.lower() not in kinds:
                continue
            have = _words(stem)
            hits = sum(1 for w in wanted if any(h.startswith(w) or w in h for h in have))
            if wanted and not hits:
                continue
            with contextlib.suppress(OSError):
                stat = entry.stat()
                found.append((hits / max(1, len(wanted)), stat.st_mtime, entry.path, stat.st_size))
    found.sort(key=lambda item: (-item[0], -item[1]))
    files, real = [], set()
    for score, mtime, path, size in found:
        same = os.path.realpath(path)        # one file reached through two roots is listed once
        if same in real:
            continue
        real.add(same)
        files.append({"path": same, "name": os.path.basename(path), "size_kb": round(size / 1024, 1),
                      "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(mtime)), "match": round(score, 2)})
        if len(files) >= limit:
            break
    out: dict[str, Any] = {"files": files, "searched": seen}
    if not complete:
        out["note"] = "Pencarian dihentikan karena folder terlalu banyak; sebutkan nama yang lebih khusus atau foldernya."
    return out
