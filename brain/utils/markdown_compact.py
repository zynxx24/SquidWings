"""Shrink Markdown before it reaches a model, without changing what it says.

The work is done in Rust (rust/core/src/markdown/compact.rs) on an exact port of markdown-it-py's
parser: the Markdown is parsed, not its HTML output used, because HTML costs more tokens than the
Markdown it came from. Code blocks stay byte for byte, while the padding and noise around them go.

Removed: comments, remote and embedded images, badges, horizontal rules, table padding, tracking
parameters in links, repeated blank lines.
Kept: all text, headings, lists, tables, code, emphasis, and link targets.
"""

from __future__ import annotations

from brain.utils import rust_core
from brain.utils.logger import get_logger

logger = get_logger(__name__)


def _report(result: tuple[str, str | None]) -> str:
    text, reason = result
    if reason:
        # A link the URL parser refuses (Python's ValueError) leaves the text as it was.
        logger.warning(f"[markdown] Could not compact: {reason}")
    return text


def compact_markdown(text: str) -> str:
    """Return the same content in fewer tokens. Never returns something longer."""
    return _report(rust_core.core().markdown.compact(text))


def fit_markdown(text: str, limit: int, query: str = "") -> str:
    """Compact, then keep every heading and the sections that matter most.

    A plain cut loses the end of a document without saying what was there. Keeping
    the headings tells the model what else exists, so it can ask for that part.
    """
    return _report(rust_core.core().markdown.fit(text, limit, query))


__all__ = ["compact_markdown", "fit_markdown"]
