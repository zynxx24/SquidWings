"""Compare the PDF page blocks Rust writes (worker op ``pdf_text``) with the ones Python writes from
pdfminer and pdfplumber, page by page, on every PDF in the folders given.

    .venv/bin/python scripts/pdf_compare.py <folder> [<folder> ...] [--diffs <out folder>]

Prints per file: pages read the same, pages that differ, pages Rust left to Python, and the time each
side took. Exit code 1 when any page differs.
"""

from __future__ import annotations

import argparse
import difflib
import io
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from brain.utils import extract, rust_worker  # noqa: E402


def python_pages(data: bytes) -> list[list[str] | str]:
    import pdfplumber

    out: list[list[str] | str] = []
    with pdfplumber.open(io.BytesIO(data)) as reader:
        for page in reader.pages:
            try:
                extract._steady_sizes(page)
                out.append(extract._page_blocks(page))
            except Exception as exc:  # noqa: BLE001 - a page Python cannot read is reported, not fatal
                out.append(f"python error: {type(exc).__name__}: {exc}")
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("folders", nargs="+", type=Path)
    parser.add_argument("--diffs", type=Path)
    args = parser.parse_args()
    files = sorted(p for folder in args.folders for p in folder.rglob("*") if p.suffix.lower() == ".pdf")
    totals = {"same": 0, "differ": 0, "refused": 0, "python_s": 0.0, "rust_s": 0.0}
    for path in files:
        data = path.read_bytes()
        started = time.perf_counter()
        try:
            expected = python_pages(data)
        except Exception as exc:  # noqa: BLE001
            print(f"{path.name}: python cannot open it ({type(exc).__name__})")
            continue
        python_s = time.perf_counter() - started
        started = time.perf_counter()
        got = rust_worker.pdf_text(data)
        rust_s = time.perf_counter() - started
        totals["python_s"] += python_s
        totals["rust_s"] += rust_s
        if got is None or len(got) != len(expected):
            print(f"{path.name}: rust refused the document ({0 if got is None else len(got)} of {len(expected)} pages)")
            totals["refused"] += len(expected)
            continue
        same = differ = refused = 0
        for number, (want, have) in enumerate(zip(expected, got, strict=True), 1):
            if have is None:
                refused += 1
            elif have == want:
                same += 1
            else:
                differ += 1
                if args.diffs:
                    args.diffs.mkdir(parents=True, exist_ok=True)
                    want_text = want if isinstance(want, str) else "\n\n".join(want)
                    diff = difflib.unified_diff(want_text.splitlines(), "\n\n".join(have).splitlines(), "python", "rust", lineterm="")
                    (args.diffs / f"{path.stem}-p{number}.diff").write_text("\n".join(diff), encoding="utf-8")
        totals["same"] += same
        totals["differ"] += differ
        totals["refused"] += refused
        print(f"{path.name}: {same} same, {differ} differ, {refused} to python; python {python_s:.2f}s, rust {rust_s:.2f}s")
    print(f"TOTAL: {totals['same']} same, {totals['differ']} differ, {totals['refused']} to python; "
          f"python {totals['python_s']:.1f}s, rust {totals['rust_s']:.1f}s")
    return 1 if totals["differ"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
