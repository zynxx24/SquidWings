"""The owner's own Telegram buttons: checking, saving, the keyboard Telegram gets, /tombol, and what a press does.
Offline: Telegram calls are replaced."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from brain.agent import team_flow, telegram_quick, telegram_widgets
from brain.agent.team_chats import ChatLog
from brain.agent.team_orchestrator import team_templates
from brain.agent.telegram_widgets import WidgetError, WidgetStore, validate
from brain.memory.conversation_store import ConversationStore
from tests.test_harness_template import setup  # noqa: F401 - the owner's Telegram harness flow


@pytest.fixture
def widget_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> WidgetStore:
    store = WidgetStore(tmp_path / "telegram_widgets.json")
    monkeypatch.setattr(telegram_widgets, "store", lambda: store)
    return store


@pytest.fixture
def cards(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []

    async def fake_call(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        sent.append({"method": method, **payload})
        return {"message_id": len(sent)}

    monkeypatch.setattr(telegram_widgets, "telegram_call", fake_call)
    return sent


def test_defaults_are_valid_and_bad_buttons_say_what_to_fix() -> None:
    assert [w.kind for w in validate(telegram_widgets.DEFAULTS)][:2] == ["menu", "new"]
    cases = [
        ([{"label": "", "kind": "menu"}], "kosong"),
        ([{"label": "/rahasia", "kind": "menu"}], "garis miring"),
        ([{"label": "x" * 40, "kind": "menu"}], "paling panjang"),
        ([{"label": "Tanya", "kind": "prompt", "text": "  "}], "butuh pertanyaan"),
        ([{"label": "A", "kind": "menu"}, {"label": "a", "kind": "status"}], "dua tombol"),
        ([{"label": "A", "kind": "hack"}], "tidak dikenal"),
        ([{"label": f"T{i}", "kind": "menu"} for i in range(13)], "Paling banyak"),
        ("bukan list", "list"),
    ]
    for items, message in cases:
        with pytest.raises(WidgetError, match=message):
            validate(items)
    cleaned = validate([{"label": "  📈   Emas\u0000 ", "kind": "menu", "text": "dibuang"}])[0]
    assert cleaned.label == "📈 Emas" and cleaned.text == "", "labels are tidied, non-prompt buttons carry no text"


def test_the_store_keeps_buttons_and_falls_back_to_defaults(tmp_path: Path) -> None:
    store = WidgetStore(tmp_path / "w.json")
    assert len(store.load()) == len(telegram_widgets.DEFAULTS)
    store.save([{"label": "Emas", "kind": "prompt", "text": "Harga emas hari ini?"}])
    assert [w.label for w in WidgetStore(tmp_path / "w.json").load()] == ["Emas"]
    (tmp_path / "w.json").write_text("{rusak", encoding="utf-8")
    assert len(store.load()) == len(telegram_widgets.DEFAULTS)
    (tmp_path / "w.json").write_text(json.dumps({"widgets": [{"label": "/x", "kind": "menu"}]}), encoding="utf-8")
    assert len(store.load()) == len(telegram_widgets.DEFAULTS), "an invalid saved file never reaches Telegram"
    store.save([])
    assert store.load() == []
    assert len(store.reset()) == len(telegram_widgets.DEFAULTS) and not (tmp_path / "w.json").exists()


def test_keyboard_commands_and_matching() -> None:
    widgets = validate([{"label": f"B{i}", "kind": "menu"} for i in range(5)])
    keyboard = telegram_widgets.reply_keyboard(widgets)
    assert [len(row) for row in keyboard["keyboard"]] == [2, 2, 1]
    assert keyboard["is_persistent"] and keyboard["resize_keyboard"]
    assert telegram_widgets.reply_keyboard([]) == {"remove_keyboard": True}
    assert telegram_widgets.command_of("/tombol@squidbot tambah A = b") == ("/tombol", "tambah A = b")
    assert telegram_widgets.command_of("/menu") == ("", "") and telegram_widgets.command_of("halo /baru") == ("", "")
    assert telegram_widgets.match("  b3 ", widgets) is widgets[3]
    assert telegram_widgets.match("B3 tolong", widgets) is None and telegram_widgets.match("", widgets) is None


def test_tombol_command_adds_removes_and_resets(tmp_path: Path) -> None:
    store = WidgetStore(tmp_path / "w.json")
    store.save([{"label": "Status", "kind": "status"}])
    added = telegram_widgets.manage("tambah 📈 Harga emas = Berapa harga emas hari ini?", store)
    assert "ditambahkan" in added and [w.label for w in store.load()] == ["Status", "📈 Harga emas"]
    assert store.load()[1].text == "Berapa harga emas hari ini?"
    assert "Formatnya" in telegram_widgets.manage("tambah tanpa sama dengan", store)
    assert "&lt;b&gt;" in telegram_widgets.manage("tambah <b> = x", store), "labels are escaped in the reply"
    assert "garis miring" in telegram_widgets.manage("tambah /x = y", store)
    assert "dihapus" in telegram_widgets.manage("hapus 1", store) and store.load()[0].label == "📈 Harga emas"
    assert "dihapus" in telegram_widgets.manage("hapus 📈 harga EMAS", store)
    assert "tidak ada" in telegram_widgets.manage("hapus 9", store)
    assert "bawaan" in telegram_widgets.manage("reset", store) and len(store.load()) == len(telegram_widgets.DEFAULTS)
    assert "Tombol kamu" in telegram_widgets.manage("", store)


def test_chat_log_counts_and_forgets_one_chat(tmp_path: Path) -> None:
    log = ChatLog(tmp_path / "chats.json")
    log.add("t", "1", "Pemilik", "halo")
    log.add("t", "1", "AI", "hai")
    log.add("t", "2", "Pemilik", "lain")
    assert log.count("t", "1") == 2
    log.forget_chat("t", "1")
    assert log.count("t", "1") == 0 and log.count("t", "2") == 1


def _owner(text: str) -> dict[str, Any]:
    return {"message": {"chat": {"id": 42, "type": "private"}, "from": {"id": 42, "first_name": "Zyn"}, "date": 0, "text": text}}


async def test_owner_buttons_and_commands_reach_the_harness_chat(setup: Any, widget_store: WidgetStore,  # noqa: F811
                                                                 cards: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    manager, team, _sent = setup
    menus: list[str] = []
    asked: list[str] = []

    async def show_menu(chat_id: str) -> None:
        menus.append(chat_id)

    monkeypatch.setattr(telegram_quick, "show_menu", show_menu)
    monkeypatch.setattr(manager, "_take_chat", lambda team_, chat_id, message, text, owner: asked.append(text) or True)
    widget_store.save([{"label": "📈 Emas", "kind": "prompt", "text": "Harga emas hari ini?"},
                       {"label": "Menu", "kind": "menu"}, {"label": "Baru", "kind": "new"}])
    manager._chats.add(team.id, "42", "Pemilik", "topik lama")
    updates = [{"update_id": i, **_owner(t)} for i, t in enumerate(["/start", "📈 emas", "Menu", "Baru", "/status", "biasa saja"], 1)]
    taken = manager._handle_updates(updates)
    await asyncio.wait_for(manager.drain_customers(), timeout=5)
    await asyncio.sleep(0)

    assert "Harga emas hari ini?" in asked, "a prompt button sends its question, not its label"
    assert "biasa saja" in asked and "📈 emas" not in asked
    assert menus == ["42", "42"], "/start and the Menu button both open the Menu cepat"
    start = next(c for c in cards if "Halo, Zyn" in c["text"])
    assert [k["text"] for row in start["reply_markup"]["keyboard"] for k in row] == ["📈 Emas", "Menu", "Baru"]
    assert manager._chats.count(team.id, "42") == 0, "Chat baru forgets the chat's recent turns"
    assert any("Status" in c["text"] and team.name in c["text"] for c in cards)
    assert taken.count(team.id) == 6


async def test_customers_never_get_the_owner_buttons(setup: Any, widget_store: WidgetStore,  # noqa: F811
                                                     cards: list[dict[str, Any]]) -> None:
    manager, _team, _sent = setup
    stranger = {"update_id": 1, "message": {"chat": {"id": 7, "type": "private"}, "from": {"id": 7}, "date": 0, "text": "/tombol reset"}}
    manager._handle_updates([stranger])
    await asyncio.wait_for(manager.drain_customers(), timeout=5)
    assert cards == [] and not widget_store.path.exists()


def test_widgets_api(widget_store: WidgetStore, cards: list[dict[str, Any]]) -> None:
    from brain.config.settings import get_settings
    from web.server import app

    if not get_settings().teams_enabled:
        pytest.skip("the team API is not mounted here (APP_ENV=development without WEB_TEAMS_ENABLED)")
    client = TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1")
    listed = client.get("/api/teams/telegram/widgets").json()
    assert listed["max"] == telegram_widgets.MAX_WIDGETS and "prompt" in listed["kinds"]
    bad = client.put("/api/teams/telegram/widgets", json={"widgets": [{"label": "A", "kind": "prompt", "text": ""}], "push": False})
    assert bad.status_code == 422 and "pertanyaan" in bad.json()["detail"]
    good = client.put("/api/teams/telegram/widgets", json={"widgets": [{"label": "A", "kind": "status"}], "push": False}).json()
    assert good["widgets"] == [{"label": "A", "kind": "status", "text": ""}] and good["pushed"] == ""
    assert len(client.delete("/api/teams/telegram/widgets").json()["widgets"]) == len(telegram_widgets.DEFAULTS)


async def test_new_chat_also_starts_the_harness_conversation_fresh(setup: Any, widget_store: WidgetStore,  # noqa: F811
                                                                   cards: list[dict[str, Any]], tmp_path: Path) -> None:
    """The harness chat keeps its own conversation: /baru said it was emptied while all of it still went to the model."""
    manager, _team, _sent = setup
    template = next(t for t in team_templates(["m"]) if t["key"] == "harness-telegram")
    members, starts = team_flow.to_flow(template["members"], None, None)
    team = manager.create_team("Chat", "", members, None, schedule=template["schedule"], style="flow", starts=starts)
    store = ConversationStore(storage_dir=tmp_path / "chats")
    manager.orchestrator.conversation_store = store
    store.add_message(team.id, "user", "kata rahasia zebra")
    manager.start_new_topic(team, "42")
    store.add_message(team.id, "user", "topik baru")
    for reloaded in (store, ConversationStore(storage_dir=tmp_path / "chats")):
        assert [m["content"] for m in reloaded.get_history_as_api_messages(team.id)] == ["topik baru"]
        assert [m.content for m in reloaded.get_history(team.id)] == ["kata rahasia zebra", "topik baru"], "kept, not deleted"
