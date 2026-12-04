"""
brain.classifier.intent_classifier — Main intent classification entry point.

Orchestrates keyword rules, pattern matching, and confidence scoring
to classify user input into a TaskType.
"""

from __future__ import annotations

import copy
from typing import Any

from brain.classifier import ClassificationResult
from brain.classifier.llm_classifier import LLMIntentClassifier
from brain.config.constants import CLASSIFICATION_CONFIDENCE_THRESHOLD, TaskType
from brain.utils import rust_core
from brain.utils.cache import cache
from brain.utils.logger import get_logger

logger = get_logger(__name__)
# LLM classifications of recent requests (normalised text -> result): one model call per distinct request.
_LLM_CACHE = cache("classifier.llm", max_entries=512, ttl=3600)

_CHITCHAT_MAX_WORDS = 3


def _rules() -> Any:
    return rust_core.core().classifier


def _result(raw: tuple[str, float, list[tuple[str, float]], list[str]]) -> ClassificationResult:
    task, confidence, scores, rules = raw
    return ClassificationResult(TaskType(task), confidence, dict(scores), list(rules))


def not_a_new_picture(text: str) -> bool:
    """True when an "image" request is really UI work or about a picture that already exists."""
    return bool(_rules().not_a_new_picture(text))


def _second_choice(result: ClassificationResult) -> ClassificationResult:
    """The best other task type, or ACTIVITY (which has file tools) when there is none."""
    return _result(_rules().second_choice(result.task_type.value, result.confidence,
                                          list(result.all_scores.items()), result.matched_rules))


class IntentClassifier:
    """Classifies user input into a TaskType.

    Pipeline (Rust, rust/core/src/classifier.rs): keyword matching, pattern matching, combined scores; an
    "image" request that is really UI work or about an existing picture takes the second choice. Uncertain
    messages may be refined by a model (``classify_async``).

    Usage:
        classifier = IntentClassifier()
        result = classifier.classify("buatkan kode python sorting")
        print(result.task_type)  # TaskType.CODE
        print(result.confidence)  # 0.95
    """

    def __init__(
        self,
        confidence_threshold: float = CLASSIFICATION_CONFIDENCE_THRESHOLD,
        default_type: TaskType = TaskType.ACTIVITY,
        llm_classifier: LLMIntentClassifier | None = None,
    ) -> None:
        self.confidence_threshold = confidence_threshold
        self.default_type = default_type
        self._llm_classifier = llm_classifier

    def classify(self, user_input: str) -> ClassificationResult:
        """Classify user input into a TaskType.

        Args:
            user_input: The user's text input.

        Returns:
            ClassificationResult with task_type and confidence.
        """
        result = _result(_rules().classify(user_input))

        # Step 4: Log and return
        logger.info(
            f"[classifier] '{user_input[:50]}...' → "
            f"{result.task_type.value} (conf={result.confidence:.2f})"
        )

        return result

    async def classify_async(self, user_input: str) -> ClassificationResult:
        """Use the LLM only when inexpensive heuristics are uncertain."""
        result = self.classify(user_input)
        if (
            self._llm_classifier is None
            or not user_input.strip()
            or result.confidence >= self.confidence_threshold
            # "ok", "makasih": nothing here is worth a model call and its latency.
            or len(user_input.split()) <= _CHITCHAT_MAX_WORDS
        ):
            return result
        key = " ".join(user_input.lower().split())[:2000]
        cached = _LLM_CACHE.get(key)
        if cached is not None:
            # The same request classified a moment ago: no second model call for the same answer.
            remembered: ClassificationResult = copy.deepcopy(cached)
            if remembered.confidence >= result.confidence:
                remembered.matched_rules = [*result.matched_rules, *remembered.matched_rules, "llm_cache"]
                return remembered
            return result
        refined: ClassificationResult | None
        try:
            refined = await self._llm_classifier.classify(user_input)
            if refined is not None:
                _LLM_CACHE.set(key, copy.deepcopy(refined))
        except Exception as exc:
            # Auxiliary classification failures must not fail the request.
            logger.warning(f"[classifier] LLM fallback failed: {exc}")
            result.matched_rules = [
                *result.matched_rules,
                "llm_fallback:error",
            ]
            return result

        if refined is not None and refined.task_type == TaskType.GENERATE_IMG and not_a_new_picture(user_input):
            refined = _second_choice(refined)
        if refined is not None and refined.confidence >= result.confidence:
            refined.matched_rules = [
                *result.matched_rules,
                *refined.matched_rules,
            ]
            logger.info(
                f"[classifier] LLM fallback: {result.task_type.value} -> "
                f"{refined.task_type.value} (conf={refined.confidence:.2f})"
            )
            return refined

        reason = "unavailable" if refined is None else "lower_confidence"
        result.matched_rules = [
            *result.matched_rules,
            f"llm_fallback:{reason}",
        ]
        return result

    def classify_with_difficulty(
        self, user_input: str
    ) -> tuple[ClassificationResult, str]:
        """Classify input and estimate difficulty.

        Uses simple heuristics to guess difficulty:
        - Short/simple input → easy
        - Medium complexity → medium
        - Long/complex/multiple requirements → hard

        Args:
            user_input: The user's text input.

        Returns:
            Tuple of (ClassificationResult, difficulty).
        """
        result = self.classify(user_input)
        return result, self.estimate_difficulty(user_input)

    async def classify_async_with_difficulty(
        self, user_input: str
    ) -> tuple[ClassificationResult, str]:
        result = await self.classify_async(user_input)
        return result, self.estimate_difficulty(user_input)

    @staticmethod
    def estimate_difficulty(user_input: str) -> str:
        """Estimate routing difficulty (easy, medium, hard) independently of intent detection."""
        return str(_rules().estimate_difficulty(user_input))
