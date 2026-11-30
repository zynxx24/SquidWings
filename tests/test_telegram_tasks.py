"""The owner's Telegram task queue: numbering, the notices, /antrean and /batal, and the full queue.
Offline: Telegram calls and the flow runs are replaced."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from brain.agent import telegram_widgets
from brain.agent.telegram_tasks import OwnerTasks
from tests.test_harness_template import setup  # noqa: F401 - the owner's Telegram harness flow
from tests.test_telegram_widgets import cards, widget_store  # noqa: F401


def test_tasks_are_numbered_counted_per_flow_and_capped() -> None:
    queue = OwnerTasks(limit=3)
    first = queue.add("42", "flow", "riset harga laptop")
    second = queue.add("42", "flow", "rangkum PDF")
    other = queue.add("42", "lain", "cek cuaca")
    assert first and second and other
    assert [queue.ahead("42", t) for t in (first, second, other)] == [0, 1, 0], "another flow has its own line"
    assert queue.add("42", "flow", "satu lagi") is None, "a full queue takes nothing more"
    assert queue.add("7", "flow", "chat lain") is not None, "the limit is per chat"
    assert queue.finish("42", first) == 2 and queue.ahead("42", second) == 0


def test_batal_picks_a_number_the_newest_or_all() -> None:
    queue = OwnerTasks()
    tasks = [queue.add("42", "f", f"tugas {i}") for i in range(3)]
    assert queue.pick("42", "") == tasks[-1:]
    assert queue.pick("42", f"#{tasks[1].number}") == [tasks[1]]
    assert queue.pick("42", "semua") == tasks
    assert queue.pick("42", "99") == [] and queue.pick("42", "apa") == []


def test_the_list_shows_running_and_waiting_tasks_escaped() -> None:
    queue = OwnerTasks()
    assert "kosong" in queue.describe("42")
    running = queue.add("42", "f", "bikin <b>web</b> " + "x" * 100)
    queue.add("42", "f", "tugas kedua")
    assert running
    queue.start(running, "run-1")
    text = queue.describe("42", now=running.started_at + 600)
    assert "▶️ <b>#1</b>" in text and "dikerjakan, 10 menit" in text
    assert "⏳ <b>#2</b> tugas kedua" in text
    assert "&lt;b&gt;web" in text and "x" * 100 not in text, "titles are escaped and cut"


def _owner(update_id: int, text: str) -> dict[str, Any]:
    return {"update_id": update_id, "message": {"chat": {"id": 42, "type": "private"}, "from": {"id": 42},
                                                "date": 0, "text": text}}


async def test_owner_tasks_wait_in_line_are_announced_and_can_be_cancelled(
        setup: Any, widget_store: Any, cards: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    manager, _team, sent = setup
    release = asyncio.Event()
    answered: list[str] = []

    async def slow_answer(team_id: str, chat_id: str, sender: str, text: str, *, owner: bool, owner_task: Any = None) -> None:
        if owner_task is not None:
            manager.owner_tasks.start(owner_task, "")
        await release.wait()
        answered.append(text)

    monkeypatch.setattr(manager, "_answer_chat", slow_answer)
    manager._handle_updates([_owner(1, "tugas satu"), _owner(2, "tugas dua"), _owner(3, "tugas tiga"), _owner(4, "tugas empat")])
    for _ in range(5):
        await asyncio.sleep(0)

    notices = [text for text, _chat in sent]
    assert not any("#1 masuk" in n for n in notices), "the first task starts right away, without a queue notice"
    assert any("Tugas #2 masuk antrean ke-2" in n for n in notices)
    assert any("Tugas #4 masuk antrean ke-4" in n for n in notices), "a fourth task is no longer dropped"

    manager._handle_updates([_owner(5, "/antrean")])
    for _ in range(5):
        await asyncio.sleep(0)
    listing = cards[-1]["text"]
    assert "▶️ <b>#1</b> tugas satu" in listing and "⏳ <b>#3</b> tugas tiga" in listing

    manager._handle_updates([_owner(6, "/batal 3")])
    for _ in range(5):
        await asyncio.sleep(0)
    assert "Dibatalkan" in cards[-1]["text"] and "#3 tugas tiga" in cards[-1]["text"]

    release.set()
    await asyncio.wait_for(manager.drain_customers(), timeout=5)
    assert answered == ["tugas satu", "tugas dua", "tugas empat"], "a cancelled task is skipped, the rest keep their order"
    assert any("Mulai tugas #2: tugas dua" in text for text, _chat in sent)
    assert not any("Mulai tugas #3" in text for text, _chat in sent)
    assert manager.owner_tasks.tasks("42") == [], "finished tasks leave the list"


async def test_a_full_queue_says_so_instead_of_dropping_silently(setup: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    manager, _team, sent = setup
    manager.owner_tasks.limit = 2
    release = asyncio.Event()

    async def slow_answer(*_args: Any, **_kwargs: Any) -> None:
        await release.wait()

    monkeypatch.setattr(manager, "_answer_chat", slow_answer)
    manager._handle_updates([_owner(1, "a"), _owner(2, "b"), _owner(3, "c")])
    for _ in range(5):
        await asyncio.sleep(0)
    assert any("Antrean penuh (2 tugas)" in text for text, _chat in sent)
    release.set()
    await asyncio.wait_for(manager.drain_customers(), timeout=5)


async def test_cancelling_with_nothing_queued_explains(setup: Any) -> None:  # noqa: F811
    manager, _team, _sent = setup
    assert "Tidak ada tugas" in await manager.cancel_owner_tasks("42", "")
    manager.owner_tasks.add("42", "f", "x")
    assert "tidak ada di antrean" in await manager.cancel_owner_tasks("42", "77")
    assert telegram_widgets.command_of("/batal@bot semua") == ("/batal", "semua")
