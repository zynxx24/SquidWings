"""Our own adjustments for skills cloned from GitHub. The upstream skill itself is never edited.

An adapter is ``skills/adapters/<skill name>.md``::

    ---
    skill: google-maps
    upstream: guide      # inline (default) or guide
    fallback: true       # optional
    ---
    What this harness does differently: which of our tools to use, when the guide applies...

* ``upstream: inline``: the skill's text is the adapter, then the upstream guide unchanged.
  For short guides (Ponytail, Obsidian).
* ``upstream: guide``: the skill's text is the adapter alone, and the upstream guide is one
  ``load_skill(name, file="SKILL.md")`` away. For long guides the model rarely needs in full
  (Google Maps Platform, graphify), so a question about a cafe does not cost 25 KB of prompt.
* ``fallback: true``: while the upstream clone is missing (first start, offline), the adapter
  alone stands in as the skill, so the feature keeps working.

Routing (triggers, context, tools, scope) stays in ``sources.json`` like every other GitHub skill.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from brain.utils import rust_core
from brain.utils.rust_core import Adapter  # read by rust/core/src/skills/adapters.rs

ADAPTERS_DIR = Path(__file__).resolve().parent / "adapters"
UPSTREAM_GUIDE = "SKILL.md"


@lru_cache(maxsize=1)
def all_adapters() -> dict[str, Adapter]:
    return rust_core.core().load_adapters(ADAPTERS_DIR)


def get(name: str) -> Adapter | None:
    return all_adapters().get(name)


def combine(adapter: Adapter | None, upstream_body: str, origin: str) -> str:
    """The text a skill carries: the adapter, then (inline) the upstream guide or (guide) a pointer to it."""
    return rust_core.core().adapter_combine(adapter, upstream_body, origin)


def reload() -> None:
    all_adapters.cache_clear()


__all__ = ["ADAPTERS_DIR", "UPSTREAM_GUIDE", "Adapter", "all_adapters", "combine", "get", "reload"]
