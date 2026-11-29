"""The Go worker (brain/utils/go_worker.py): the same answers as the Python code it stands in for,
Python when Go cannot answer, a restart after a crash, and no process left behind. Skipped where
Go is not installed and the binary was never built."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import pytest

from brain.utils import go_worker
from tools.local_ops import local_ops_tool
from tools.web_search import web_reader

pytestmark = pytest.mark.skipif(
    shutil.which("go") is None and not go_worker.binary_path().exists(), reason="Go is not installed here"
)

PAGE = """<html><head><title> Judul </title><meta name="date" content="2026-11-29"></head><body>
<nav>menu</nav><article><h2>Kepala</h2><p>Isi <b>tebal</b> dan <a href="/x">tautan</a>.</p>
<ul><li>satu</li><li>dua</li></ul><table><tr><th>A</th></tr><tr><td>1</td></tr></table></article></body></html>"""


@pytest.fixture(scope="module", autouse=True)
def built() -> Any:
    assert go_worker.build(wait=True), "go build failed (see the log)"
    yield
    go_worker.stop()


def _python_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(go_worker, "search", lambda args: None)
    monkeypatch.setattr(go_worker, "extract", lambda html: None)


def _tree(root: Path) -> Path:
    (root / "src").mkdir()
    (root / "src" / "a.py").write_text("import os\n# TODO satu\nx = 1\n", encoding="utf-8")
    (root / "src" / "b.py").write_text("def todo_list():\n    return []\n", encoding="utf-8")
    (root / "notes.md").write_text("todo: kopi\r\nselesai\n", encoding="utf-8")
    (root / "blob.bin").write_bytes(b"TODO\x00\x01")
    return root


@pytest.mark.parametrize(("pattern", "regex", "case", "glob"), [
    ("todo", False, False, None), ("TODO", False, True, None), (r"def \w+", True, False, "*.py"),
    (r"\s$", True, True, None), (r"\bTODO\b", True, False, None),   # the last one: Python's engine answers
])
def test_search_gives_the_same_answer_as_python(tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                pattern: str, regex: bool, case: bool, glob: str | None) -> None:
    root = _tree(tmp_path)
    args = (root, pattern, glob, regex, case, 100, 100)
    via_go = local_ops_tool._file_search_sync(*args)
    _python_only(monkeypatch)
    via_python = local_ops_tool._file_search_sync(*args)
    assert {k: v for k, v in via_go.items() if k != "hits"} == {k: v for k, v in via_python.items() if k != "hits"}
    assert sorted(map(str, via_go["hits"])) == sorted(map(str, via_python["hits"]))


def test_extract_gives_the_same_page_as_python(monkeypatch: pytest.MonkeyPatch) -> None:
    via_go = web_reader.extract_page(PAGE, "https://x.test")
    _python_only(monkeypatch)
    via_python = web_reader.extract_page(PAGE, "https://x.test")
    assert (via_go.title, via_go.text, via_go.published) == (via_python.title, via_python.text, via_python.published)
    assert via_go.text.startswith("## Kepala\nIsi **tebal** dan tautan.")


def test_it_restarts_after_a_crash_and_can_be_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    args = {"workspace": str(root), "pattern": "todo", "glob": "", "regex": False, "case_sensitive": False,
            "max_hits": 10, "max_files": 10}
    assert go_worker.search(args) is not None
    proc = go_worker._worker._proc
    assert proc is not None
    proc.kill()
    proc.wait(timeout=5)
    assert go_worker.search(args) is not None, "the next call starts a new worker"
    monkeypatch.setenv("SQUIDWINGS_GO_WORKER", "off")
    assert go_worker.search(args) is None


def test_stop_leaves_no_process() -> None:
    assert go_worker.extract("<p>x</p>") is not None
    proc = go_worker._worker._proc
    go_worker.stop()
    assert proc is not None and proc.poll() is not None
