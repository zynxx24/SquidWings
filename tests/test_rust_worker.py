"""The Rust worker (brain/utils/rust_worker.py): Office documents, file search and web pages give the
same answers as the Python code they stand in for, Python answers when Rust cannot, a restart after a
crash, and no process left behind. Skipped where Rust
is not installed and the binary was never built."""

from __future__ import annotations

import datetime as dt
import io
import shutil
from pathlib import Path
from typing import Any

import pytest

from brain.utils import extract, rust_worker
from tools.local_ops import local_ops_tool
from tools.web_search import web_reader

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not rust_worker.binary_path().exists(), reason="Rust is not installed here"
)


@pytest.fixture(scope="module", autouse=True)
def built() -> Any:
    assert rust_worker.build(wait=True), "cargo build failed (see the log)"
    yield
    rust_worker.stop()


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _workbook() -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    sheet = book.active
    assert sheet is not None
    sheet.title = "Penjualan"
    sheet.append(["Nama", "Jumlah", "Harga", "Tanggal", "Lunas", "Catatan"])
    sheet.append(["Kopi", 12, 0.1 + 0.2, dt.datetime(2026, 12, 1), True, "a|b"])
    sheet.append(["Teh", 3, 134.364244112401, dt.datetime(2026, 12, 1, 8, 30), False, None])
    book.create_sheet("Kosong")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def test_workbook_keeps_every_cell_as_excel_shows_it() -> None:
    markdown = rust_worker.office_markdown(_workbook(), ".xlsx")
    assert markdown == (
        "## Penjualan\n"
        "| Nama | Jumlah | Harga | Tanggal | Lunas | Catatan |\n"
        "| --- | --- | --- | --- | --- | --- |\n"
        "| Kopi | 12 | 0.3 | 2026-12-01 | True | a\\|b |\n"
        "| Teh | 3 | 134.364244112401 | 2026-12-01 08:30:00 | False |  |\n\n"
        "## Kosong"
    )


def _deck() -> bytes:
    from pptx import Presentation
    from pptx.util import Inches

    deck = Presentation()
    first = deck.slides.add_slide(deck.slide_layouts[1])
    assert first.shapes.title is not None
    first.shapes.title.text = "Rencana kerja"
    first.placeholders[1].text = "Poin satu\nPoin dua"
    table = first.shapes.add_table(2, 2, Inches(1), Inches(5), Inches(4), Inches(1)).table
    for r in range(2):
        for c in range(2):
            table.cell(r, c).text = f"r{r}c{c}"
    first.notes_slide.notes_text_frame.text = "Catatan pembicara"
    second = deck.slides.add_slide(deck.slide_layouts[5])
    assert second.shapes.title is not None
    second.shapes.title.text = "Penutup"
    box = second.shapes.add_textbox(Inches(1), Inches(3), Inches(4), Inches(1))
    box.text_frame.text = "Terima kasih"
    out = io.BytesIO()
    deck.save(out)
    return out.getvalue()


def test_deck_reads_the_same_as_markitdown() -> None:
    data = _deck()
    via_rust = rust_worker.office_markdown(data, ".pptx")
    assert via_rust is not None
    via_python = extract._LOCAL_IMAGE_LINK.sub("", extract._markitdown_text(data, ".pptx"))
    assert _lines(via_rust) == _lines(via_python)
    assert "# Rencana kerja" in via_rust and "### Notes:\nCatatan pembicara" in via_rust


