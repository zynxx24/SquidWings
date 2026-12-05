"""Large documents: find and pull out exactly what was asked, anywhere in a file of up to 500 MB.

A model that reads a 70 MB file from the top sees a sliver of it and answers from the wrong part. These
tools hand the whole file to the Rust worker (rust/src/doc.rs), which keeps it in memory and answers each
question in well under two seconds: the outline, a ranked search, lines or a whole section, every email,
phone number, date or amount, and filters, groups and sums over a CSV or an Excel sheet. Every answer cites
line numbers, so the model can quote the file and the person can check it.

A PDF, Word or PowerPoint file is searched through its text: the ``.md`` an upload saved beside it, or a
text made once from it and kept in ``data/doc_text``. A workbook is read as a table directly.
"""

from __future__ import annotations

import asyncio
import hashlib
from pathlib import Path
from typing import Any

from brain.config import paths
from brain.utils import rust_worker
from brain.utils.extract import DOCUMENT_SUFFIXES, extract
from brain.utils.markdown_compact import compact_markdown
from brain.utils.native_worker import WorkerError, WorkerRefusedError
from tools.local_ops.path_guard import resolve_inside

from . import _files
from .catalog import group, param, spec

group("dokumen", "Large documents: search, read, extract, tables",
      "dokumen besar, file besar, file panjang, cari di dokumen, cari di file, cari dalam file, temukan, ambil data, "
      "tarik data, ekstrak, daftar email, nomor telepon, nomor hp, tanggal, nominal, nik, npwp, pasal, bab, bagian, "
      "baris, filter, saring, jumlahkan, total per, rekap, rekapitulasi, per cabang, per bulan, arsip, log, unggahan, "
      "lampiran, csv, excel, laporan, kontrak, notulen, search document, find in file, extract data")

TOOLS = ("doc_outline", "doc_search", "doc_read", "doc_extract", "doc_table")
WORKBOOK_SUFFIXES = frozenset({".xlsx", ".xlsm", ".xls", ".xlsb", ".ods"})
# Formats whose text has to be made first; a plain text file (any other suffix) is read as it is.
CONVERTED_SUFFIXES = frozenset(DOCUMENT_SUFFIXES - {".zip"})
KEEP_CONVERTED = 30


def _source(path: str, workspace_path: str | None) -> Path:
    """An existing file inside the workspace."""
    root = _files.workspace(workspace_path)
    target = resolve_inside(root, path, must_exist=True)
    if not target.is_file():
        raise ValueError(f"{path} bukan file")
    return target


