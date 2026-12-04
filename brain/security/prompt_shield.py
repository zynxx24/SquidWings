"""
brain.security.prompt_shield - Heuristic prompt-injection / jailbreak detection.

Untrusted text (tool output, retrieved documents, user-supplied snippets) is scanned for patterns that commonly
indicate an attempt to override the system prompt or exfiltrate instructions. This is a *cheap first line of
defence*: it scores evidence and blocks only above a threshold, so ordinary technical prose mentioning
"instructions" or "system prompt" is not rejected.

Patterns carry weights; the score is the sum of matched weights, capped at 1.0. Folding (NFKC, zero-width and
control characters dropped) and matching are Rust (``rust/core/src/prompt_shield.rs`` on the Python-exact regex
engine ``pyre.rs``), the same answers as the old Python module on 15,007 texts and every Unicode code point.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from brain.utils import rust_core

__all__ = ["PromptShield", "Severity", "ShieldVerdict", "normalise"]


class Severity(StrEnum):
    """Coarse severity band derived from a verdict score."""

    NONE = "none"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    CRITICAL = "critical"

    @classmethod
    def from_score(cls, score: float) -> Severity:
        if score <= 0.0:
            return cls.NONE
        if score < 0.35:
            return cls.LOW
        if score < 0.6:
            return cls.MEDIUM
        if score < 0.85:
            return cls.HIGH
        return cls.CRITICAL


@dataclass(frozen=True, slots=True)
class ShieldVerdict:
    """Result of inspecting one piece of untrusted text."""

    score: float = 0.0
    matches: tuple[str, ...] = ()
    severity: Severity = Severity.NONE
    threshold: float = 0.6

    @property
    def is_clean(self) -> bool:
        """True when nothing suspicious was found."""
        return not self.matches

    @property
    def should_block(self) -> bool:
        """True when the evidence is strong enough to reject the input."""
        return self.score >= self.threshold

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 3),
            "matches": list(self.matches),
            "severity": self.severity.value,
            "blocked": self.should_block,
        }


def normalise(text: str) -> str:
    """Fold unicode lookalikes, drop zero-width and control characters, collapse spaces and tabs."""
    return str(rust_core.core().guard.shield_normalise(text))


class PromptShield:
    """Scores untrusted text for prompt-injection evidence."""

    __slots__ = ("block_threshold",)

    def __init__(self, *, block_threshold: float = 0.6) -> None:
        """Create a shield; ``block_threshold`` is the score at which ``should_block`` becomes True."""
        if not 0.0 < block_threshold <= 1.0:
            raise ValueError("block_threshold must be in (0.0, 1.0]")
        self.block_threshold = block_threshold

    def inspect(self, text: str) -> ShieldVerdict:
        """Inspect ``text`` and return a verdict."""
        score, hits = rust_core.core().guard.shield_inspect(text or "")
        return ShieldVerdict(
            score=score,
            matches=tuple(hits),
            severity=Severity.from_score(score),
            threshold=self.block_threshold,
        )

    def is_clean(self, text: str) -> bool:
        """Convenience predicate: True when no pattern matched."""
        return self.inspect(text).is_clean

    def should_block(self, text: str) -> bool:
        """Convenience predicate: True when the input should be rejected."""
        return self.inspect(text).should_block

    def __repr__(self) -> str:
        return f"PromptShield(patterns=9, block_threshold={self.block_threshold})"
