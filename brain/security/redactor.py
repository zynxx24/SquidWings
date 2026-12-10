"""
brain.security.redactor — Outbound secret scrubbing.

Every string that leaves the process (logs, audit records, HTTP payloads, error messages, web responses) should
pass through a Redactor. Detection is pattern-based and intentionally conservative: false positives only cost
readability, false negatives leak credentials.

The patterns and the walk over structured data are Rust (``rust/core/src/redactor.rs``), run by a port of
Python's own regex engine (``rust/core/src/pyre.rs``), so every text is masked exactly as the old Python module
masked it (checked on 12,433 texts in ``tests/eval_data/guard_golden.json.gz``).
"""

from __future__ import annotations

import functools
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from brain.utils import rust_core

MASK = "***REDACTED***"


def _guard() -> Any:
    return rust_core.core().guard


def _is_sensitive_key(key: str) -> bool:
    """Keys whose values are always masked in structured data (exact names, or a hint such as "token")."""
    return bool(_guard().sensitive_key(key))


@dataclass
class Redactor:
    """Scrub secrets from text and structured payloads.

    Args:
        mask: Replacement token.
        max_depth: Recursion limit for structured redaction.
        max_items: Cap on list/tuple elements inspected.
        max_string: Long strings are truncated after redaction.
        keep_code: Leave code and prose readable (``password = form.password``); literals stay masked. For tool
            results the model reads and edits, never for logs or audit records.
    """

    mask: str = MASK
    max_depth: int = 6
    max_items: int = 100
    max_string: int = 8000
    keep_code: bool = False

    def scrub(self, text: str) -> str:
        """Return ``text`` with every detected secret masked."""
        if not text:
            return text
        return str(_guard().redact_scrub(text, self.mask, self.max_string, self.keep_code))

    def contains_secret(self, text: str) -> bool:
        """True when any pattern matches. Cheaper than scrubbing."""
        return bool(_guard().redact_contains(text))

    def find(self, text: str) -> list[str]:
        """Return the *names* of patterns that matched (never the values)."""
        return list(_guard().redact_find(text))

    def scrub_obj(self, value: Any) -> Any:
        """Recursively redact a JSON-like structure: sensitive keys masked wholesale, other strings scrubbed."""
        return _guard().redact_obj(value, self.mask, self.max_depth, self.max_items, self.max_string, self.keep_code)

    def scrub_lines(self, lines: Iterable[str]) -> list[str]:
        return [self.scrub(line) for line in lines]


@functools.lru_cache(maxsize=1)
def _default() -> Redactor:
    return Redactor()


def redact(value: Any) -> Any:
    """Module-level convenience wrapper around the shared Redactor."""
    return _default().scrub_obj(value)


def redact_text(text: str) -> str:
    """Scrub a single string using the shared Redactor."""
    return _default().scrub(text)
