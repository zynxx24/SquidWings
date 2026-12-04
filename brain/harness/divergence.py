"""Think wider: keep the model from handing over the same first idea every time.

A model asked twice for a design, an algorithm, a proof or a paragraph gives nearly the same answer twice, and the
same answer as every other model, because it stops at its first idea. This adds one block to a turn that has room
for choice. The block:

* names the autopilot answers of that kind of work, so they become the baseline to beat, not the answer;
* draws three axes along which real alternatives differ, and three lenses (reframings), skipping the ones used
  lately in any chat (``brain.utils.style_history``), so consecutive turns push in different directions;
* asks for a few genuinely different approaches, the strongest (or a blend) chosen with a reason, and a proof that
  fits the work: run the code, solve the maths a second way, check the page against its direction.

The catalog is ``input/think/lenses.yaml``; editing it applies on the next turn. ``THINK_WIDER=off`` switches it off.
The block goes after the cached prompt prefix, so it costs a few hundred tokens and no cache.

The work is done by the Rust core (``rust/core/src/divergence.rs``); this module names the files.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from brain.config.constants import TaskType
from brain.utils import rust_core, style_history

LENSES_FILE = Path(__file__).resolve().parents[2] / "input" / "think" / "lenses.yaml"


def _core() -> rust_core.HarnessCore:
    return rust_core.core().harness


def _task(task_type: TaskType | str | None) -> str | None:
    return str(task_type) if task_type else None


def enabled() -> bool:
    return _core().think_enabled()


def catalog() -> dict[str, dict[str, Any]]:
    """The domains of lenses.yaml (design, code, math, writing, reason, data), read again when it changes."""
    return _core().think_catalog(str(LENSES_FILE))


def domains_for(task_type: TaskType | str | None, text: str) -> list[str]:
    """The kinds of work a request is, most fitting first. Words weigh more than the task type, because a
    "code" request to build a dashboard is a design question as much as a code one."""
    return _core().think_domains(str(LENSES_FILE), _task(task_type), text or "")


def worth_it(text: str, domains: list[str]) -> bool:
    """A turn with room for choice: not a greeting, a yes, or a two-word reply."""
    return _core().think_worth_it(text or "", list(domains))


def block(task_type: TaskType | str | None, text: str, seed: int | None = None, remember: bool = True) -> str:
    """The "think wider" block for this turn, or "" when the turn has nothing to choose. ``seed`` draws as
    ``random.Random(seed)`` would (tests); without it the draw is random."""
    return _core().think_block(str(LENSES_FILE), str(style_history.path()), _task(task_type), text or "", seed, remember)


def temperature_for(domains: list[str], current: float) -> float:
    """Creative work samples a little wider; code and maths keep their precision."""
    return _core().think_temperature(list(domains), float(current))
