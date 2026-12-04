"""
brain.security.policy_engine - Declarative allow / ask / deny policy for tool calls.

Rules are evaluated highest-priority-first with first-match-wins semantics. A rule matches when its tool list
covers the tool name (or is empty / ``"*"``) *and* every ``arg_patterns`` entry is found in the corresponding
argument. When no rule matches, ``default`` applies; in ``strict`` mode an unmatched tool is denied.

The built-in rules and the matching are in Rust (``rust/core/src/policy.rs``); this module holds the Python types.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from brain.utils import rust_core

__all__ = ["Decision", "PolicyEngine", "PolicyError", "PolicyResult", "Rule"]


def _core() -> rust_core.Guard:
    return rust_core.core().guard


def __getattr__(name: str) -> Any:
    """``SHELL_TOOLS``: the tools that run shell commands, from the Rust core."""
    if name == "SHELL_TOOLS":
        return _core().SHELL_TOOLS
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class PolicyError(Exception):
    """Base error for the policy layer."""


class Decision(StrEnum):
    """Three-way verdict produced by the policy engine."""

    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"

    @classmethod
    def parse(cls, value: Any) -> Decision:
        """Coerce a string or enum value into a Decision."""
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).strip().lower())
        except ValueError as exc:
            allowed = ", ".join(d.value for d in cls)
            raise PolicyError(f"unknown decision {value!r} (expected one of: {allowed})") from exc


@dataclass(frozen=True, slots=True)
class Rule:
    """A single policy rule.

    Attributes:
        name: Stable identifier, surfaced in verdicts and audit records.
        action: What to do when the rule matches.
        tools: Tool names this rule applies to. Empty or ``["*"]`` means all.
        arg_patterns: Mapping of argument name -> regex searched for in ``str(argument)``.
        reason: Human-readable justification.
        priority: Higher wins. Rules are evaluated in descending order.
    """

    name: str
    action: Decision
    tools: tuple[str, ...] = ()
    arg_patterns: Mapping[str, str] = field(default_factory=dict)
    reason: str = ""
    priority: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "action", Decision.parse(self.action))
        object.__setattr__(self, "tools", tuple(self.tools))
        object.__setattr__(self, "arg_patterns", dict(self.arg_patterns))
        # Compile eagerly so a bad regex fails at load time, not mid-run.
        try:
            _core().policy_check_rule(self.name, list(self.arg_patterns.items()))
        except ValueError as exc:
            raise PolicyError(str(exc)) from exc

    def spec(self) -> rust_core.RuleSpec:
        return (self.name, self.action.value, list(self.tools), list(self.arg_patterns.items()), self.reason,
                self.priority)


@dataclass(frozen=True, slots=True)
class PolicyResult:
    """Outcome of evaluating one tool call."""

    decision: Decision
    rule: str = ""
    reason: str = ""


class PolicyEngine:
    """Evaluates tool calls against an ordered rule set."""

    __slots__ = ("rules", "default", "strict", "_policy")

    def __init__(self, rules: Iterable[Rule] | None = None, *, default: Decision = Decision.ALLOW,
                 strict: bool = False) -> None:
        """Build an engine.

        Args:
            rules: Rules to evaluate. ``None`` loads the built-in rules; pass ``[]`` for an empty set.
            default: Decision when no rule matches.
            strict: When True, unmatched tools are denied outright.
        """
        if rules is None:
            source = [Rule(name=n, action=Decision(a), tools=tuple(t), arg_patterns=dict(p), reason=r, priority=pr)
                      for n, a, t, p, r, pr in _core().policy_baseline()]
        else:
            source = list(rules)
        self.rules: list[Rule] = sorted(source, key=lambda r: r.priority, reverse=True)
        self.default = Decision.parse(default)
        self.strict = strict
        self._policy = _core().Policy([r.spec() for r in self.rules], self.default.value, strict)

    def evaluate(self, tool_name: str, arguments: Mapping[str, Any] | None = None) -> PolicyResult:
        """Return the verdict for ``tool_name`` called with ``arguments``."""
        decision, rule, reason = self._policy.evaluate(tool_name, dict(arguments or {}))
        return PolicyResult(decision=Decision(decision), rule=rule, reason=reason)

    def __len__(self) -> int:
        return len(self.rules)

    def __repr__(self) -> str:
        return f"PolicyEngine(rules={len(self.rules)}, default={self.default.value!r}, strict={self.strict})"
