"""Per-run harness state handed to the agent loop."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, replace
from typing import TYPE_CHECKING, Any

from .tiers import Scaffold, Tier

if TYPE_CHECKING:
    from .references import Gate


@dataclass
class HarnessStats:
    """What the harness did during a run. Sent to the UI and kept in logs."""

    tier: str = ""
    tools_offered: int = 0
    repairs: int = 0
    nudges: int = 0
    compactions: int = 0
    verify_rounds: int = 0
    advisor_calls: int = 0
    escalated_to: str = ""
    playbooks_used: int = 0
    skills_used: list[str] = field(default_factory=list)
    playbook_saved: bool = False
    verified: list[str] = field(default_factory=list)
    unresolved: list[str] = field(default_factory=list)
    out_of_budget: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def fit_window(scaffold: Scaffold, window_tokens: int) -> Scaffold:
    """Keep one turn's tool work inside the model's window: about 3 characters a token, which leaves room for
    the system prompt and the answer. The six newest results are never blanked, so six of them must fit."""
    if window_tokens <= 0:
        return scaffold
    chars = window_tokens * 3
    return replace(scaffold, context_chars=min(scaffold.context_chars, chars),
                   tool_result_chars=min(scaffold.tool_result_chars, max(8_000, chars // 6)))


@dataclass(frozen=True)
class RunLimits:
    """Caps for a run that shares its time and tokens, such as a team member.

    Each model round resends the whole conversation, so rounds and context size
    multiply. A small model's normal limits allow about 500k tokens for one agent.
    """

    max_rounds: int
    tokens: int
    deadline: float
    context_chars: int = 24_000
    tool_result_chars: int = 6_000
    max_tools: int = 10
    briefing_chars: int = 500
    skill_chars: int = 1_500
    # Long jobs such as a video build need room to read a kit and write files, even on a cheap
    # model. With this set, the limits above are used as given instead of only shrinking the tier's.
    override_tier: bool = False
    started_at: float = 0.0
    # Share of the budget after which the agent is told to write its result now.
    warn_at: float = 0.7
    # Share after which an agent that has written nothing yet is told to start writing.
    idle_at: float = 0.35
    # The only tools this run may call (an agent that answers customers). None means no such limit. Calls to
    # anything else are refused even when the model names them, and skills and playbooks are left out.
    only_tools: frozenset[str] | None = None
    # Tools offered on top of the usual choice, such as the data tools a team agent was granted.
    extra_tools: tuple[str, ...] = ()

    def apply(self, scaffold: Scaffold) -> Scaffold:
        """A shared run keeps its rounds, tokens and time budget, but never sees less than the tier allows:
        what a model may read (context, tool results, tools, briefing, skills) is only ever raised here,
        because the owner's rule is that only the provider's context window limits it."""
        rounds = self.max_rounds if self.override_tier else min(scaffold.max_iterations, self.max_rounds)
        return replace(
            scaffold,
            max_iterations=rounds,
            context_chars=max(scaffold.context_chars, self.context_chars),
            tool_result_chars=max(scaffold.tool_result_chars, self.tool_result_chars),
            # 0 is a deliberate "answer without tools" (a gate), not a size limit
            max_tools=0 if self.max_tools == 0 else None if scaffold.max_tools is None else max(scaffold.max_tools, self.max_tools),
            briefing_chars=max(scaffold.briefing_chars, self.briefing_chars),
            skill_chars=max(scaffold.skill_chars, self.skill_chars),
            verify_rounds=min(scaffold.verify_rounds, 1),
            advisor_calls=0,
        )

    def exceeded(self, tokens_used: int) -> bool:
        return tokens_used >= self.tokens or time.time() >= self.deadline

    def used(self, tokens_used: int, rounds_used: int, max_rounds: int) -> float:
        """The largest share used of tokens, rounds, and (when the start is known) time."""
        shares = [tokens_used / max(1, self.tokens), rounds_used / max(1, max_rounds)]
        if self.started_at and self.deadline > self.started_at:
            shares.append((time.time() - self.started_at) / (self.deadline - self.started_at))
        return max(shares)


@dataclass
class Harness:
    """Everything the loop needs to supervise one run.

    Attributes:
        scaffold: Limits for the model's tier.
        tools: Schemas offered to the model on each request.
        parameters: JSON schema of every registered tool, for validation.
        disabled_tools: Tools refused even if the model names them directly.
        user_input: The user's request, for the advisor and playbooks.
        text_tools: Read tool calls from the reply text. For models without native
            tool calling, which get no ``tools`` payload.
        workspace: Directory relative paths and commands resolve against.
        advisor_model: Stronger model to consult when stuck, if one is available.
        on_event: Progress callback for the UI.
        on_reset: Tells the UI to discard text it has already shown.
        limits: Time and token caps, for runs that share a budget.
        references: The reference gate (references.py).
    """

    scaffold: Scaffold
    tools: list[dict[str, Any]] = field(default_factory=list)
    parameters: dict[str, dict[str, Any]] = field(default_factory=dict)
    disabled_tools: frozenset[str] = frozenset()
    user_input: str = ""
    text_tools: bool = False
    workspace: str = ""
    advisor_model: str | None = None
    # A strong model on another provider, for writing the answer when this one fails after tool work
    # (its provider ran out of accounts or quota, which a retry on the same model cannot fix).
    recovery_model: str | None = None
    max_output: int = 0
    on_event: Callable[[dict[str, Any]], None] | None = None
    on_reset: Callable[[], None] | None = None
    limits: RunLimits | None = None
    # Checks every source the run claims, in files and in the answer. None for a run held to a short tool list.
    references: Gate | None = None
    stats: HarnessStats = field(default_factory=HarnessStats)

    def __post_init__(self) -> None:
        self.stats.tier = Tier(self.scaffold.tier).name.lower()
        self.stats.tools_offered = len(self.tools)

    def emit(self, **event: Any) -> None:
        if self.on_event:
            self.on_event(event)