def _document() -> bytes:
    from docx import Document

    doc = Document()
    doc.add_heading("Laporan", 1)
    paragraph = doc.add_paragraph("Isi ")
    paragraph.add_run("tebal").bold = True
    paragraph.add_run(" dan ")
    paragraph.add_run("miring").italic = True
    doc.add_paragraph("satu", style="List Bullet")
    doc.add_paragraph("dua", style="List Bullet")
    doc.add_paragraph("pertama", style="List Number")
    table = doc.add_table(rows=2, cols=2)
    for r in range(2):
        for c in range(2):
            table.cell(r, c).text = f"{r}-{c}"
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def test_document_keeps_headings_lists_tables_and_emphasis() -> None:
    markdown = rust_worker.office_markdown(_document(), ".docx")
    assert markdown == (
        "# Laporan\n\n"
        "Isi **tebal** dan *miring*\n\n"
        "- satu\n- dua\n1. pertama\n\n"
        "| 0-0 | 0-1 |\n| --- | --- |\n| 1-0 | 1-1 |"
    )


def test_extract_uses_rust_and_falls_back_to_markitdown(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _workbook()
    assert "134.364244112401" in extract.extract(data, "jual.xlsx").markdown
    monkeypatch.setenv("SQUIDWINGS_RUST_WORKER", "off")
    assert rust_worker.office_markdown(data, ".xlsx") is None
    via_python = extract.extract(data, "jual.xlsx").markdown
    assert "## Penjualan" in via_python and "Kopi" in via_python


def test_a_broken_file_is_left_to_python() -> None:
    assert rust_worker.office_markdown(b"bukan zip", ".docx") is None
    assert rust_worker.office_markdown(b"PK\x03\x04 rusak", ".pptx") is None
    assert rust_worker.office_markdown(b"x", ".epub") is None, "a type Rust does not read is not sent"


def test_stop_leaves_no_process() -> None:
    assert rust_worker.office_markdown(_document(), ".docx") is not None
    proc = rust_worker._worker._proc
    rust_worker.stop()
    assert proc is not None and proc.poll() is not None


# ── file search and web pages (moved from the Go worker, 2026-12-01) ──────────
PAGE = """<html><head><title> Judul </title><meta name="date" content="2026-11-29"></head><body>
<nav>menu</nav><article><h2>Kepala</h2><p>Isi <b>tebal</b> dan <a href="/x">tautan</a>.</p>
<ul><li>satu</li><li>dua</li></ul><table><tr><th>A</th></tr><tr><td>1</td></tr></table></article></body></html>"""


def _python_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rust_worker, "search", lambda args: None)
    monkeypatch.setattr(rust_worker, "extract", lambda html: None)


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
    via_rust = local_ops_tool._file_search_sync(*args)
    _python_only(monkeypatch)
    via_python = local_ops_tool._file_search_sync(*args)
    assert {k: v for k, v in via_rust.items() if k != "hits"} == {k: v for k, v in via_python.items() if k != "hits"}
    assert sorted(map(str, via_rust["hits"])) == sorted(map(str, via_python["hits"]))


def test_extract_gives_the_same_page_as_python(monkeypatch: pytest.MonkeyPatch) -> None:
    via_rust = web_reader.extract_page(PAGE, "https://x.test")
    _python_only(monkeypatch)
    via_python = web_reader.extract_page(PAGE, "https://x.test")
    assert (via_rust.title, via_rust.text, via_rust.published) == (via_python.title, via_python.text, via_python.published)
    assert via_rust.text.startswith("## Kepala\nIsi **tebal** dan tautan.")


def test_it_restarts_after_a_crash_and_can_be_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = _tree(tmp_path)
    args = {"workspace": str(root), "pattern": "todo", "glob": "", "regex": False, "case_sensitive": False,
            "max_hits": 10, "max_files": 10}
    assert rust_worker.search(args) is not None
    proc = rust_worker._worker._proc
    assert proc is not None
    proc.kill()
    proc.wait(timeout=5)
    assert rust_worker.search(args) is not None, "the next call starts a new worker"
    monkeypatch.setenv("SQUIDWINGS_RUST_WORKER", "off")
    assert rust_worker.search(args) is None


def test_stop_after_a_search_leaves_no_process() -> None:
    assert rust_worker.extract("<p>x</p>") is not None
    proc = rust_worker._worker._proc
    rust_worker.stop()
    assert proc is not None and proc.poll() is not None
