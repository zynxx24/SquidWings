"""The prompt's front stays the same from turn to turn, and every request's shape is measured.

usage.db (30 days, 2026-12-09) showed 148M input tokens against 2.7M output, with 36.5% served from
provider caches. The cause: per-turn blocks (clock, vault memory, recall, briefing, skill guides) were
appended to the system message and the tool set followed each request's wording, so the cached front
ended before the history on every turn.
"""

from __future__ import annotations

import asyncio
import json
import re
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest

from brain.harness import turn_notes
from brain.harness.tiers import scaffold_for
from brain.harness.tool_select import steady
from brain.model.connection import prompt_stats
from brain.model.router.usage import UsageLog
from brain.utils.now import now_line

# ---------------------------------------------------------------- turn notes


def test_notes_go_in_front_of_the_newest_user_message() -> None:
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "lama"},
                {"role": "assistant", "content": "a"}, {"role": "user", "content": "baru"}]
    assert turn_notes.attach(messages, ["[NOW] Rabu", "", "panduan"])
    assert messages[0]["content"] == "S", "the system message is never touched"
    assert messages[1]["content"] == "lama"
    text = messages[3]["content"]
    assert text.startswith(turn_notes.HEAD) and text.endswith("baru")
    assert text.index("[NOW] Rabu") < text.index("panduan") < text.index(turn_notes.TAIL) < text.index("baru")


def test_notes_keep_images_on_a_multimodal_message() -> None:
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAA"}}
    messages = [{"role": "user", "content": [{"type": "text", "text": "lihat"}, image]}]
    turn_notes.attach(messages, ["catatan"])
    parts = messages[0]["content"]
    assert parts[0]["text"].startswith(turn_notes.HEAD) and parts[1]["text"] == "lihat" and parts[2] == image


def test_no_notes_change_nothing_and_no_user_message_falls_back_to_system() -> None:
    messages = [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]
    assert turn_notes.attach(messages, ["", "  "])
    assert messages == [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]
    only_system = [{"role": "system", "content": "S"}]
    assert not turn_notes.attach(only_system, ["catatan"])
    assert "catatan" in only_system[0]["content"]


def test_prompt_stats_recognises_the_notes_block() -> None:
    assert turn_notes.HEAD.startswith(prompt_stats.NOTES_HEAD)
    assert turn_notes.TAIL == prompt_stats.NOTES_TAIL


