"""The chat's change timeline: what the AI changed in this chat's folder, turn by turn, as a diff, and undo.

The same record the chat page and the IDE show (``brain/utils/file_history.py``); every turn writes it, whatever
tool wrote the file. An undo is itself a turn, so it can be undone again. Only this chat's folder is read.
"""

from __future__ import annotations

import asyncio
import difflib
import time
from typing import Any

from brain.utils.file_history import FileHistory, Turn

from . import _files
from .catalog import group, param, spec

DIFF_MAX_CHARS = 20_000
FILES_PER_TURN = 30
TURNS_MAX = 30

group("history", "Change timeline: what the AI changed in this chat's files, as diffs, and undo",
      "urungkan, undo, kembalikan file, batalkan perubahan, versi sebelumnya, perubahan ai, apa yang diubah, diff, "
      "file berubah, rollback, revert, linimasa, riwayat file")


def _when(moment: float) -> str:
    return time.strftime("%d %b %H:%M", time.localtime(moment)) if moment else ""


def _brief(turn: Turn) -> dict[str, Any]:
    stats = turn.public()
    return {
        "turn": turn.id, "when": _when(turn.ended), "by": turn.by, "prompt": turn.prompt,
        "added": stats["added"], "removed": stats["removed"], "files": len(turn.changes),
        "changes": [{"path": c.path, "status": c.status, "added": c.added, "removed": c.removed,
                     **({"undo": False} if c.status != "added" and c.before is None else {})}
                    for c in turn.changes[:FILES_PER_TURN]],
    }


@spec("ai_changes", "What the AI changed in this chat's folder, turn by turn, newest first: each turn's prompt, who "
      "made it (ai, editor, restore) and every file added, modified or deleted with lines added and removed. Use the "
      "turn id with ai_change_diff to see a change and ai_change_restore to undo it. undo false: a binary or large "
      "file whose old content was not kept.",
      "history", [param("limit", "int", "Turns to show, 1 to 30.", required=False, default=10),
                  param("path", description="Only turns that touched this file.", required=False, default="")],
      keywords="apa yang diubah ai, perubahan file, giliran sebelumnya, riwayat perubahan, file yang berubah, undo, urungkan",
      workspace=True)
async def ai_changes(limit: int = 10, path: str = "", workspace_path: str | None = None) -> dict[str, Any]:
    root = _files.workspace(workspace_path)
    turns = await asyncio.to_thread(FileHistory(root).turns)
    if path:
        turns = [t for t in turns if any(c.path == path for c in t.changes)]
    chosen = list(reversed(turns))[:max(1, min(int(limit), TURNS_MAX))]
    if not chosen:
        return {"ok": True, "turns": [], "note": "Belum ada perubahan file yang tercatat di chat ini."}
    return {"ok": True, "turns": [_brief(t) for t in chosen], "total": len(turns)}


@spec("ai_change_diff", "The diff of one file in one turn from ai_changes: what it was before that turn and what it "
      "became (unified diff).",
      "history", [param("turn", description="Turn id from ai_changes."),
                  param("path", description="File path as ai_changes lists it.")],
      keywords="diff, bandingkan perubahan, lihat perubahan file, sebelum dan sesudah", workspace=True)
async def ai_change_diff(turn: str, path: str, workspace_path: str | None = None) -> dict[str, Any]:
    history = FileHistory(_files.workspace(workspace_path))
    found = await asyncio.to_thread(history.turn, turn)
    change = next((c for c in found.changes if c.path == path), None) if found else None
    if change is None:
        return {"ok": False, "error": "Perubahan itu tidak ada. Lihat turn dan path dengan ai_changes."}
    before, after = history.content(change.before), history.content(change.after)
    if change.binary or (change.status != "added" and before is None) or (change.status != "deleted" and after is None):
        return {"ok": True, "path": path, "status": change.status, "diff": "",
                "note": "Isi file ini tidak tersimpan (biner atau lebih dari 1 MB): hanya ukurannya yang tercatat."}
    lines = difflib.unified_diff((before or b"").decode("utf-8", errors="replace").splitlines(),
                                 (after or b"").decode("utf-8", errors="replace").splitlines(),
                                 f"a/{path}", f"b/{path}", lineterm="")
    text = "\n".join(lines)
    out: dict[str, Any] = {"ok": True, "path": path, "status": change.status, "added": change.added,
                           "removed": change.removed, "diff": text[:DIFF_MAX_CHARS]}
    if len(text) > DIFF_MAX_CHARS:
        out["note"] = f"Diff dipotong di {DIFF_MAX_CHARS} huruf dari {len(text)}."
    return out


@spec("ai_change_restore", "Undo one turn from ai_changes, or only one file of it: changed files get their content "
      "from before that turn, files it added are removed, files it deleted come back. Nothing is touched unless every "
      "file can be put back. The undo is recorded as a turn of its own, so it can be undone too. Use it only when the "
      "user asks to undo or go back.",
      "history", [param("turn", description="Turn id from ai_changes."),
                  param("path", description="Only this file of the turn; empty: the whole turn.", required=False,
                        default="")],
      keywords="kembalikan file, urungkan perubahan, undo perubahan, batalkan perubahan ai, rollback, revert, "
               "balikin file, versi sebelumnya", workspace=True, read_only=False)
async def ai_change_restore(turn: str, path: str = "", workspace_path: str | None = None) -> dict[str, Any]:
    history = FileHistory(_files.workspace(workspace_path))
    try:
        done = await asyncio.to_thread(history.restore, turn, path or None)
    except KeyError:
        return {"ok": False, "error": "Perubahan itu tidak ada. Lihat turn dan path dengan ai_changes."}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    if done is None:
        return {"ok": True, "restored": [], "note": "Isinya sudah sama dengan sebelum giliran itu; tidak ada yang diubah."}
    return {"ok": True, "restored": [{"path": c.path, "status": c.status} for c in done.changes],
            "undo_turn": done.id,
            "note": f"Dikembalikan. Untuk membatalkan pengembalian ini: ai_change_restore turn={done.id}."}
