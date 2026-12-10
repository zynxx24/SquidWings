"""Choosing skills for a request: thin calls into ``rust/core/src/skills/book.rs``.

The Rust ``SkillBook`` holds every loaded skill with IDF-weighted trigger scores (a trigger shared by
many skills says little, a rare one says a lot). It wakes contextual skills, picks the guides for a
prompt with the built-in companions and one rotating design partner, and writes the prompt's index.
This module keeps the book in step with ``load_all`` and supplies what lives in Python: the stored
GitHub skills, the BM25 search over them, and the shared design history.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from functools import lru_cache

from brain.utils import rust_core
from skills.loader import Skill, _load_all_cached, load_all

_PARTNER_HISTORY = "design-skill"   # brain.utils.style_history medium; shared across chats on purpose


def clear_indexes() -> None:
    _book.cache_clear()
    _index.cache_clear()


@lru_cache(maxsize=1)
def _book() -> rust_core.SkillBook:
    return rust_core.core().SkillBook(_load_all_cached().values())


def book() -> rust_core.SkillBook:
    """The book over the current skills; rebuilt when a skill file changes."""
    load_all()
    return _book()


def _history() -> list[str]:
    """Design guides used across chats, oldest first (read only when the rotation needs it)."""
    from brain.utils import style_history

    return style_history.recent(_PARTNER_HISTORY)


def _hits(words: Iterable[str], text: str) -> int:
    return rust_core.core().SkillBook.hits(words, text)


def _score(skill: Skill, text: str) -> float:
    """How strongly a lowercased request calls for the skill. 0 when no trigger matches."""
    return book().score(skill.name, text)


@lru_cache(maxsize=1)
def _index() -> rust_core.Index:
    """BM25 over active and stored skills, for load_skill(search=...)."""
    pool = {**{s.name: s for s in stored_all().values()}, **_load_all_cached()}
    return rust_core.core().Index({name: [(name.replace("-", " "), 3.0), (" ".join(s.triggers), 2.0), (s.description, 1.0)]
                                   for name, s in pool.items()})


def stored_all() -> dict[str, Skill]:
    try:
        from skills import sources

        return sources.stored()
    except Exception:  # noqa: BLE001
        return {}


def rank(query: str, limit: int = 10) -> list[tuple[str, float]]:
    """Active and stored skills for a free-text need, best first."""
    return _index().rank(query, limit=limit)


def woken(user_input: str, task: str = "") -> list[str]:
    """Contextual skills this request calls for; one limited to other tasks stays asleep."""
    return book().woken(user_input, task)


def select(user_input: str, limit: int = 2, active: Iterable[str] = (), task: str = "") -> list[Skill]:
    """Skills whose triggers appear in the request, most relevant first, then their companions."""
    return book().select(user_input, limit, list(active), task, _history)


def companions(text: str, picked: list[str]) -> list[Skill]:
    """Built-in skills that come with this work: a picked skill they accompany, or their own trigger."""
    return book().companions(text, picked)


def lead(picked: Iterable[str]) -> Skill | None:
    """The guide that leads these picked guides (names, most relevant first): one with ``leads`` that has
    work to lead here. The others then support it."""
    return book().lead(list(picked))


def tools_for(active: Iterable[str]) -> list[str]:
    """Tools the awake contextual skills need."""
    return book().tools_for(list(active))


def visible(active: Iterable[str] = (), task: str = "") -> list[Skill]:
    """Skills the model is told about: core ones meant for this task, plus contextual ones awake in the session."""
    return book().visible(list(active), task)


def index_max() -> int:
    """Most skills listed in one prompt's index. 0 (default) lists them all, the most relevant first.
    ``SKILL_INDEX_MAX`` > 0 shortens the list."""
    try:
        value = int(os.getenv("SKILL_INDEX_MAX", "0"))
    except ValueError:
        return 0
    return max(3, value) if value > 0 else 0


def index_text(active: Iterable[str] = (), task: str = "", query: str = "") -> str:
    """One line per skill, so the model knows what it can ask for. With many skills, at most
    ``index_max()`` are listed: awake ones, then those this request calls for, then the best BM25
    matches; ``load_skill(search=...)`` finds the rest."""
    current = book()
    active = list(active)
    shown = len(current.visible(active, task))
    if not shown:
        return ""
    ranked = dict(rank(query, limit=shown * 2)) if query else {}
    return current.index_text(active, task, query, ranked, index_max(), _stored_count())


def _stored_count() -> int:
    try:
        from skills import sources

        return len(sources.stored())
    except Exception:  # noqa: BLE001
        return 0