def test_vault_note_carries_the_date_and_memory(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.agent.orchestrator import Orchestrator
    from tools.local_memory import user_profile, vault_context

    monkeypatch.setattr(vault_context, "build_context", lambda: "\nMEM")
    monkeypatch.setattr(vault_context, "build_global_context", lambda: "")
    monkeypatch.setattr(user_profile, "prompt_block", lambda: "")
    note = Orchestrator._vault_note()
    assert note.startswith("[NOW] ") and note.endswith("\nMEM")


# ---------------------------------------------------------------- steady tools


def test_a_chat_keeps_its_tool_set_when_a_turn_needs_less() -> None:
    available = dict.fromkeys(["a", "b", "c", "d", "e"], {})
    key = ("chat-steady-1", "m")
    assert steady(key, ["a", "b", "c"], available, 4) == ["a", "b", "c"]
    assert steady(key, ["a", "c"], available, 4) == ["a", "b", "c"], "a smaller pick reuses the set"
    assert steady(key, ["a", "d"], available, 4) == ["a", "b", "c", "d"], "a new tool joins while it fits"
    assert steady(key, ["e", "a"], available, 4) == ["a", "e"], "over the tier's cap: this turn's picks"
    assert steady(None, ["b"], available, 4) == ["b"]


def test_a_switched_off_tool_leaves_the_steady_set() -> None:
    key = ("chat-steady-2", "m")
    steady(key, ["a", "b", "c"], dict.fromkeys("abc", {}), None)
    assert steady(key, ["a"], dict.fromkeys("ac", {}), None) == ["a", "c"]


def test_steady_sets_are_per_chat_and_dropped_with_the_chat() -> None:
    from brain.utils import cache

    available = dict.fromkeys("abc", {})
    steady(("chat-steady-3", "m"), ["a", "b"], available, None)
    assert steady(("chat-steady-4", "m"), ["c"], available, None) == ["c"]
    cache.clear_session("chat-steady-3")
    assert steady(("chat-steady-3", "m"), ["a"], available, None) == ["a"]


def test_select_tools_offers_the_same_set_on_the_next_turn() -> None:
    from brain.config.constants import TaskType
    from brain.harness.tool_select import select_tools

    schemas = [{"type": "function", "function": {"name": n, "description": n, "parameters": {}}}
               for n in ("read_file", "write_file", "web_search", "execute_command", "list_directory")]
    scaffold = scaffold_for("prov/some-standard-model")
    key = ("chat-steady-5", "m")
    first = [s["function"]["name"] for s in select_tools(schemas, TaskType.CODE, "baca file app.py", scaffold,
                                                         steady_key=key)]
    second = [s["function"]["name"] for s in select_tools(schemas, TaskType.CODE, "ok", scaffold, steady_key=key)]
    assert second == first


# ---------------------------------------------------------------- prompt shape


def _request(history: list[dict[str, Any]], user: str, notes: str = "") -> list[dict[str, Any]]:
    messages = [{"role": "system", "content": "S" * 4000}, *history, {"role": "user", "content": user}]
    if notes:
        turn_notes.attach(messages, [notes])
    return messages


def test_shape_splits_the_prompt_into_its_parts() -> None:
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    history = [{"role": "user", "content": "u" * 100}, {"role": "assistant", "content": "a" * 200}]
    messages = _request(history, "x" * 50, notes="n" * 300)
    messages += [{"role": "assistant", "content": "", "tool_calls": [{"id": "1", "function": {"name": "t"}}]},
                 {"role": "tool", "tool_call_id": "1", "content": "r" * 1000}]
    shape = prompt_stats.measure("m", messages, tools)
    assert shape.parts["system"] == 4000 and shape.parts["riwayat"] == 300 and shape.parts["pesan_user"] == 50
    assert 300 < shape.parts["catatan"] < 500 and shape.parts["kerja_giliran"] > 1000
    assert shape.parts["tools"] > 0 and shape.total == sum(shape.parts.values())


def test_the_next_turn_reuses_tools_system_and_history() -> None:
    """Turn 2 shares everything up to turn 1's user message: tools, system and all older turns."""
    tools = [{"type": "function", "function": {"name": "t", "parameters": {}}}]
    old = [{"role": "user", "content": "u" * 3000}, {"role": "assistant", "content": "a" * 3000}]
    turn1 = _request(old, "pertama", notes="[NOW] 10:01")
    prompt_stats.measure("m", turn1, tools, session="chat-shape-1")
    turn2 = _request([*old, {"role": "user", "content": "pertama"}, {"role": "assistant", "content": "jawab"}],
                     "kedua", notes="[NOW] 10:02")
    shape = prompt_stats.measure("m", turn2, tools, session="chat-shape-1")
    assert not shape.first
    assert shape.reused == shape.parts["tools"] + 4000 + 6000
    assert shape.reused_pct > 90


def test_the_old_layout_reused_nothing_past_the_tools() -> None:
    """What usage.db showed: the clock at the end of the system message cut the cache before the history."""
    old = [{"role": "user", "content": "u" * 3000}, {"role": "assistant", "content": "a" * 3000}]
    first = [{"role": "system", "content": "S" * 4000 + "[NOW] 10:01"}, *old, {"role": "user", "content": "q"}]
    second = [{"role": "system", "content": "S" * 4000 + "[NOW] 10:02"}, *old, {"role": "user", "content": "q"}]
    prompt_stats.measure("m", first, None, session="chat-shape-2")
    assert prompt_stats.measure("m", second, None, session="chat-shape-2").reused == 0


def test_a_cache_mark_is_not_a_change() -> None:
    plain = [{"role": "system", "content": "S"}, {"role": "user", "content": "u"}]
    marked = [{"role": "system", "content": [{"type": "text", "text": "S", "cache_control": {"type": "ephemeral"}}]},
              {"role": "user", "content": "u"}]
    prompt_stats.measure("m", plain, None, session="chat-shape-3")
    shape = prompt_stats.measure("m", marked, None, session="chat-shape-3")
    assert shape.reused == shape.total


def test_recent_shapes_are_kept_per_chat() -> None:
    for i in range(prompt_stats.RECENT_PER_CHAT + 5):
        prompt_stats.measure("m", [{"role": "user", "content": str(i)}], None, session="chat-shape-4")
    kept = prompt_stats.recent("chat-shape-4")
    assert len(kept) == prompt_stats.RECENT_PER_CHAT and kept[-1]["parts"]["pesan_user"] == 2
    assert prompt_stats.recent("chat-shape-other") == []


def test_measuring_a_long_chat_is_fast() -> None:
    """2-second rule: a 1M-token chat (about 4 MB of text) is measured well inside the model's own latency."""
    history = [{"role": "user" if i % 2 == 0 else "assistant", "content": "kata " * 4000} for i in range(200)]
    started = time.perf_counter()
    prompt_stats.measure("m", _request(history, "q"), None, session="chat-shape-5")
    assert time.perf_counter() - started < 1.0


# ---------------------------------------------------------------- usage log


def test_usage_log_stores_the_shape_and_reports_reuse(tmp_path: Path) -> None:
    log = UsageLog(tmp_path / "usage.db")
    shape = prompt_stats.Shape(model="m", session="s", total=40_000, reused=30_000, first=False)
    log.record(provider="p", model="m", usage={"prompt_tokens": 10_000, "completion_tokens": 10}, shape=shape)
    first = prompt_stats.Shape(model="m", session="s", total=40_000, first=True)
    log.record(provider="p", model="m", usage={"prompt_tokens": 10_000, "completion_tokens": 10}, shape=first)
    totals = log.summary("24h", "model")["totals"]
    assert totals["est_input"] == 10_000 and totals["reused"] == 7_500
    assert totals["prefix_reuse_pct"] == 75.0, "a chat's first request has nothing to compare with and is left out"


def test_an_old_usage_db_gets_the_new_columns(tmp_path: Path) -> None:
    path = tmp_path / "usage.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE usage (ts REAL NOT NULL, provider TEXT NOT NULL, account TEXT NOT NULL DEFAULT '', "
                 "account_label TEXT NOT NULL DEFAULT '', model TEXT NOT NULL, input INTEGER NOT NULL DEFAULT 0, "
                 "output INTEGER NOT NULL DEFAULT 0, cached INTEGER NOT NULL DEFAULT 0, "
                 "cache_write INTEGER NOT NULL DEFAULT 0, total INTEGER NOT NULL DEFAULT 0, "
                 "latency_ms INTEGER NOT NULL DEFAULT 0, ok INTEGER NOT NULL DEFAULT 1, "
                 "reported INTEGER NOT NULL DEFAULT 1, stream INTEGER NOT NULL DEFAULT 0, "
                 "error TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '')")
    conn.execute("INSERT INTO usage (ts, provider, model, input) VALUES (?, 'p', 'm', 5)", (time.time(),))
    conn.commit()
    conn.close()
    log = UsageLog(path)
    log.record(provider="p", model="m", usage=None)
    totals = log.summary("24h", "model")["totals"]
    assert totals["requests"] == 2 and totals["input"] == 5 and totals["est_input"] == 0


