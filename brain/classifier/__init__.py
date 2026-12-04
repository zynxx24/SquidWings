"""
brain.classifier — Intent classification.

The rules (keywords, patterns, scoring, difficulty, "lanjut" detection) are Rust: rust/core/src/classifier.rs,
reached as ``rust_core.core().classifier``. Python keeps the model fallback for uncertain messages.
"""

from __future__ import annotations

from dataclasses import dataclass

from brain.config.constants import TaskType


@dataclass
class ClassificationResult:
    """Result of intent classification.

    Attributes:
        task_type: The classified task type.
        confidence: Confidence score (0.0 - 1.0).
        all_scores: Scores for all task types.
        matched_rules: Rules that contributed to the classification.
    """
    task_type: TaskType
    confidence: float
    all_scores: dict[str, float]
    matched_rules: list[str]

    @property
    def is_confident(self) -> bool:
        """Check if confidence exceeds threshold."""
        return self.confidence >= 0.6
