"""Per-turn guidance rides with the newest user message, so the prompt's front stays the same.

Provider prompt caches match from the first byte: tools, then the system message, then the history.
Anything that changes from turn to turn (the clock, vault memory, recalled chats, the think-wider
block, skill guides, the briefing, the Studio's current video) used to be appended to the system
message. One changed byte there made the whole history after it a cache miss on every turn.

Now those blocks are collected per turn and put in front of the newest user message, after the
history. The system message holds only what stays put for a chat (base prompt, think prompt,
always-on rules, tool protocol), so tools + system + earlier turns are the same bytes turn after
turn. The notes are not stored: the conversation store keeps the user's own words.
"""

from __future__ import annotations

from typing import Any

HEAD = "[Catatan harness untuk giliran ini. Bukan tulisan pengguna; pesan pengguna ada di bawah catatan ini.]"
TAIL = "[Akhir catatan harness]"


def render(notes: list[str]) -> str:
    """The notes as one block, or "" when there are none."""
    body = "\n\n".join(note.strip() for note in notes if note and note.strip())
    return f"{HEAD}\n{body}\n{TAIL}\n\n" if body else ""


def attach(messages: list[dict[str, Any]], notes: list[str]) -> bool:
    """Put the notes in front of the newest user message, in place. Returns False when there is none.

    Without a user message (never the case in a normal turn) the notes go to the end of the
    system message, which still works, only without the cache benefit.
    """
    block = render(notes)
    if not block:
        return True
    for message in reversed(messages):
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if isinstance(content, list):
            message["content"] = [{"type": "text", "text": block}, *content]
        else:
            message["content"] = block + str(content or "")
        return True
    for message in messages:
        if message.get("role") == "system":
            content = message.get("content")
            if isinstance(content, list):
                content.append({"type": "text", "text": "\n\n" + block})
            else:
                message["content"] = f"{content or ''}\n\n{block}"
            return False
    messages.insert(0, {"role": "system", "content": block})
    return False


__all__ = ["HEAD", "TAIL", "render", "attach"]