def test_the_api_client_hands_the_shape_to_the_usage_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from brain.model.connection.api_client import APIClient
    from brain.model.router import usage

    seen: list[Any] = []
    monkeypatch.setattr(usage, "record", lambda **kw: seen.append(prompt_stats.current()))

    async def run() -> None:
        await APIClient._shape("m", [{"role": "user", "content": "hai"}], None)
        usage.record(provider="p", model="m", usage=None)

    asyncio.run(run())
    assert seen and seen[0] is not None and seen[0].parts["pesan_user"] == 3
    monkeypatch.setenv("PROMPT_STATS", "off")
    seen.clear()
    asyncio.run(run())
    assert seen == [None]


# ---------------------------------------------------------------- two real turns


def test_two_turns_through_the_orchestrator_share_their_front(tmp_path: Path) -> None:
    from brain.agent.orchestrator import Orchestrator
    from brain.config.settings import Settings
    from brain.memory.conversation_store import ConversationStore
    from brain.model.registry.model_info import ModelCapabilities, ModelInfo

    requests: list[dict[str, Any]] = []

    class Client:
        async def chat_completion(self, **kwargs: Any) -> dict[str, Any]:
            requests.append(json.loads(json.dumps({"messages": kwargs["messages"], "tools": kwargs.get("tools")},
                                                  default=str)))
            return {"choices": [{"message": {"role": "assistant", "content": f"jawaban {len(requests)}"},
                                 "finish_reason": "stop"}], "usage": {}}

    orch = Orchestrator.from_settings(Settings(), api_client=Client())
    store = ConversationStore(storage_dir=tmp_path / "chat")
    orch._conversation_store = store
    orch._context_assembler._store = store
    orch.registry.register(ModelInfo(id="prov/m", display_name="M", provider="ag",
                                     capabilities=ModelCapabilities(tools=True)))

    async def turns() -> None:
        await orch.process("tolong jelaskan cara kerja cache prompt", "chat-two-turns", override_model="prov/m",
                           stream=False)
        await orch.process("lalu bagaimana dengan tool yang berubah", "chat-two-turns", override_model="prov/m",
                           stream=False)

    asyncio.run(turns())
    first, second = requests[0], requests[-1]
    system = [m for m in first["messages"] if m["role"] == "system"]
    assert system == [m for m in second["messages"] if m["role"] == "system"], "system message differs between turns"
    today = re.search(r"\(\d{4}-\d{2}-\d{2}\)", now_line()).group(0)   # type: ignore[union-attr]
    assert today not in json.dumps(system), "the clock must not sit in the cached system message"
    assert first["tools"] == second["tools"]
    newest = second["messages"][-1]
    text = newest["content"] if isinstance(newest["content"], str) else newest["content"][0]["text"]
    assert text.startswith(turn_notes.HEAD) and "[NOW]" in text and text.endswith("tool yang berubah")
    stored = [m.content for m in store.get_history("chat-two-turns")]
    assert all(turn_notes.HEAD not in content for content in stored), "notes are never saved in the chat"
    prompt_stats.measure("prov/m", first["messages"], first["tools"], session="chat-two-turns-shape")
    shape = prompt_stats.measure("prov/m", second["messages"], second["tools"], session="chat-two-turns-shape")
    assert shape.reused >= shape.parts["tools"] + shape.parts["system"]


def test_prompt_stats_endpoint_per_chat_and_overall(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from fastapi import HTTPException

    from brain.model.router import usage
    from web.server import prompt_stats_view

    prompt_stats.measure("m", [{"role": "user", "content": "hai"}], None, session="chat-endpoint")
    one = asyncio.run(prompt_stats_view(session="chat-endpoint"))
    assert one["requests"][-1]["parts"]["pesan_user"] == 3
    log = UsageLog(tmp_path / "usage.db")
    log.record(provider="p", model="m", usage={"prompt_tokens": 100, "prompt_tokens_details": {"cached_tokens": 50}},
               shape=prompt_stats.Shape(model="m", session="s", total=400, reused=200, first=False))
    monkeypatch.setattr(usage, "get_usage_log", lambda: log)
    overall = asyncio.run(prompt_stats_view())
    assert overall["totals"]["cache_hit_pct"] == 50.0 and overall["totals"]["prefix_reuse_pct"] == 50.0
    assert overall["models"][0]["model"] == "m"
    with pytest.raises(HTTPException):
        asyncio.run(prompt_stats_view(period="kemarin"))
