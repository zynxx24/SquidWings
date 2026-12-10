"""Files picked in the web chat are read when the message is sent, not when they are picked
(web/pending_uploads.py, web/server.py _read_pending)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import web.server as server
from web import live_turns, pending_uploads


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(server, "session_workspace", lambda sid, create=True: tmp_path)
    return TestClient(server.app)


def test_picking_a_file_only_keeps_it(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def never(*args: object) -> None:
        raise AssertionError("the file was read before the message was sent")

    monkeypatch.setattr(server, "_upload_payload", never)
    out = client.post("/api/upload", params={"name": "catatan.txt", "session": "s1"}, content=b"isi catatan").json()
    assert set(out) == {"name", "pending", "size"} and out["size"] == 11
    assert pending_uploads.TOKEN.match(out["pending"])
    assert pending_uploads.take(out["pending"]) == ("catatan.txt", b"isi catatan")
    assert pending_uploads.take(out["pending"]) is None, "taken once, then gone"


def test_sending_the_message_reads_the_file_in_place(client: TestClient) -> None:
    token = client.post("/api/upload", params={"name": "catatan.txt", "session": "s1"}, content=b"Rapat jam 9").json()["pending"]
    live = live_turns.LiveTurn(session_id="s1")
    message = f'<file name="catatan.txt" pending="{token}"></file>\n\nRingkas ya'
    filled, images = asyncio.run(server._read_pending(live, "s1", message))
    assert filled.startswith('<file name="catatan.txt" saved="uploads/catatan.txt">\nRapat jam 9')
    assert filled.endswith("Ringkas ya") and images == []
    steps = [item["text"] for item in live.log if item.get("kind") == "status"]
    assert steps[0] == "Membaca catatan.txt" and steps[1].startswith("catatan.txt: ")


def test_a_file_no_longer_kept_becomes_a_note_for_the_ai() -> None:
    live = live_turns.LiveTurn(session_id="s1")
    message = f'<file name="lama.pdf" pending="{"a" * 32}"></file>\n\nIni apa?'
    filled, _ = asyncio.run(server._read_pending(live, "s1", message))
    assert "sudah tidak ada di server" in filled and "lama.pdf" in filled


def test_a_broken_file_is_explained_without_the_converter_s_words(client: TestClient) -> None:
    """A damaged picture used to show "cannot identify image file <_io.BytesIO object at 0x...>"."""
    token = client.post("/api/upload", params={"name": "foto.png", "session": "s1"},
                        content=b"\x89PNG\r\n\x1a\nrusak").json()["pending"]
    live = live_turns.LiveTurn(session_id="s1")
    filled, _ = asyncio.run(server._read_pending(live, "s1", f'<file name="foto.png" pending="{token}"></file>'))
    notes = [item["text"] for item in live.log if item.get("kind") == "status" and item.get("note")]
    for shown in (filled, *notes):
        assert "foto.png" in shown and "tidak bisa dibaca" in shown
        assert "BytesIO" not in shown and "cannot identify" not in shown


def test_a_token_cannot_reach_another_file(tmp_path: Path) -> None:
    for bad in ("../../etc/passwd", "a" * 31, "A" * 32, "a" * 32 + "/x", ""):
        assert pending_uploads.take(bad) is None
    assert not pending_uploads.BLOCK.search('<file name="x" pending="../../a"></file>')


def test_old_files_go_and_the_total_stays_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    old = pending_uploads.put("lama.txt", b"x")
    meta = pending_uploads.folder() / old / "meta.json"
    stale = json.loads(meta.read_text(encoding="utf-8"))
    stale["at"] = time.time() - pending_uploads.TTL_S - 1
    meta.write_text(json.dumps(stale), encoding="utf-8")
    monkeypatch.setattr(pending_uploads, "MAX_TOTAL_BYTES", 10)
    first = pending_uploads.put("a.txt", b"12345678")
    second = pending_uploads.put("b.txt", b"12345678")
    assert pending_uploads.take(old) is None, "past its time"
    assert pending_uploads.take(first) is None, "the oldest goes when the next does not fit"
    assert pending_uploads.take(second) == ("b.txt", b"12345678")
