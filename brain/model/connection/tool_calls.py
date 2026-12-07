"""
brain.model.connection.tool_calls: join tool calls a provider sent in pieces.

Some providers put a call's name under one index and its arguments under another, or send ``{}`` before the
real arguments. Read as they come, one call turns into a tool without arguments and arguments without a tool.
"""

from __future__ import annotations

import json
from typing import Any

_DECODER = json.JSONDecoder()


def _read_arguments(text: str) -> Any:
    """The arguments in ``text``; ``{"_raw": text}`` when they are not one JSON value.

    An empty object in front of the real one is the placeholder some providers open a call with."""
    if not text.strip():
        return {}
    try:
        return json.loads(text)
    except (ValueError, RecursionError):
        pass
    rest = text.strip()
    while rest.startswith("{"):
        try:
            value, end = _DECODER.raw_decode(rest)
        except (ValueError, RecursionError):
            break
        if value != {}:
            break
        rest = rest[end:].lstrip()
    if rest == text.strip():
        return {"_raw": text}
    try:
        return json.loads(rest)
    except (ValueError, RecursionError):
        return {"_raw": rest}


def _is_blank(arguments: Any) -> bool:
    return arguments is None or arguments == {} or (isinstance(arguments, str) and arguments.strip() in ("", "{}"))


def join_tool_calls(pieces: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Whole calls from ``{"id", "name", "arguments"}`` pieces, in the order they arrived.

    A nameless piece gives its arguments to a named call that has none. Several in a row go to the last calls in
    a row, in order, so "name, name, arguments, arguments" pairs up too. A nameless piece with nowhere to go is
    kept: the agent loop tells the model what is missing."""
    calls: list[dict[str, Any]] = []
    orphans: list[dict[str, Any]] = []

    def settle() -> None:
        waiting: list[dict[str, Any]] = []
        for call in reversed(calls):
            if not call["name"] or not _is_blank(call["arguments"]) or len(waiting) == len(orphans):
                break
            waiting.insert(0, call)
        for call, orphan in zip(waiting, orphans, strict=False):
            call["arguments"] = orphan["arguments"]
            call["id"] = call["id"] or orphan["id"]
        calls.extend(orphans[len(waiting):])
        orphans.clear()

    for piece in pieces:
        one = {"id": piece.get("id") or "", "name": str(piece.get("name") or "").strip(), "arguments": piece.get("arguments")}
        if one["name"]:
            settle()
            calls.append(one)
        elif not _is_blank(one["arguments"]):
            orphans.append(one)
    settle()
    for call in calls:
        arguments = call["arguments"]
        call["arguments"] = _read_arguments(arguments) if isinstance(arguments, str) else {} if arguments is None else arguments
    return calls
