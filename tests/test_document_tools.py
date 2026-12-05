"""Large documents: what was asked is found anywhere in the file, within the two-second rule.

The bug these guard against: a 70 MB upload was cut to its first 120,000 characters, so a question about
anything after that was answered from the wrong part. The Rust worker (rust/src/doc.rs) now holds the
whole file; tools/toolbox/document_tools.py hands it questions.
"""

from __future__ import annotations

import asyncio
import io
import shutil
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from brain.utils import intake, rust_worker, session_settings
from tools.toolbox import data_tools, document_tools
from tools.toolbox.catalog import CATALOG
from tools.upload_file.read_file_tool import read_file
from web import pending_uploads, server

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not rust_worker.binary_path().exists(), reason="Rust is not installed here"
)

NEEDLE = "Pembayaran termin kedua kepada PT Sinar Dewata sebesar Rp 2.750.000.000 dibayar paling lambat 14 Maret 2027."
BRANCHES = ("Denpasar", "Badung", "Gianyar", "Tabanan")


@pytest.fixture(scope="module", autouse=True)
def built() -> Any:
    assert rust_worker.build(wait=True), "cargo build failed (see the log)"
    yield
    rust_worker.stop()


def _archive(megabytes: int) -> str:
    """A company archive of about this size with one answer in the middle and a few contacts around."""
    note = ("Catatan {i}: laporan kegiatan operasional harian kantor cabang meliputi penerimaan barang, pengiriman "
            "pesanan, pemeriksaan stok gudang dan koordinasi tim penjualan. Penanggung jawab staf{j}@kantor.co.id.\n\n")
    count = megabytes * 1_000_000 // len(note)
    parts = []
    for i in range(count):
        if i % 2000 == 0:
            parts.append(f"BAB {i // 2000 + 1} LAPORAN BULAN KE-{i // 2000 + 1}\n\n")
        if i == count // 2:
            parts.append(f"Pasal 9 Pembayaran Termin Kedua\n{NEEDLE}\nHubungi 0812-3456-7890.\n\n")
        parts.append(note.format(i=i, j=i % 7))
    return "".join(parts)


def _call(name: str, workspace: Path, **arguments: Any) -> dict[str, Any]:
    return asyncio.run(CATALOG[name].func(workspace_path=str(workspace), **arguments))


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(server, "session_workspace", lambda sid, create=True: tmp_path)
    return TestClient(server.app)


def _upload(client: TestClient, name: str, content: bytes) -> dict[str, Any]:
    kept = client.post("/api/upload", params={"name": name, "session": "s1"}, content=content).json()
    taken = pending_uploads.take(kept["pending"])
    assert taken is not None
    return server._upload_payload(taken[0], Path(taken[0]).suffix.lower(), taken[1], "s1")


def test_a_big_upload_keeps_every_line_and_the_answer_in_its_middle_is_found_fast(client, tmp_path):
    text = _archive(12)
    out = _upload(client, "arsip.txt", text.encode())
    # The whole file stays, exactly as it came; the message carries the outline and how to search it.
    assert out["saved"] == "uploads/arsip.txt" and out["total_chars"] > 11_000_000
    assert (tmp_path / "uploads" / "arsip.txt").read_text(encoding="utf-8") == text
    assert out["truncated"] and len(out["markdown"]) <= server.UPLOAD_INLINE_CHARS + len(out["intake"]) + 100
    assert "Dokumen panjang" in out["markdown"] and "doc_search" in out["markdown"]
    assert "BAB 1 LAPORAN" in out["markdown"] and NEEDLE not in out["markdown"]
    assert set(document_tools.TOOLS) <= set(session_settings.load(tmp_path).tools)

    started = time.perf_counter()
    found = _call("doc_search", tmp_path, path=out["saved"], query="kapan termin kedua PT Sinar Dewata dibayar?")
    assert time.perf_counter() - started < 2.0
    assert found["ok"] and NEEDLE in found["hits"][0]["text"], found
    line = found["hits"][0]["lines"][0]

    section = _call("doc_read", tmp_path, path=out["saved"], section="pasal 9")
    assert section["first_line"] == line and NEEDLE in section["text"]
    exact = _call("doc_search", tmp_path, path=out["saved"], query="sinar dewata", mode="exact")
    assert exact["matches"] == 1 and exact["hits"][0]["line"] == line + 1
    contacts = _call("doc_extract", tmp_path, path=out["saved"], kinds=["email", "phone", "money"],
                     save="hasil/kontak.csv")
    assert contacts["kinds"]["email"]["unique"] == 7
    assert contacts["kinds"]["phone"]["values"][0] == {"value": "0812-3456-7890", "count": 1, "lines": [line + 2]}
    assert contacts["saved"] == "hasil/kontak.csv"
    assert "staf3@kantor.co.id" in (tmp_path / "hasil" / "kontak.csv").read_text(encoding="utf-8")


