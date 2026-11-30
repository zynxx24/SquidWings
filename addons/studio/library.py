"""The Studio's history page: every video project from every chat, newest first (like CapCut's home).

A chat keeps its videos in its own folder (per-chat isolation). This page is the one place that looks
across them, on purpose: the owner wants to find and reopen anything made before without knowing which
chat it came from. It only lists; opening a project still goes through that chat's own session, so the
editor, its chat tab and its saves stay in the chat the project belongs to.

Two kinds are listed: Studio projects (``studio/<name>/motion.json``) and code videos (HyperFrames,
Remotion). Plain HTML pages are left out: they are not videos.
"""

from __future__ import annotations

import contextlib
import json
from pathlib import Path
from typing import Any

from addons.studio import code_projects, studio_doc
from brain.utils import shared_files, workspace_context
from brain.utils.helpers import is_valid_session_id

VIDEO_KINDS = frozenset({"hyperframes", "remotion"})
MAX_ITEMS = 500


def chat_folders() -> list[tuple[str, Path, str]]:
    """``(session id, folder, folder name)`` for every chat folder the app can open again by its id."""
    root = workspace_context.SESSIONS_ROOT
    if not root.is_dir():
        return []
    found = []
    for folder in sorted(root.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        marker = folder / workspace_context.ID_FILE
        session = folder.name
        if marker.is_file():
            with contextlib.suppress(OSError):
                session = marker.read_text(encoding="utf-8").strip()
        if not is_valid_session_id(session):
            continue
        # Only a folder its id leads back to: opening it must land here, never make a new empty folder.
        home = workspace_context.session_workspace(session, create=False)
        if home.is_dir() and home.resolve() == folder.resolve():
            found.append((session, folder, folder.name))
    return found


def chat_title(folder_name: str, titles: dict[str, str], session: str) -> str:
    """``[web] Promo kopi`` -> ``Promo kopi``; an old ``sess-…`` folder takes the chat's stored title."""
    if folder_name.startswith("[") and "]" in folder_name:
        title = folder_name.split("]", 1)[1].strip()
        if title:
            return title
    return titles.get(session) or "Chat tanpa judul"


def _latest_shared_mp4(workspace: Path, folder: Path, shared: set[str]) -> str:
    """The newest exported MP4 in ``folder`` that the chat already shares (so the page may play it)."""
    if not folder.is_dir():
        return ""
    for path in sorted(folder.glob("*.mp4"), key=lambda p: p.stat().st_mtime, reverse=True):
        relative = path.relative_to(workspace).as_posix()
        if relative in shared:
            return relative
    return ""


def _studio_items(session: str, workspace: Path, chat: str, shared: set[str]) -> list[dict[str, Any]]:
    items = []
    for project in studio_doc.projects(workspace):
        name = project["name"]
        size: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            doc = json.loads(studio_doc.doc_path(workspace, name).read_text(encoding="utf-8"))
            size = {"width": int(doc.get("width") or 0), "height": int(doc.get("height") or 0),
                    "duration": float(doc.get("duration") or 0)}
        render = _latest_shared_mp4(workspace, studio_doc.folder(workspace, name) / "out", shared)
        items.append({"kind": "studio", "session": session, "chat": chat, "name": name, "project": name,
                      "modified": project["modified"], **size,
                      "render_url": shared_files.url_for(session, render) if render else ""})
    return items


def _code_items(session: str, workspace: Path, chat: str, shared: set[str]) -> list[dict[str, Any]]:
    items = []
    for project in code_projects.find(workspace):
        if project["kind"] not in VIDEO_KINDS:
            continue
        render = project["render"]
        items.append({"kind": project["kind"], "session": session, "chat": chat, "name": project["name"],
                      "project": project["path"], "modified": project["modified"],
                      "render_url": shared_files.url_for(session, render) if render in shared else ""})
    return items


def projects(titles: dict[str, str] | None = None) -> list[dict[str, Any]]:
    """Every video project of every chat, newest first. ``titles`` maps a session id to its chat's title."""
    titles = titles or {}
    items: list[dict[str, Any]] = []
    for session, workspace, folder_name in chat_folders():
        chat = chat_title(folder_name, titles, session)
        shared = set(shared_files.shared(workspace))
        items += _studio_items(session, workspace, chat, shared)
        items += _code_items(session, workspace, chat, shared)
    items.sort(key=lambda item: item["modified"], reverse=True)
    return items[:MAX_ITEMS]
