"""Pictures as words: the Rust map (rust/src/look), its Python glue, the image_look tool, pictures
attached for a model that takes images, and measured maps for one that does not."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import random
from pathlib import Path
from typing import Any

import pytest

from brain.utils import image_look, rust_worker
from brain.utils.native_worker import WorkerError

MAP = {"width": 10, "height": 10, "summary": "Gambar 10x10 (persegi 1:1). Palet: A merah #dc1e1e 100%.",
       "sketch": ["AAAA"], "text": [], "palette": [{"key": "A", "hex": "#dc1e1e"}]}


def _png(colour: tuple[int, int, int] = (220, 30, 30), size: tuple[int, int] = (64, 48)) -> bytes:
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, "PNG")
    return buffer.getvalue()


@pytest.fixture()
def chat(tmp_path):
    from brain.utils import workspace_context

    t1 = workspace_context._active_workspace.set(str(tmp_path))
    t2 = workspace_context._active_session.set("s_look")
    yield tmp_path
    workspace_context._active_workspace.reset(t1)
    workspace_context._active_session.reset(t2)


@pytest.fixture()
def fake_look(monkeypatch):
    seen: list[dict[str, Any]] = []

    def look(data: bytes, ocr: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
        seen.append({"bytes": len(data), "ocr": ocr})
        return dict(MAP)

    monkeypatch.setattr(rust_worker, "look", look)
    monkeypatch.setattr(image_look.local_ocr, "enabled", lambda: True)
    monkeypatch.setattr(rust_worker, "ocr_engine", lambda tier: {"library": "x", "det": "d", "cls": "c", "rec": "r"})
    return seen


def test_a_picture_goes_to_the_worker_with_the_ocr_engine(fake_look):
    found = image_look.picture(_png())
    assert found["summary"].startswith("Gambar 10x10")
    assert fake_look[0]["ocr"]["library"] == "x"
    image_look.picture(_png(), text=False)
    assert fake_look[1]["ocr"] is None


def test_without_ocr_the_map_says_text_was_not_read(monkeypatch, fake_look):
    monkeypatch.setattr(rust_worker, "ocr_engine", lambda tier: None)
    found = image_look.picture(_png())
    assert "tidak dibaca" in found["ocr_note"]


def test_a_worker_failure_is_a_clear_error(monkeypatch):
    def broken(*_: Any) -> dict[str, Any]:
        raise WorkerError("tidak jalan")

    monkeypatch.setattr(rust_worker, "look", broken)
    with pytest.raises(image_look.LookError, match="worker Rust"):
        image_look.picture(_png(), text=False)
    with pytest.raises(image_look.LookError, match="kosong"):
        image_look.picture(b"")


def test_only_pictures_and_videos_are_looked_at(tmp_path):
    note = tmp_path / "catatan.txt"
    note.write_text("x")
    with pytest.raises(image_look.LookError, match="bukan gambar"):
        image_look.sources(note)


def test_video_moments_stay_inside_the_video(monkeypatch, tmp_path):
    monkeypatch.setattr(image_look, "video_seconds", lambda path: 10.0)
    clip = tmp_path / "a.mp4"
    assert image_look.moments(clip, None) == [1.0, 5.0, 9.0]
    assert image_look.moments(clip, [2, 30]) == [2.0, 9.95]
    assert len(image_look.moments(clip, list(range(20)))) == image_look.MAX_FRAMES
    monkeypatch.setattr(image_look, "video_seconds", lambda path: None)
    assert image_look.moments(clip, None) == [0.0]


def test_attached_pictures_become_maps_for_a_model_without_vision(fake_look):
    url = "data:image/png;base64," + base64.b64encode(_png()).decode()
    notes = image_look.attached_notes([url, "data:text/plain;base64,eA=="])
    assert "[Gambar 1, diukur per piksel" in notes and "merah #dc1e1e" in notes
    assert "[Gambar 2: bukan gambar" in notes
    assert "tanya pengguna" in notes
    assert image_look.attached_notes([]) == ""


def test_the_tool_answers_with_the_summary_and_hands_the_picture_over(chat, fake_look):
    from tools.toolbox import look_tools

    (chat / "poster.png").write_bytes(_png())
    out = asyncio.run(look_tools.image_look("poster.png", workspace_path=str(chat)))
    assert out["ok"] and out["file"] == "poster.png"
    assert out["summary"].startswith("Gambar 10x10")
    assert "sketch" not in out["pictures"][0] and "summary" not in out["pictures"][0]
    assert out["_see"][0].startswith("data:image/jpeg;base64,")
    from tools.toolbox.catalog import CATALOG

    missing = asyncio.run(CATALOG["image_look"].func(path="tidak-ada.png", workspace_path=str(chat)))
    assert missing["ok"] is False and "does not exist" in missing["error"]


def test_the_tool_is_found_by_its_words():
    from tools.toolbox import catalog

    assert "image_look" in catalog.match("cek posisi teks dan warna di poster ini")


def _loop_with_one_call(tool: str, arguments: dict[str, Any], sees: bool) -> list[list[dict[str, Any]]]:
    from brain.agent.agent_loop import AgentLoop
    from tools.register_tools import register_all_tools

    sent: list[list[dict[str, Any]]] = []

    class Client:
        async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
            sent.append(list(kwargs.get("messages") or []))
            if len(sent) == 1:
                call = {"id": "c0", "type": "function", "function": {"name": tool, "arguments": json.dumps(arguments)}}
                message = {"role": "assistant", "content": "", "tool_calls": [call]}
                return {"choices": [{"message": message, "finish_reason": "tool_calls"}], "usage": {}}
            return {"choices": [{"message": {"role": "assistant", "content": "Sudah."}, "finish_reason": "stop"}],
                    "usage": {}}

    loop = AgentLoop(Client(), register_all_tools(), sees_images=lambda model_id: sees)  # type: ignore[arg-type]
    asyncio.run(loop.run("m", [{"role": "user", "content": "cek poster"}], stream=False))
    return sent


@pytest.mark.parametrize("sees", [True, False])
def test_the_loop_attaches_the_picture_only_for_a_model_that_sees(chat, fake_look, sees):
    (chat / "poster.png").write_bytes(_png())
    sent = _loop_with_one_call("image_look", {"path": "poster.png"}, sees)
    second = sent[1]
    tool_text = next(m["content"] for m in second if m.get("role") == "tool")
    assert "base64" not in tool_text and "Gambar 10x10" in tool_text
    pictures = [m for m in second if m.get("role") == "user" and isinstance(m.get("content"), list)]
    if sees:
        assert pictures and pictures[0]["content"][1]["image_url"]["url"].startswith("data:image/jpeg")
    else:
        assert pictures == []


def test_a_large_picture_reaches_the_model_whole(chat, fake_look):
    """Tool results were scrubbed with the log rules, which cut every string at 8000 characters, so the provider
    refused the picture: "Base64 decoding failed"."""
    from PIL import Image

    Image.frombytes("RGB", (600, 600), random.Random(1).randbytes(600 * 600 * 3)).save(chat / "foto.png")
    sent = _loop_with_one_call("image_look", {"path": "foto.png"}, True)
    url = next(m for m in sent[1] if isinstance(m.get("content"), list))["content"][1]["image_url"]["url"]
    assert len(url) > 50_000
    Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1], validate=True))).load()


def test_a_render_reports_what_its_frames_show(monkeypatch, tmp_path):
    from tools.toolbox import media_tools

    monkeypatch.setattr(image_look, "file", lambda path: [{"second": 1.0, "summary": "Teks: \"HALO\" di tengah"}])
    out = media_tools._frames_seen(tmp_path / "v.mp4")
    assert out["frames"] == [{"second": 1.0, "summary": "Teks: \"HALO\" di tengah"}]

    def broken(path: Path) -> list[dict[str, Any]]:
        raise image_look.LookError("ffmpeg tidak ada")

    monkeypatch.setattr(image_look, "file", broken)
    assert "image_look" in media_tools._frames_seen(tmp_path / "v.mp4")["frames_note"]


def _worker_ready() -> bool:
    return rust_worker.enabled() and rust_worker.binary_path().is_file() and not rust_worker.stale()


@pytest.mark.skipif(not _worker_ready(), reason="Rust worker not built")
def test_the_real_worker_maps_colours_and_places():
    from PIL import Image

    picture = Image.new("RGB", (300, 200), (30, 60, 200))
    picture.paste((220, 30, 30), (0, 0, 150, 200))
    buffer = io.BytesIO()
    picture.save(buffer, "PNG")
    found = image_look.picture(buffer.getvalue(), text=False)
    names = {p["name"]: p for p in found["palette"]}
    assert set(names) == {"merah", "biru"}
    assert "kiri atas" in names["merah"]["zones"] and "kanan bawah" in names["biru"]["zones"]
    assert found["text_read"] is False and "tidak dibaca" in found["summary"]
    assert found["shape"] == "lanskap 3:2"


def test_text_read_off_a_picture_counts_as_outside_text():
    from brain.security import taint

    assert "image_look" in taint.UNTRUSTED_TOOLS


def test_a_model_without_vision_later_in_the_turn_gets_no_pictures():
    from brain.agent import agent_loop

    picture = {"role": "user", "content": [{"type": "text", "text": agent_loop.SEEN_PICTURES_NOTE},
                                           {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA"}}]}
    plain = {"role": "user", "content": [{"type": "text", "text": "lihat ini"},
                                         {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,AA"}}]}
    assert agent_loop._seen_pictures(picture)
    assert not agent_loop._seen_pictures(plain) and not agent_loop._seen_pictures({"role": "user", "content": "x"})
