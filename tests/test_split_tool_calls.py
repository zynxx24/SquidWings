"""Tool calls a provider sends in pieces that do not line up. No network.

Regression (2026-12-07, Kg/deepseek-v4.1-flash): the name came under one stream index and its arguments under
another, so every call became two: a tool without arguments and arguments without a tool. The nameless half went
into the history, the model copied it, and the chat ended in forty failed calls and raw ``<｜DSML｜invoke name="">``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from brain.harness.guards import LoopGuard
from brain.model.connection.response_handler import ResponseHandler
from brain.model.stream.stream_handler import StreamAggregator
from tests.test_harness import FakeClient, make_harness, registry, reply, run  # noqa: F401  (registry is a fixture)


def piece(index: int | None, name: str | None = None, arguments: str | None = None, call_id: str | None = None) -> dict[str, Any]:
    function = {k: v for k, v in (("name", name), ("arguments", arguments)) if v is not None}
    delta: dict[str, Any] = {"function": function}
    if index is not None:
        delta["index"] = index
    if call_id is not None:
        delta["id"] = call_id
    return delta


def joined(*pieces: dict[str, Any]) -> list[tuple[str, Any]]:
    async def stream():
        for one in pieces:
            yield {"choices": [{"delta": {"tool_calls": [one]}}]}

    parsed = asyncio.run(StreamAggregator().aggregate(stream()))
    return [(c["name"], c["arguments"]) for c in parsed.tool_calls]


LIST = {"dir_path": ".", "max_depth": 2}


@pytest.mark.parametrize(
    ("pieces", "expected"),
    [
        # What the log recorded: the name at 0, then "{}" and the real arguments at 1.
        ([piece(0, "list_directory", "", "a"), piece(1, None, "{}"), piece(1, None, json.dumps(LIST))],
         [("list_directory", LIST)]),
        ([piece(0, "list_directory", "", "a"), piece(1, "", '{"dir_path":'), piece(1, "", '"."}')],
         [("list_directory", {"dir_path": "."})]),
        # Two calls, each split the same way.
        ([piece(0, "read_file", "", "a"), piece(1, None, '{"file_path":"a"}'),
          piece(2, "list_directory", "", "b"), piece(3, None, '{"dir_path":"b"}')],
         [("read_file", {"file_path": "a"}), ("list_directory", {"dir_path": "b"})]),
        # Both names first, then both arguments.
        ([piece(0, "read_file", "", "a"), piece(1, "list_directory", "", "b"),
          piece(2, None, '{"file_path":"a"}'), piece(3, None, '{"dir_path":"b"}')],
         [("read_file", {"file_path": "a"}), ("list_directory", {"dir_path": "b"})]),
        # Every call under index 0, told apart by its id.
        ([piece(0, "read_file", '{"file_path":"a"}', "a"), piece(0, "read_file", '{"file_path":"b"}', "b")],
         [("read_file", {"file_path": "a"}), ("read_file", {"file_path": "b"})]),
        # No index at all.
        ([piece(None, "read_file", "", "a"), piece(None, None, '{"file_path":"a"}')], [("read_file", {"file_path": "a"})]),
        # The placeholder glued to the real arguments under the right index.
        ([piece(0, "list_directory", "{}", "a"), piece(0, None, json.dumps(LIST))], [("list_directory", LIST)]),
    ],
)
def test_the_stream_joins_a_call_sent_in_pieces(pieces: list[dict[str, Any]], expected: list[Any]) -> None:
    assert joined(*pieces) == expected


def test_calls_that_already_line_up_are_left_alone() -> None:
    assert joined(
        piece(0, "git_status", "", "a"), piece(1, "read_file", '{"file_', "b"), piece(1, None, 'path":"x"}'),
    ) == [("git_status", {}), ("read_file", {"file_path": "x"})]
    # The same id and name repeated in every chunk is one call.
    assert joined(
        piece(0, "read_file", '{"file_', "a"), piece(0, "read_file", 'path":"x"}', "a"),
    ) == [("read_file", {"file_path": "x"})]
    # Two real objects in one call stay as text: the agent loop says what is wrong.
    assert joined(piece(0, "read_file", '{"file_path":"a"}{"file_path":"b"}', "a")) == [
        ("read_file", {"_raw": '{"file_path":"a"}{"file_path":"b"}'})]


def test_a_reply_without_streaming_is_joined_too() -> None:
    raw = reply(calls=[("list_directory", ""), ("", "{}" + json.dumps(LIST))])
    assert [(c["name"], c["arguments"]) for c in ResponseHandler.handle(raw).tool_calls] == [("list_directory", LIST)]


async def test_a_call_without_a_name_never_reaches_the_history(registry, tmp_path) -> None:  # noqa: F811
    client = FakeClient(
        reply(calls=[("", {"path": "a.txt", "content": "x"})]),
        reply(calls=[("file_write", {"path": "a.txt", "content": "x"})]),
        reply("Selesai."),
    )
    result = await run(client, registry, make_harness(registry, tmp_path))
    assert result.content == "Selesai." and (tmp_path / "a.txt").exists()
    for request in client.requests:
        for message in request["messages"]:
            assert all(c["function"]["name"] for c in message.get("tool_calls") or [])
    told = str(client.requests[1]["messages"][-1]["content"])
    assert "nama" in told and "file_write" in told, "the model is told what was missing and what it can call"
    assert "countdown" not in told


DSML = '<｜DSML｜ calls> <｜DSML｜ invoke name=""> <｜DSML｜ parameter name="group" string="true">dev</｜DSML｜ parameter> </｜DSML｜ invoke> </｜DSML｜ calls>'


async def test_a_nameless_text_call_is_not_shown_as_the_answer(registry, tmp_path) -> None:  # noqa: F811
    client = FakeClient(reply(DSML), reply("Ini jawabannya."))
    resets: list[int] = []
    harness = make_harness(registry, tmp_path)
    harness.on_reset = lambda: resets.append(1)
    result = await run(client, registry, harness)
    assert result.content == "Ini jawabannya." and resets
    assert "DSML" not in "".join(str(m.get("content")) for m in client.requests[-1]["messages"])


async def test_a_model_that_only_sends_nameless_calls_is_stopped(registry, tmp_path) -> None:  # noqa: F811
    client = FakeClient(*[reply(calls=[("", {"path": "."})]) for _ in range(3)], reply("Model ini tidak bisa memakai tool."))
    result = await run(client, registry, make_harness(registry, tmp_path))
    assert result.content == "Model ini tidak bisa memakai tool."
    assert not client.requests[-1].get("tools"), "the last request asks for an answer, without tools"


async def test_markup_is_taken_out_of_the_last_answer(registry, tmp_path) -> None:  # noqa: F811
    client = FakeClient(*[reply("Sebentar. " + DSML) for _ in range(4)])
    result = await run(client, registry, make_harness(registry, tmp_path))
    assert "DSML" not in result.content and result.content.strip()


def test_an_example_of_the_markup_in_a_code_block_is_an_answer() -> None:
    from brain.utils import rust_core

    unreadable = rust_core.core().toolcall.unreadable
    assert unreadable(f"Formatnya:\n```\n{DSML}\n```\n") is None
    assert unreadable("Tidak ada markup DSML di sini.") is None
    assert unreadable("Sebentar. " + DSML) == "Sebentar."
    assert unreadable('<｜DSML｜ invoke name=""> <｜DSML｜ parameter name="a">1') == ""


def test_two_failing_calls_in_turn_end_the_run() -> None:
    guard = LoopGuard(stuck_after=2)
    for _ in range(12):
        guard.observe("a", {}, "e1")
        guard.observe("b", {}, "e2")
        if guard.give_up:
            break
    assert guard.give_up
    # Running the same failing tests between edits that work is normal work.
    working = LoopGuard(stuck_after=2)
    for n in range(12):
        working.observe("run_checks", {}, "1 failed")
        working.observe("file_patch", {"n": n}, None)
    assert not working.give_up
