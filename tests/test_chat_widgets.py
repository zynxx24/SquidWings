"""Cards tools hand to the chat (brain/utils/chat_widgets.py), the page's endpoint for them, and how
Telegram and the terminal show the same answer."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from brain.utils import chat_widgets


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(chat_widgets, "data_dir", lambda: tmp_path)
    return tmp_path


def _id(block: str) -> str:
    lines = block.splitlines()
    assert lines[0] in ("```tempat", "```rute") and lines[-1] == "```"
    return lines[1]


def test_a_card_belongs_to_its_chat(store: Path) -> None:
    block = chat_widgets.save("places", {"places": [{"name": "Kopi"}]}, ["1. Kopi", "Buka: https://x"], session_id="sess-a")
    widget_id = _id(block)
    assert block.splitlines()[2:4] == ["1. Kopi", "Buka: https://x"]
    card = chat_widgets.load("sess-a", widget_id)
    assert card is not None and card["type"] == "places" and card["places"][0]["name"] == "Kopi"
    assert chat_widgets.load("sess-b", widget_id) is None       # another chat cannot read it
    assert chat_widgets.load("sess-a", "../sess-b/x") is None
    assert chat_widgets.load("../etc", widget_id) is None
    chat_widgets.forget("sess-a")
    assert chat_widgets.load("sess-a", widget_id) is None


def test_without_a_chat_the_text_alone_is_given(store: Path) -> None:
    assert chat_widgets.save("route", {}, ["A ke B", "", "Buka rute: https://x"], session_id="") == "A ke B\nBuka rute: https://x"
    assert not any(store.iterdir())


def test_backticks_in_names_cannot_end_the_block(store: Path) -> None:
    block = chat_widgets.save("places", {}, ["1. Kedai ```kopi```"], session_id="sess-a")
    assert block.count("```") == 2


def test_old_cards_go_first(store: Path, monkeypatch) -> None:
    monkeypatch.setattr(chat_widgets, "KEEP_PER_CHAT", 3)
    ids = [_id(chat_widgets.save("places", {"n": i}, [], session_id="sess-a")) for i in range(5)]
    kept = {p.stem for p in (store / "widgets" / "sess-a").glob("*.json")}
    assert len(kept) == 3 and ids[-1] in kept


def test_a_card_too_large_is_refused(store: Path) -> None:
    with pytest.raises(ValueError, match="too large"):
        chat_widgets.save("route", {"line": [[1.0, 2.0]] * 100_000}, [], session_id="sess-a")


def test_as_text_for_places_that_cannot_draw_cards() -> None:
    answer = ("Mau yang mana?\n\n```pilihan\nKafe\n- Restoran\n@lokasi\n```\n\n"
              "```tempat\n3f9c1a7b2e\n1. Kopi (300 m)\nBuka di Google Maps: https://maps.example\n```\n\n```python\nx = 1\n```")
    text = chat_widgets.as_text(answer)
    assert "- Kafe\n- - Restoran\n- Kirim lokasimu, atau tulis alamatnya" in text
    assert "3f9c1a7b2e" not in text and "1. Kopi (300 m)\n\nBuka di Google Maps: https://maps.example" in text
    assert "```python\nx = 1\n```" in text


def test_telegram_shows_choices_as_a_list() -> None:
    from brain.agent.telegram_format import compose

    message = compose("Pilih:\n\n```pilihan\nKafe\nRestoran\n```")
    assert "<pre>" not in message.parts[0] and "Kafe" in message.parts[0] and "Restoran" in message.parts[0]


def test_the_page_reads_a_card_of_its_chat(store: Path) -> None:
    from web.server import app

    widget_id = _id(chat_widgets.save("route", {"distance": "1,2 km"}, ["A ke B"], session_id="sess-web1"))
    client = TestClient(app, client=("127.0.0.1", 50000))
    got = client.get(f"/api/session/sess-web1/widget/{widget_id}")
    assert got.status_code == 200 and got.json()["distance"] == "1,2 km"
    assert client.get(f"/api/session/sess-other/widget/{widget_id}").status_code == 404
    assert client.get("/api/session/sess-web1/widget/not-an-id").status_code == 404
