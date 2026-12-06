"""The chat's change timeline tools (tools/toolbox/history_tools.py): list what the AI changed in this chat's folder,
show a change as a diff, and undo a turn or one file of it, the undo itself undoable."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from brain.utils.file_history import FileHistory


def tool(tool_name: str, /, **arguments: Any) -> dict[str, Any]:
    from tools.toolbox.catalog import CATALOG

    return asyncio.run(CATALOG[tool_name].func(**arguments))


def write(root: Path, relative: str, data: str | bytes) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())


def ai_turn(root: Path, prompt: str, files: dict[str, str | bytes | None]) -> str:
    history = FileHistory(root)
    started = history.begin()
    for relative, data in files.items():
        if data is None:
            (root / relative).unlink()
        else:
            write(root, relative, data)
    turn = history.end(started, prompt, "chat-riwayat")
    assert turn is not None
    return turn.id


def test_the_timeline_lists_turns_newest_first(tmp_path: Path) -> None:
    folder = str(tmp_path)
    assert tool("ai_changes", workspace_path=folder) == {"ok": True, "turns": [], "note": "Belum ada perubahan file yang tercatat di chat ini."}
    write(tmp_path, "index.html", "<h1>Toko</h1>\n")
    first = ai_turn(tmp_path, "buat halaman toko", {"index.html": "<h1>Toko Kopi</h1>\n", "style.css": "h1{}\n"})
    second = ai_turn(tmp_path, "hapus css", {"style.css": None})
    out = tool("ai_changes", workspace_path=folder)
    assert [t["turn"] for t in out["turns"]] == [second, first] and out["total"] == 2
    assert out["turns"][1]["prompt"] == "buat halaman toko" and out["turns"][1]["by"] == "ai"
    assert {c["path"]: c["status"] for c in out["turns"][1]["changes"]} == {"index.html": "modified", "style.css": "added"}
    only = tool("ai_changes", path="index.html", workspace_path=folder)
    assert [t["turn"] for t in only["turns"]] == [first]
    assert len(tool("ai_changes", limit=1, workspace_path=folder)["turns"]) == 1


def test_a_change_shows_as_a_diff(tmp_path: Path) -> None:
    write(tmp_path, "app.py", "a = 1\n")
    turn = ai_turn(tmp_path, "ubah a", {"app.py": "a = 2\nb = 3\n"})
    out = tool("ai_change_diff", turn=turn, path="app.py", workspace_path=str(tmp_path))
    assert out["ok"] is True and out["added"] == 2 and out["removed"] == 1
    assert "-a = 1" in out["diff"] and "+a = 2" in out["diff"] and out["diff"].startswith("--- a/app.py")
    missing = tool("ai_change_diff", turn=turn, path="lain.py", workspace_path=str(tmp_path))
    assert missing["ok"] is False and "ai_changes" in missing["error"]


def test_an_undo_puts_files_back_and_can_itself_be_undone(tmp_path: Path) -> None:
    folder = str(tmp_path)
    write(tmp_path, "a.txt", "lama\n")
    write(tmp_path, "b.txt", "tetap\n")
    turn = ai_turn(tmp_path, "rombak", {"a.txt": "baru\n", "c.txt": "tambahan\n", "b.txt": None})
    one = tool("ai_change_restore", turn=turn, path="b.txt", workspace_path=folder)
    assert one["ok"] is True and one["restored"] == [{"path": "b.txt", "status": "added"}]
    assert (tmp_path / "b.txt").read_text() == "tetap\n" and (tmp_path / "a.txt").read_text() == "baru\n"
    whole = tool("ai_change_restore", turn=turn, workspace_path=folder)
    assert (tmp_path / "a.txt").read_text() == "lama\n" and not (tmp_path / "c.txt").exists()
    redo = tool("ai_change_restore", turn=whole["undo_turn"], workspace_path=folder)
    assert redo["ok"] is True and (tmp_path / "a.txt").read_text() == "baru\n" and (tmp_path / "c.txt").exists()
    assert [t["by"] for t in tool("ai_changes", workspace_path=folder)["turns"]][:3] == ["restore", "restore", "restore"]


def test_an_undo_that_cannot_be_complete_is_refused_and_touches_nothing(tmp_path: Path) -> None:
    write(tmp_path, "a.txt", "1\n")
    write(tmp_path, "foto.png", b"\0PNG1")
    turn = ai_turn(tmp_path, "ubah dua", {"a.txt": "2\n", "foto.png": b"\0PNG2"})
    listed = tool("ai_changes", workspace_path=str(tmp_path))["turns"][0]["changes"]
    assert {c["path"]: c.get("undo", True) for c in listed} == {"a.txt": True, "foto.png": False}
    out = tool("ai_change_restore", turn=turn, workspace_path=str(tmp_path))
    assert out["ok"] is False and "foto.png" in out["error"] and (tmp_path / "a.txt").read_text() == "2\n"
    assert tool("ai_change_restore", turn="tidakada", workspace_path=str(tmp_path))["ok"] is False


def test_the_tools_reach_the_agent() -> None:
    from tools.toolbox.catalog import CATALOG, match

    assert CATALOG["ai_changes"].read_only and CATALOG["ai_change_diff"].read_only
    assert not CATALOG["ai_change_restore"].read_only and CATALOG["ai_change_restore"].workspace
    assert "ai_change_restore" in match("urungkan perubahan yang barusan")
    assert "ai_changes" in match("apa yang diubah ai tadi?")
