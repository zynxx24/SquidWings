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


# ── PDF pages read by Rust the way pdfminer and pdfplumber read them (rust/src/pdfread) ──────────
def _pdf_with(contents: list[str], rotate: int = 0, box: str = "0 0 595 842", font: str = "") -> bytes:
    font = font or "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", ""]
    kids = []
    for body in contents:
        page = len(objects) + 1
        kids.append(f"{page} 0 R")
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [{box}] /Rotate {rotate} /Contents {page + 1} 0 R "
                       f"/Resources << /Font << /F1 {font} >> >> >>")
        objects.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out = "%PDF-1.4\n"
    offsets = []
    for number, item in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{item}\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n" + "".join(f"{o:010d} 00000 n \n" for o in offsets)
    return (out + f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF").encode("latin-1")


_LINES = ("BT /F1 11 Tf 50 780 Td 15 TL (Laporan bulanan bengkel) Tj T* (Semua mesin dicek ulang minggu ini.) Tj "
          "T* (Pompa 12 jam, baik; genset 30 jam, servis.) Tj ET 0.8 w 50 700 m 350 700 l S")

# A ruled 3 x 3 table: the lines pdfplumber finds tables with, and a value in each cell.
_TABLE = (" ".join(f"{x} 600 m {x} 690 l S" for x in (50, 200, 350, 500))
          + " " + " ".join(f"50 {y} m 500 {y} l S" for y in (600, 630, 660, 690))
          + " BT /F1 10 Tf " + " ".join(f"1 0 0 1 {60 + 150 * c} {670 - 30 * r} Tm ({text}) Tj"
                                        for r, row in enumerate([("Nama", "Nilai", "Ket"), ("Andi", "90", "Lulus"),
                                                                 ("Budi", "75", "Remedial")])
                                        for c, text in enumerate(row)) + " ET"
          + " BT /F1 11 Tf 50 780 Td (Rekap nilai kelas XII) Tj ET BT /F1 11 Tf 50 560 Td (Catatan di bawah tabel.) Tj ET")


def _python_blocks(data: bytes) -> list[list[str]]:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as reader:
        out = []
        for page in reader.pages:
            extract._steady_sizes(page)
            out.append(extract._page_blocks(page))
        return out


@pytest.mark.parametrize("contents", [
    [_LINES, "BT /F1 12 Tf 50 780 Td (Halaman dua.) Tj ET"],
    [_TABLE],
    # words set one by one 2 pt apart (one word for pdfplumber), a drop cap, letter-spaced capitals
    ["BT /F1 9 Tf " + " ".join(f"1 0 0 1 {x} 780 Tm ({w}) Tj" for w, x in [("Agen", 50.0), ("AI", 71.0), ("berbahasa", 83.0)])
     + " ET BT /F1 40 Tf 50 700 Td (H) Tj /F1 11 Tf 30 10 Td (ujan turun sore itu) Tj ET"
     + " BT /F1 11 Tf 50 600 Td (P R O L O G) Tj ET"],
])
def test_pdf_pages_from_rust_match_pdfminer_and_pdfplumber(contents: list[str]) -> None:
    data = _pdf_with(contents)
    assert rust_worker.pdf_text(data) == _python_blocks(data)


def test_a_page_box_that_does_not_start_at_zero_reads_the_same() -> None:
    data = _pdf_with([_LINES, _TABLE], box="0 7.83 595.5 850.08")
    assert rust_worker.pdf_text(data) == _python_blocks(data)
    data = _pdf_with([_LINES], box="12.5 7.83 595.5 850.08")
    assert rust_worker.pdf_text(data) == _python_blocks(data)


def test_extract_pdf_reads_through_rust_and_gives_the_same_markdown(monkeypatch: pytest.MonkeyPatch) -> None:
    data = _pdf_with([_LINES, _TABLE])
    via_rust = extract.extract_pdf(data)
    monkeypatch.setenv("PDF_RUST", "off")
    via_pdfminer = extract.extract_pdf(data)
    assert via_rust.markdown == via_pdfminer.markdown
    assert "|Nama|Nilai|Ket|" in via_rust.markdown and "Semua mesin dicek ulang minggu ini." in via_rust.markdown


def test_extract_pdf_does_not_open_pdfplumber_when_rust_reads_every_page(monkeypatch: pytest.MonkeyPatch) -> None:
    import pdfplumber

    def no_pdfminer(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("pdfplumber opened a PDF Rust read in full")

    data = _pdf_with([_LINES])
    monkeypatch.setattr(pdfplumber, "open", no_pdfminer)
    assert "Laporan bulanan bengkel" in extract.extract_pdf(data).markdown


def test_a_turned_page_is_left_to_pdfminer() -> None:
    data = _pdf_with([_LINES, "BT /F1 12 Tf 50 780 Td (Miring.) Tj ET"], rotate=90)
    assert rust_worker.pdf_text(data) == [None, None]
    assert "Miring." in extract.extract_pdf(data).markdown


def test_a_cjk_font_without_its_own_map_is_left_to_pdfminer() -> None:
    font = ("<< /Type /Font /Subtype /Type0 /BaseFont /HeiseiMin-W3 /Encoding /UniJIS-UCS2-H /DescendantFonts "
            "[<< /Type /Font /Subtype /CIDFontType0 /BaseFont /HeiseiMin-W3 /CIDSystemInfo "
            "<< /Registry (Adobe) /Ordering (Japan1) /Supplement 2 >> >>] >>")
    data = _pdf_with(["BT /F1 12 Tf 50 780 Td <65E5672C> Tj ET"], font=font)
    assert rust_worker.pdf_text(data) == [None]
    extract.extract_pdf(data)      # pdfminer reads it, with its own CMap files


def test_a_broken_content_stream_costs_one_page_not_the_document() -> None:
    # An octal escape above 255 is an error in pdfminer's tokenizer, so that page is pdfminer's to judge.
    data = _pdf_with(["BT /F1 12 Tf 50 780 Td (rusak \\777) Tj ET", "BT /F1 12 Tf 50 780 Td (Utuh.) Tj ET"])
    pages = rust_worker.pdf_text(data)
    assert pages is not None and pages[0] is None and pages[1] == ["Utuh."]


def test_hostile_pdfs_cost_a_page_not_the_worker() -> None:
    nested = "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    for _ in range(40):    # a Type0 font whose descendant is a Type0 font, 40 deep
        nested = f"<< /Type /Font /Subtype /Type0 /DescendantFonts [ {nested} ] >>"
    pages = rust_worker.pdf_text(_pdf_with(["BT /F1 12 Tf 50 780 Td (Halo) Tj ET"], font=nested))
    assert pages == [None]
    deep = "[" * 10_000 + "]" * 10_000 + " BT /F1 12 Tf 50 780 Td (x) Tj ET"
    pages = rust_worker.pdf_text(_pdf_with(["BT /F1 12 Tf 50 780 Td (Halo) Tj ET", deep]))
    assert pages == [["Halo"], None]
    assert rust_worker.pdf_text(_pdf_with(["BT /F1 12 Tf 50 780 Td (Masih hidup.) Tj ET"])) == [["Masih hidup."]]


def test_an_encrypted_or_broken_pdf_is_left_to_python() -> None:
    assert rust_worker.pdf_text(b"%PDF-1.4 bukan pdf") is None


def _text_picture(lines: list[str], fmt: str) -> bytes:
    from PIL import Image, ImageDraw, ImageFont

    try:
        font: Any = ImageFont.load_default(size=28)
    except (TypeError, OSError):      # Pillow without FreeType: the small bitmap font
        font = ImageFont.load_default()
    picture = Image.new("RGB", (900, 70 + 48 * len(lines)), (250, 248, 240))
    draw = ImageDraw.Draw(picture)
    for row, line in enumerate(lines):
        draw.text((40, 30 + 48 * row), line, fill=(20, 20, 30), font=font)
    out = io.BytesIO()
    picture.save(out, format=fmt, quality=90)
    return out.getvalue()


def test_ocr_reads_the_same_text_as_python(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.utils import local_ocr

    if rust_worker.onnxruntime_library() is None or rust_worker.ocr_models(local_ocr.tier()) is None:
        pytest.skip("ONNX Runtime or the OCR models are not installed here")
    pictures = [
        _text_picture(["Laporan Penjualan Desember 2026", "Total transaksi: 1.248 pesanan"], "PNG"),
        _text_picture(["Rapat tim dimulai pukul 09.30 WITA", "Ruang Kenari, lantai dua"], "JPEG"),
    ]
    def no_python_engine(level: str) -> Any:
        raise AssertionError("the Python OCR engine read an image the worker should have read")

    monkeypatch.setenv("OCR_RUST", "on")
    with monkeypatch.context() as patch:
        patch.setattr(local_ocr, "_engine", no_python_engine)
        via_rust = [local_ocr.read_image_detail(data) for data in pictures]
    monkeypatch.setenv("OCR_RUST", "off")
    via_python = [local_ocr.read_image_detail(data) for data in pictures]
    for rust, python in zip(via_rust, via_python, strict=True):
        assert rust.text == python.text
        assert abs(rust.confidence - python.confidence) < 0.01
    assert "Penjualan" in via_rust[0].text and "Kenari" in via_rust[1].text


def test_ocr_reads_a_batch_and_marks_a_broken_image(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.utils import local_ocr

    if rust_worker.onnxruntime_library() is None or rust_worker.ocr_models(local_ocr.tier()) is None:
        pytest.skip("ONNX Runtime or the OCR models are not installed here")
    monkeypatch.setenv("OCR_RUST", "on")
    picture = _text_picture(["Logo yang sama di tiap slide"], "PNG")
    found = rust_worker.ocr_read([local_ocr._prepare(picture), b"bukan gambar"], local_ocr.tier(), 30, 60)
    assert found is not None and len(found) == 2
    assert found[0] is not None and "slide" in found[0]["text"]
    assert found[1] is None


def test_ocr_asked_for_cuda_without_a_gpu_build_reads_on_the_cpu() -> None:
    from brain.utils import local_ocr

    library, models = rust_worker.onnxruntime_library(), rust_worker.ocr_models(local_ocr.tier())
    if library is None or models is None:
        pytest.skip("ONNX Runtime or the OCR models are not installed here")
    picture = local_ocr._prepare(_text_picture(["Tanpa GPU tetap terbaca"], "PNG"))
    answer = rust_worker._worker.call("ocr", {
        "library": str(library), "openvino": "", "cuda": True, **models, "image_s": 30, "total_s": 60,
        "images": [rust_worker._ocr_image(picture)]}, timeout=120)
    assert answer["backend"] != "cuda"
    assert "terbaca" in answer["results"][0]["text"]


def test_the_trading_hmm_fits_and_filters_like_python(monkeypatch: pytest.MonkeyPatch) -> None:
    import random

    from addons.trading.quant import hmm

    rng = random.Random(3)
    data = [[rng.gauss((t // 100) % 3, 0.5), rng.gauss(0, 1), rng.gauss(20 + 10 * ((t // 100) % 3), 3)] for t in range(600)]
    python = hmm.GaussianHMM(3)._fit_python(data, 25)
    rust = hmm.GaussianHMM(3).fit(data, 25)
    for ours, theirs in ((rust.mu, python.mu), (rust.var, python.var), (rust.A, python.A), ([rust.pi], [python.pi])):
        for row_a, row_b in zip(ours, theirs, strict=True):
            assert row_a == pytest.approx(row_b, rel=1e-9, abs=1e-12)
    via_rust = python.filter(data)
    monkeypatch.setenv("SQUIDWINGS_RUST_WORKER", "off")
    for row_a, row_b in zip(via_rust, python.filter(data), strict=True):
        assert row_a == pytest.approx(row_b, rel=1e-9, abs=1e-12)
