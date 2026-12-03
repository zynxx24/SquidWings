"""The Rust core (rust/core, loaded in-process) answers exactly as the Python code it replaced.

The Python file of a ported module is deleted, so its answers were recorded before that
(tests/eval_data/<module>_golden.json) and are compared here with ==, floats included.
The library is built once if it is missing or stale.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from brain.utils import rust_core

GOLDEN = Path(__file__).parent / "eval_data"


@pytest.fixture(scope="module")
def core() -> Any:
    module = rust_core.core()
    assert module.PROTOCOL == rust_core.PROTOCOL
    return module


def _pairs(rows: list[list[Any]]) -> list[tuple[Any, ...]]:
    return [tuple(row) for row in rows]


def test_relevance_index_matches_python(core: Any) -> None:
    golden = json.loads((GOLDEN / "relevance_golden.json").read_text(encoding="utf-8"))
    for case in golden["index"]:
        index = core.Index({doc_id: [tuple(f) for f in fields] for doc_id, fields in case["docs"].items()})
        assert len(index) == case["len"]
        for term, idf in case["idf"].items():
            assert index.idf(term) == idf
        for q in case["queries"]:
            query = q["query"]
            assert index.rank(query, 10, 0.0) == _pairs(q["top"]), query
            assert index.rank(query, -1, 0.0) == _pairs(q["neg"])
            assert index.rank(query, 3, 0.5) == _pairs(q["min"])
            only, expected = q["only"]
            assert index.rank(query, 50, -1.0, only=only) == _pairs(expected)
            for doc_id, score in q["scores"].items():
                assert index.score(doc_id, core.words(query)) == score


def test_relevance_triggers_match_python(core: Any) -> None:
    golden = json.loads((GOLDEN / "relevance_golden.json").read_text(encoding="utf-8"))
    for case in golden["triggers"]:
        weights = core.TriggerWeights(case["triggers"])
        for phrase, weight in case["weights"].items():
            assert weights.weight(phrase) == weight
        for row in case["texts"]:
            for doc_id, score in row["score"].items():
                assert weights.score(doc_id, row["text"]) == score, (doc_id, row["text"])
            for doc_id, matched in row["matched"].items():
                assert weights.matched(doc_id, row["text"]) == matched


def test_relevance_edges(core: Any) -> None:
    index = core.Index({"a": [("GSAP animasikan", 2.0), (None, 1.0)], "b": [("desain", 1)]})
    assert [d for d, _ in index.rank("animasi")] == ["a"]           # prefix match, None text is empty
    assert index.rank("gsap \ud800") == index.rank("gsap")             # a lone surrogate is not an error
    assert index.rank("gsap", only=iter(["b"])) == []
    weights = core.TriggerWeights({"web": ["landing page", "page", ""], "kosong": []})
    assert "kosong" in weights and "lain" not in weights
    assert weights.score("web", "Landing Page dan page") == weights.weight("landing page") + weights.weight("page")
    assert core.has_phrase("Landing Page", "a landing page.") and not core.has_phrase("page", "pages")
    assert core.words("Buat GSAP-3 a b9") == ["buat", "gsap", "b9"]
    with pytest.raises(TypeError):
        core.Index({1: [("x", 1.0)]})
