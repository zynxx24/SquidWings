"""Design partner rotation: design requests take turns among the ``pool: design`` skills.

A design request gets one of them: the one it names, else the one awake in the chat, else the one used
longest ago across all chats (``rust/core/src/skills/book.rs``). ``claim_design_partner`` records the
pick in the shared history so the next chat gets another one.
"""

from __future__ import annotations

from collections.abc import Iterable

from skills.loader import Skill
from skills.selection import _PARTNER_HISTORY, _history, book

DESIGN_POOL = "design"


def pool_members(pool: str, task: str = "") -> list[Skill]:
    return book().pool_members(pool, task)


def design_partner(user_input: str, task: str = "", active: Iterable[str] = ()) -> Skill | None:
    """The design guide this request gets, or None when it is not design work. Reads the shared
    history but never writes it."""
    return book().design_partner(user_input, task, list(active), _history)


def claim_design_partner(user_input: str, task: str = "", active: Iterable[str] = ()) -> str | None:
    """Pick this request's design partner and, when it is new to the chat, record it in the shared
    history. Returns its name, to be woken for the session."""
    active = list(active)
    partner = design_partner(user_input, task, active)
    if partner is None:
        return None
    if partner.name not in set(active):
        try:
            from brain.utils import style_history

            style_history.remember(_PARTNER_HISTORY, partner.name)
        except Exception:  # noqa: BLE001
            pass
    return partner.name