def _converted(original: Path) -> Path:
    """The text of a PDF, Word or PowerPoint file, made once and kept by its path, size and time."""
    stat = original.stat()
    digest = hashlib.sha1(f"{original.resolve()}|{stat.st_size}|{stat.st_mtime_ns}".encode()).hexdigest()[:20]
    folder = paths.data_dir() / "doc_text"
    text = folder / f"{digest}.md"
    if text.exists():
        return text
    folder.mkdir(parents=True, exist_ok=True)
    found = extract(original.read_bytes(), original.name, "", ocr=True)
    fresh = text.with_suffix(".tmp")
    fresh.write_text(compact_markdown(found.markdown), encoding="utf-8")
    fresh.replace(text)
    kept = sorted(folder.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in kept[KEEP_CONVERTED:]:
        old.unlink(missing_ok=True)
    return text


def text_file(target: Path) -> Path:
    """The file whose text the search reads: the file itself, or the text of a document."""
    if target.suffix.lower() not in CONVERTED_SUFFIXES:
        return target
    beside = target.with_suffix(".md")
    if beside.is_file() and beside.stat().st_mtime >= target.stat().st_mtime:
        return beside
    return _converted(target)


def _ask(op: str, target: Path, read: Path, args: dict[str, Any], workspace_path: str | None) -> dict[str, Any]:
    try:
        answer = rust_worker.document(op, {"path": str(read), **args})
    except WorkerRefusedError as exc:
        return {"ok": False, "error": str(exc)}
    except WorkerError as exc:
        return {"ok": False, "error": f"Mesin dokumen (Rust) tidak menjawab: {exc}. Jalankan ./linux.sh agar "
                                      "programnya dibangun, lalu coba lagi."}
    answer["file"] = _files.relative(target, workspace_path)
    if read != target:
        answer["text_of"] = "teks hasil konversi dokumen; nomor baris menunjuk teks ini"
    return answer


async def _run(op: str, path: str, args: dict[str, Any], workspace_path: str | None,
               table: bool = False) -> dict[str, Any]:
    def work() -> dict[str, Any]:
        target = _source(path, workspace_path)
        read = target if table and target.suffix.lower() in WORKBOOK_SUFFIXES else text_file(target)
        return _ask(op, target, read, args, workspace_path)

    return await asyncio.to_thread(work)


def _save(save: str, workspace_path: str | None) -> str:
    if not save.strip():
        return ""
    target = _files.destination(save if save.lower().endswith(".csv") else f"{save}.csv", workspace_path)
    return str(target)


def _saved(answer: dict[str, Any], workspace_path: str | None) -> dict[str, Any]:
    if answer.get("saved"):
        answer["saved"] = _files.relative(Path(answer["saved"]), workspace_path)
        answer["next"] = "share_file dengan path ini memberikan file CSV-nya; sheet_create membuatnya jadi Excel"
    return answer


_PATH = param("path", "str", "File in the workspace, e.g. uploads/laporan.txt (the saved= path of an upload)")


@spec("doc_outline", "Map a large document before answering about it: size, line count, its headings (BAB, Pasal, "
      "numbered and Markdown titles) with line numbers, its most frequent words, the first lines, and the columns "
      "when it is a table. Works on text, CSV, Markdown, logs, and PDF/Word/PowerPoint (through their text).",
      "dokumen", [_PATH], keywords="kerangka dokumen, daftar isi, struktur file, outline", workspace=True)
async def doc_outline(path: str, workspace_path: str | None = None) -> dict[str, Any]:
    return await _run("doc_outline", path, {}, workspace_path)


@spec("doc_search", "Find what the person asked for anywhere in a large document (up to 500 MB) instead of reading "
      "it from the top. mode=smart (default) ranks passages by the question's words, also found inside longer words "
      "(bayar finds pembayaran); exact lists every line holding a phrase with how many times; regex lists every line "
      "matching a pattern. Each hit carries its line numbers: read more around it with doc_read. Use offset to page.",
      "dokumen", [
          _PATH,
          param("query", "str", "The question, words or phrase, or a regex when mode=regex"),
          param("mode", "str", "smart, exact, or regex", required=False, default="smart",
                enum=["smart", "exact", "regex"]),
          param("limit", "int", "Hits to show (smart up to 30, others up to 200)", required=False, default=8),
          param("offset", "int", "Skip this many hits, for the next page", required=False, default=0),
          param("case_sensitive", "bool", "Match letter case (exact and regex)", required=False, default=False),
          param("context", "int", "Lines shown before and after each exact or regex hit (0 to 5)", required=False,
                default=0),
      ], keywords="cari kata, cari kalimat, temukan di file, search, grep", workspace=True)
async def doc_search(path: str, query: str, mode: str = "smart", limit: int = 8, offset: int = 0,
                     case_sensitive: bool = False, context: int = 0,
                     workspace_path: str | None = None) -> dict[str, Any]:
    args = {"query": query, "mode": mode, "limit": int(limit), "offset": max(0, int(offset)),
            "case_sensitive": bool(case_sensitive), "context": max(0, int(context))}
    return await _run("doc_search", path, args, workspace_path)


@spec("doc_read", "Read part of a large document exactly: lines start_line to end_line (numbered; 200 lines when "
      "end_line is 0), or a whole section by its heading (section='Pasal 9', 'BAB III', '3.2 Anggaran') up to the "
      "next heading of the same level. Answers up to 60,000 characters and says where to continue.",
      "dokumen", [
          _PATH,
          param("start_line", "int", "First line, counted from 1", required=False, default=1),
          param("end_line", "int", "Last line; 0 means 200 lines from start_line", required=False, default=0),
          param("section", "str", "Words of a heading; reads that section instead of a line range",
                required=False, default=""),
      ], keywords="baca baris, baca bagian, baca pasal, baca bab, isi bagian", workspace=True)
async def doc_read(path: str, start_line: int = 1, end_line: int = 0, section: str = "",
                   workspace_path: str | None = None) -> dict[str, Any]:
    args = {"start_line": max(1, int(start_line)), "end_line": max(0, int(end_line)), "section": section}
    return await _run("doc_read", path, args, workspace_path)


@spec("doc_extract", "Pull every value of a kind out of a whole document, each once with how often and on which lines: "
      "email, url, phone (Indonesian mobile), date, money (Rp, IDR, USD), nik, npwp, percent, ip; or a custom regex "
      "in pattern. save writes all of them to a CSV in the workspace (jenis, nilai, jumlah, baris).",
      "dokumen", [
          _PATH,
          param("kinds", "list", "Any of: email, url, phone, date, money, nik, npwp, percent, ip", required=False,
                default=[]),
          param("pattern", "str", "A regex of your own (case-insensitive)", required=False, default=""),
          param("limit", "int", "Distinct values shown per kind (the CSV keeps all)", required=False, default=100),
          param("save", "str", "CSV file to write every value to, e.g. hasil/email.csv", required=False, default=""),
      ], keywords="ambil email, ambil nomor, daftar tanggal, daftar nominal, ekstrak kontak", workspace=True)
async def doc_extract(path: str, kinds: list[str] | None = None, pattern: str = "", limit: int = 100, save: str = "",
                      workspace_path: str | None = None) -> dict[str, Any]:
    args = {"kinds": list(kinds or []), "pattern": pattern, "limit": int(limit), "save": _save(save, workspace_path)}
    return _saved(await _run("doc_extract", path, args, workspace_path), workspace_path)


@spec("doc_table", "Query a table of any size: a table file (CSV, TSV, ; or | separated text), an Excel/ODS sheet, "
      "or a table inside a PDF, Word, PowerPoint or Markdown document (a table split over pages is read as one; "
      "table=2 picks the document's second table, doc_outline lists them). "
      "filters [{column, op, value}] with op = != > >= < <= contains not_contains starts_with ends_with in empty "
      "not_empty (numbers like 'Rp 1.250.000' and dates like 14/03/2026 compare as values); select columns; "
      "group_by columns with aggregate [{column, op}] where op is count, count_distinct, sum, avg, min or max; "
      "order_by a column (or an aggregate column such as 'sum(Total)') with desc; save writes every result row "
      "to a CSV; fill_down fills the empty cells of merged cells (a PDF or a sheet keeps their value in the first "
      "row only). Rows show the line they came from in the column 'baris'.",
      "dokumen", [
          _PATH,
          param("filters", "list", "Conditions, all must hold: [{\"column\": \"Cabang\", \"op\": \"=\", "
                "\"value\": \"Denpasar\"}]", required=False, default=[], items="obj"),
          param("select", "list", "Columns to show (all when empty)", required=False, default=[]),
          param("group_by", "list", "Columns to group by", required=False, default=[]),
          param("aggregate", "list", "Per group: [{\"column\": \"Total\", \"op\": \"sum\"}]", required=False,
                default=[], items="obj"),
          param("order_by", "str", "Column to sort by", required=False, default=""),
          param("desc", "bool", "Largest first", required=False, default=False),
          param("limit", "int", "Rows to show (up to 1000; save keeps all)", required=False, default=50),
          param("sheet", "str", "Sheet name of a workbook (the first when empty)", required=False, default=""),
          param("save", "str", "CSV file for every result row, e.g. hasil/denpasar.csv", required=False, default=""),
          param("table", "int", "Which table of a document, from 1", required=False, default=1),
          param("fill_down", "list", "Columns whose empty cells take the value above them (merged cells)",
                required=False, default=[]),
      ], keywords="filter tabel, saring data, total per, jumlah per, rekap, group by, pivot, rata-rata, terbesar, "
      "tabel di pdf, tabel pdf, tabel dokumen, sel gabungan",
      workspace=True)
async def doc_table(path: str, filters: list[dict[str, Any]] | None = None, select: list[str] | None = None,
                    group_by: list[str] | None = None, aggregate: list[dict[str, Any]] | None = None,
                    order_by: str = "", desc: bool = False, limit: int = 50, sheet: str = "", save: str = "",
                    table: int = 1, fill_down: list[str] | None = None,
                    workspace_path: str | None = None) -> dict[str, Any]:
    args = {"filters": list(filters or []), "select": list(select or []), "group_by": list(group_by or []),
            "aggregate": list(aggregate or []), "order_by": order_by, "desc": bool(desc), "limit": int(limit),
            "sheet": sheet, "save": _save(save, workspace_path), "table": max(1, int(table)),
            "fill_down": list(fill_down or [])}
    return _saved(await _run("doc_table", path, args, workspace_path, table=True), workspace_path)


def _count(number: Any) -> str:
    return f"{number:,}".replace(",", ".") if isinstance(number, int) else "?"


def outline_note(path: Path, relative: str) -> str:
    """For an upload too long to send whole: what it holds and how to get the part that was asked for."""
    try:
        found = rust_worker.document("doc_outline", {"path": str(path)})
    except WorkerError:
        found = {}
    lines = [
        f"[Dokumen panjang. Isi lengkapnya ada di {relative} ({_count(found.get('lines'))} baris). Yang tampil di sini "
        "hanya kerangka dan awalnya, jadi jangan menjawab dari potongan ini saja. Ambil bagian yang diminta dengan "
        "doc_search (cari), doc_read (baca baris atau bagian), doc_extract (email, telepon, tanggal, nominal, NIK), "
        "dan doc_table (saring, jumlahkan, rekap tabel). Sebut nomor barisnya saat menjawab.]",
    ]
    table = found.get("table")
    if table:
        lines.append(f"Tabel: {_count(table.get('rows'))} baris, kolom: {', '.join(table.get('columns', []))}.")
    for each in found.get("tables") or []:
        title = f" {each['title']}," if each.get("title") else ""
        lines.append(f"Tabel {each.get('table')} (doc_table table={each.get('table')}):{title} "
                     f"{_count(each.get('rows'))} baris, kolom: {', '.join(each.get('columns', []))}.")
    headings = found.get("headings") or []
    if headings:
        lines.append("Kerangka (baris: judul):")
        lines.extend(f"{'  ' * (min(h['level'], 4) - 1)}- {h['line']}: {h['title']}" for h in headings[:60])
        if found.get("heading_count", 0) > 60:
            lines.append(f"  ... {found['heading_count'] - 60} judul lagi (doc_outline)")
    return "\n".join(lines)


__all__ = ["TOOLS", "doc_extract", "doc_outline", "doc_read", "doc_search", "doc_table", "outline_note", "text_file"]