def test_read_file_reads_any_range_of_a_large_file(tmp_path):
    big = tmp_path / "log.txt"
    big.write_text("".join(f"baris ke-{i}\n" for i in range(1, 200_001)), encoding="utf-8")
    part = read_file(str(big), start_line=150_000, end_line=150_002)
    assert part["content"] == "baris ke-150000\nbaris ke-150001\nbaris ke-150002"
    assert part["total_lines"] == 200_000 and part["shown_start"] == 150_000
    start = read_file(str(big))
    assert start["content"].startswith("baris ke-1\n") and start["shown_end"] == 200 and "doc_search" in start["note"]


def test_a_table_is_filtered_and_summed_without_reading_it(tmp_path):
    rows = ["Tanggal;Cabang;Produk;Total"]
    for i in range(40_000):
        rows.append(f"2026-{i % 12 + 1:02d}-{i % 28 + 1:02d};{BRANCHES[i % 4]};Kopi;Rp {(i % 50 + 1) * 1000:,}"
                    .replace(",", "."))
    (tmp_path / "jual.csv").write_text("\n".join(rows) + "\n", encoding="utf-8")
    totals = _call("doc_table", tmp_path, path="jual.csv", group_by=["Cabang"],
                   aggregate=[{"column": "Total", "op": "sum"}], order_by="sum(Total)", desc=True)
    expected = {b: sum((i % 50 + 1) * 1000 for i in range(40_000) if BRANCHES[i % 4] == b) for b in BRANCHES}
    assert {row[0]: row[2] for row in totals["rows"]} == expected
    assert totals["rows"][0][2] == max(expected.values())
    june = _call("doc_table", tmp_path, path="jual.csv", save="juni",
                 filters=[{"column": "Tanggal", "op": ">=", "value": "01/06/2026"},
                          {"column": "Tanggal", "op": "<", "value": "2026-07-01"},
                          {"column": "Cabang", "op": "in", "value": ["denpasar", "Badung"]}])
    assert june["rows_matched"] == sum(1 for i in range(40_000) if i % 12 == 5 and i % 4 in (0, 1))
    assert june["saved"] == "juni.csv" and june["rows"][0][0] >= 2, "rows cite the line they came from"
    wrong = _call("doc_table", tmp_path, path="jual.csv", filters=[{"column": "Harga", "op": "=", "value": 1}])
    assert not wrong["ok"] and "Cabang" in wrong["error"]


