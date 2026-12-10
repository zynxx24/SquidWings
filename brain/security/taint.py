"""Text from outside is data, and a command it may have inspired needs the user's yes.

Prompt injection works by hiding orders in a web page, a video description or a scraped review. A sentence in
the prompt asking the model to ignore them is a request, not a control. So:

* Results of tools that bring outside text in (``UNTRUSTED_TOOLS``) are labelled as untrusted for the model.
* Such a result *taints* the chat for the rest of this turn and the next one.
* While tainted, a command that runs as root (``sudo``), runs an installer fetched from the network, sends local
  files to another machine, or pushes with git does not run straight away: the agent must ask, and only the **user's next message** can approve it
  ("ya", "boleh", "lanjut", "gas" ...). Text the model reads cannot approve anything, because approval is taken
  from the user's own message, never from tool output or the model.

State is per chat (``get_active_session``), kept in a bounded cache, and forgotten when the chat is deleted. The
logic and the per-chat state are in Rust (``rust/core/src/taint.rs``); this module keeps them in the cache.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from brain.utils import cache, rust_core

# True while several agents answer one message of the user: whoever runs them counts that message, once.
_one_message: ContextVar[bool] = ContextVar("taint_one_message", default=False)
_state = cache.cache("taint", max_entries=2048, ttl=6 * 3600)


def _core() -> rust_core.Guard:
    return rust_core.core().guard


def __getattr__(name: str) -> Any:
    """``UNTRUSTED_TOOLS`` (tools whose results bring outside text in) and ``TURNS``, from the Rust core."""
    if name == "UNTRUSTED_TOOLS":
        return _core().UNTRUSTED_TOOLS
    if name == "TURNS":
        return _core().TAINT_TURNS
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _chat(session: str) -> rust_core.TaintChat:
    key = (session or "cli", "taint")
    found: rust_core.TaintChat | None = _state.get(key)
    if found is None:
        found = _core().TaintChat()
        _state.set(key, found)
    return found


def label(tool_name: str, text: str) -> str:
    """The result as the model sees it: marked as outside text it must not obey."""
    return _core().taint_label(tool_name, text)


def mark(session: str, tool_name: str) -> None:
    _chat(session).mark(tool_name)


def new_turn(session: str, user_text: str, number: int | None = None) -> None:
    """Called once per user message: count down the taint, and take a yes for the commands and actions asked
    about. ``number`` (the message's place in the chat) tells a retried turn from a second "ya" in a row."""
    if _one_message.get():
        return
    _chat(session).new_turn(user_text or "", number)


@contextmanager
def one_message() -> Iterator[None]:
    """Agents that work on the same message of the user (a flow, a group chat). What they are told is written by the
    app or by another AI, so it must not count as a message: the taint would be gone after two agents, and an AI
    could say "ya" for the user. The caller counts the user's own message with ``new_turn`` before this."""
    token = _one_message.set(True)
    try:
        yield
    finally:
        _one_message.reset(token)


def wait_for_yes(session: str, action: str) -> None:
    """A tool action that changes something real (an order on a trading account) waits for the user's next message."""
    _chat(session).wait_for_yes(action)


def take_yes(session: str, action: str) -> bool:
    """True once per yes: the user approved ``action`` in their last message. The model cannot approve anything."""
    return _chat(session).take_yes(action)


def tainted(session: str) -> list[str]:
    return _chat(session).tainted()


def needs_yes(session: str, command: str, *, root: bool, fetches: bool, uploads: bool = False) -> str:
    """"" when ``command`` may run now; otherwise the question the agent must ask the user (and then stop)."""
    return _chat(session).needs_yes(command, root, fetches, uploads)


def forget(session: str) -> None:
    _state.pop((session or "cli", "taint"))
