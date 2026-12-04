"""Model tiers: how much scaffolding a model gets from the harness.

The patterns, the limits per tier and the AGENT_MAX_ROUNDS / AGENT_TURN_TOKEN_BUDGET readings are in Rust
(``rust/core/src/tiers.rs``); this module holds the Python types.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

from brain.utils import rust_core
from brain.utils.logger import get_logger

logger = get_logger(__name__)

_PROMPTS_DIR = Path(__file__).resolve().parents[2] / "brain" / "system_prompt"
_CONFIG_PATH = Path(__file__).resolve().parents[2] / "brain" / "config" / "models_config.yaml"
# Limits on cost, not on capability (the owner's rule, 2026-11-28): see tiers.rs.
_CONSTANTS = ("PROVIDER_CONTEXT_CHARS", "TOOL_RESULT_CHARS", "DEFAULT_TURN_TOKEN_BUDGET", "BRIEFING_CHARS",
              "SKILL_CHARS", "UNLIMITED_ROUNDS")


class Tier(IntEnum):
    """Ordered, so ``advisor tier > worker tier`` reads naturally."""

    LITE = 0
    STANDARD = 1
    FRONTIER = 2


@dataclass(frozen=True)
class Scaffold:
    """Per-tier limits.

    Attributes:
        tier: The tier these limits belong to.
        prompt_file: Operating protocol appended to the system prompt.
        max_tools: Tool schemas offered per request (None = all).
        max_iterations: Tool rounds before the model must write its answer.
        tool_result_chars: Longest tool result kept in the conversation.
        context_chars: Conversation size at which old tool results are dropped.
        stuck_after: Repeats or failures in a row before the loop intervenes.
        verify_rounds: Times a failed verification is sent back to the model.
        advisor_calls: Consultations with a stronger model per run.
        briefing_chars: Budget for auto-injected playbooks and vault notes.
        skill_chars: Budget for skill guides placed in the prompt (0 = the index only).
    """

    tier: Tier
    prompt_file: str
    max_tools: int | None
    max_iterations: int
    tool_result_chars: int
    context_chars: int
    stuck_after: int
    verify_rounds: int
    advisor_calls: int
    briefing_chars: int
    skill_chars: int


def _core() -> rust_core.HarnessCore:
    return rust_core.core().harness


_tiers: rust_core.HarnessTiers | None = None


def _patterns() -> rust_core.HarnessTiers:
    global _tiers
    if _tiers is None:
        found = _core().Tiers(str(_CONFIG_PATH))
        if found.warning:
            logger.warning(f"[harness] Could not read tier config: {found.warning}")
        _tiers = found
    return _tiers


@lru_cache(maxsize=32)  # three tiers times the few AGENT_MAX_ROUNDS values a process sees; frozen, so shared
def _scaffold(tier: int, rounds: int | None = None) -> Scaffold:
    row = _core().tier_scaffold(tier, rounds)
    return Scaffold(Tier(row[0]), *row[1:])


def __getattr__(name: str) -> Any:
    """The limits as constants, and ``_SCAFFOLDS`` (each tier's own limits), from the Rust core."""
    if name in _CONSTANTS:
        return getattr(_core(), name)
    if name == "_SCAFFOLDS":
        return {tier: _scaffold(tier) for tier in Tier}
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def tier_for(model_id: str) -> Tier:
    """Classify a model by its id. Unknown models get the middle tier."""
    return Tier(_patterns().tier_for(model_id))


def turn_token_budget() -> int:
    """Tokens one user turn may spend in all its model calls together (AGENT_TURN_TOKEN_BUDGET; 0/off = none).

    Every round resends the whole conversation, so an unlimited loop can burn millions of tokens on one
    message. When the budget runs out the agent writes what it finished and what is left; "lanjut" continues."""
    return _core().turn_token_budget()


def rounds_override() -> int | None:
    """Tool rounds per turn set by the owner in ``.env`` (AGENT_MAX_ROUNDS), or None for the tier's own.

    0, "unlimited", "none" or "off" lift the cap. The stuck guard still stops a model that repeats the same
    failing call."""
    return _core().rounds_override()


def scaffold_for(model_id: str) -> Scaffold:
    return _scaffold(tier_for(model_id), rounds_override())


def protocol_text(scaffold: Scaffold) -> str:
    """The operating protocol for a tier, or "" when it needs none."""
    text, warning = _core().protocol_text(str(_PROMPTS_DIR), scaffold.prompt_file)
    if warning:
        logger.warning(f"[harness] Missing protocol file: {warning}")
    return text