def test_a_workbook_sheet_is_queried_directly(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Gaji"
    sheet.append(["Nama", "Divisi", "Gaji"])
    for name, division, pay in [("Made", "IT", 9_500_000), ("Wayan", "HR", 7_000_000), ("Ketut", "IT", 11_000_000)]:
        sheet.append([name, division, pay])
    buffer = io.BytesIO()
    book.save(buffer)
    (tmp_path / "gaji.xlsx").write_bytes(buffer.getvalue())
    answer = _call("doc_table", tmp_path, path="gaji.xlsx", sheet="gaji", group_by=["Divisi"],
                   aggregate=[{"column": "Gaji", "op": "avg"}], order_by="Divisi")
    assert answer["rows"] == [["HR", 1, 7_000_000], ["IT", 2, 10_250_000]]
    missing = _call("doc_table", tmp_path, path="gaji.xlsx", sheet="Bonus")
    assert not missing["ok"] and "Gaji" in missing["error"]


def test_a_document_is_searched_through_its_text(tmp_path):
    docx = pytest.importorskip("docx")
    document = docx.Document()
    document.add_heading("Kontrak Kerja Sama", 1)
    document.add_paragraph("Pasal 4: denda keterlambatan sebesar 2% per hari.")
    document.save(str(tmp_path / "kontrak.docx"))
    found = _call("doc_search", tmp_path, path="kontrak.docx", query="denda keterlambatan")
    assert found["ok"] and "2% per hari" in found["hits"][0]["text"] and found["file"] == "kontrak.docx"
    assert "text_of" in found


# A PDF's tables as an upload's text holds them: a title row over the header, one block a page under the
# page's heading, a merged column filled in its first row only, a signature row, and a second, narrower table.
PDF_TEXT = """## Halaman 1
|DAFTAR PESERTA MAGANG 2026||||
|-|-|-|-|
|No|Nama|Tempat|Pembimbing|
|1|Ayu|Hotel Kenanga|Bu Sari, S.Pd|
|2|Budi|Hotel Kenanga||
|3|Citra|Kafe Melati||

![halaman 1](gambar/p1-1.jpg)
Kop surat sekolah

## Halaman 2
|4|Dewa|Kafe Melati|Pak Oka, S.T|
|-|-|-|-|
|5|Eka|Toko Cempaka||
|6|Fajar|Toko Cempaka||
|Badung, 1 Desember 2026 Kepala Sekolah||||

## Halaman 3
|1|Bu Sari, S.Pd|2|Hotel Kenanga|Kafe Melati|
|-|-|-|-|-|
|2|Pak Oka, S.T|1|Toko Cempaka||
"""


def test_the_tables_inside_a_pdf_are_read_across_its_pages(tmp_path):
    """The bug: a PDF upload's table was "not a table" to doc_table, and the error told the model to rebuild
    the program; table_inspect then split the Markdown into broken CSV rows."""
    (tmp_path / "peserta.pdf").write_bytes(b"%PDF-1.4 placeholder")
    (tmp_path / "peserta.md").write_text(PDF_TEXT, encoding="utf-8")
    people = _call("doc_table", tmp_path, path="peserta.pdf")
    assert people["title"] == "DAFTAR PESERTA MAGANG 2026" and people["rows_total"] == 6
    assert people["columns_in_file"] == ["No", "Nama", "Tempat", "Pembimbing"]
    assert [row[2] for row in people["rows"]] == ["Ayu", "Budi", "Citra", "Dewa", "Eka", "Fajar"]
    assert [t["rows"] for t in people["tables_in_file"]] == [6, 2]
    assert "Kepala Sekolah" in people["notes"][0]["text"], "a signature row is not a record"
    assert "fill_down" in people["hint"]
    per_mentor = _call("doc_table", tmp_path, path="peserta.pdf", group_by=["pembimbing"], fill_down=["Pembimbing"])
    assert per_mentor["rows"] == [["Bu Sari, S.Pd", 3], ["Pak Oka, S.T", 3]]
    visits = _call("doc_table", tmp_path, path="peserta.pdf", table=2, filters=[
        {"column": "kolom 3", "op": ">=", "value": 2}])
    assert visits["rows"] == [[20, "1", "Bu Sari, S.Pd", "2", "Hotel Kenanga", "Kafe Melati"]]
    missing = _call("doc_table", tmp_path, path="peserta.pdf", table=3)
    assert not missing["ok"] and "2 tabel" in missing["error"] and "linux.sh" not in missing["error"]
    outline = _call("doc_outline", tmp_path, path="peserta.pdf")
    assert [t["columns"][1] for t in outline["tables"]] == ["Nama", "kolom 2"] and "table" not in outline
    assert "Tabel 2 (doc_table table=2)" in document_tools.outline_note(tmp_path / "peserta.md", "peserta.md")
    (tmp_path / "catatan.txt").write_text("hanya teks\nbiasa\n", encoding="utf-8")
    prose = _call("doc_table", tmp_path, path="catatan.txt")
    assert not prose["ok"] and "tidak berisi tabel" in prose["error"] and "linux.sh" not in prose["error"]
    with pytest.raises(ValueError, match="doc_table"):
        data_tools.table_inspect(path="peserta.md", workspace_path=str(tmp_path))


def test_paths_stay_inside_the_workspace_and_bad_input_is_explained(tmp_path):
    outside = tmp_path.parent / "rahasia.txt"
    outside.write_text("kunci", encoding="utf-8")
    (tmp_path / "a.txt").write_text("isi\n", encoding="utf-8")
    assert not _call("doc_search", tmp_path, path="../rahasia.txt", query="kunci")["ok"]
    assert not _call("doc_extract", tmp_path, path="a.txt", kinds=["email"], save="../x.csv")["ok"]
    assert "regex" in _call("doc_search", tmp_path, path="a.txt", query="(", mode="regex")["error"]
    assert "ktp" in _call("doc_extract", tmp_path, path="a.txt", kinds=["ktp"])["error"]
    (tmp_path / "foto.bin").write_bytes(b"\x89PNG\0\0\0")
    assert "biner" in _call("doc_outline", tmp_path, path="foto.bin")["error"]


def test_intake_points_large_files_to_the_search_tools(tmp_path):
    received = intake.accept(tmp_path, "arsip.txt", b"x" * (intake.LARGE_DOCUMENT_BYTES + 1))
    assert "doc_search" in received.note
    assert "doc_search" not in intake.accept(tmp_path, "kecil.txt", b"isi").note


def test_one_upload_limit_for_the_upload_and_every_reader(tmp_path, monkeypatch):
    from brain.config import constants
    from tools.local_ops import local_ops_tool
    from tools.toolbox import _files

    monkeypatch.delenv("MAX_UPLOAD_MB", raising=False)
    assert constants.upload_limit_mb() == 100 and constants.upload_limit_bytes() == 100 << 20
    monkeypatch.setenv("MAX_UPLOAD_MB", "banyak")
    assert constants.upload_limit_mb() == 100, "a value that is not a number keeps the default"
    monkeypatch.setenv("MAX_UPLOAD_MB", "1")
    (tmp_path / "besar.txt").write_text("kata kunci\n" + "x" * (2 << 20), encoding="utf-8")
    with pytest.raises(ValueError, match="doc_search"):
        _files.source("besar.txt", str(tmp_path))
    found = asyncio.run(local_ops_tool.file_search("kunci", workspace_path=str(tmp_path)))
    assert found["skipped_large"] == 1 and "doc_search" in found["note"]
