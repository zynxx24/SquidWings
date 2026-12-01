"""The heavy work in Rust: one worker process started by Python itself (docs/RUST_MIGRATION.md).

``rust/bin/squidwings worker`` reads one JSON request per line (brain/utils/native_worker.py). It is
built with ``cargo build --release`` in the background, at low priority on half the cores, when it is
missing or older than ``rust/src``: about 25 s, in a temporary folder that is deleted afterwards, so
only the 5 MB program stays. Until then, and on a machine without Rust, Python answers.
``SQUIDWINGS_RUST_WORKER=off`` keeps it off.

What it does today, measured against the code it replaces (docs/RUST_MIGRATION.md):

* ``office``  .xlsx/.xlsm/.xls/.ods/.docx/.pptx to Markdown (MarkItDown: 35 s for 60,000 rows,
  Rust: 0.5 s);
* ``search``  file_search over a workspace, files read in parallel (the Go worker it replaced:
  1.3 s, Rust 0.7 s on 56,000 files);
* ``extract`` an HTML page to readable Markdown (web_reader.extract_page; Python 1.7 s for 600 KB);
* ``pdf``     the characters, rectangles and lines of every PDF page, read by pdfium (the library
  pypdfium2 ships) for pdfplumber in place of pdfminer (brain/utils/pdf_native.py).
"""

from __future__ import annotations

import atexit
import base64
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from brain.utils.logger import get_logger
from brain.utils.native_worker import ROOT, NativeWorker, Spec, WorkerError, executable

logger = get_logger(__name__)

RUST_DIR = ROOT / "rust"
PROTOCOL = 1
OFFICE_SUFFIXES = frozenset({".xlsx", ".xlsm", ".xls", ".ods", ".docx", ".pptx"})
OFFICE_TIMEOUT_S = 120.0


def _sources() -> Iterator[Path]:
    yield RUST_DIR / "Cargo.toml"
    yield RUST_DIR / "Cargo.lock"
    yield from (RUST_DIR / "src").rglob("*.rs")


def binary_path() -> Path:
    return executable(RUST_DIR / "bin" / "squidwings")


_worker = NativeWorker(Spec(
    label="Rust", env="SQUIDWINGS_RUST_WORKER", protocol=PROTOCOL, folder=RUST_DIR, binary=binary_path(),
    toolchain="cargo", build_args=("build", "--release", "--locked", "--quiet"),
    sources=_sources, install_hint="https://rustup.rs",
    scratch_env="CARGO_TARGET_DIR", built=executable(Path("release") / "squidwings").as_posix(),
))
atexit.register(_worker.stop)


def enabled() -> bool:
    return _worker.enabled()


def warm() -> None:
    """Build the binary in the background if it is missing or stale (called at start)."""
    if enabled():
        _worker.build()


def build(wait: bool = True) -> bool:
    return _worker.build(wait=wait)


def office_markdown(data: bytes, suffix: str) -> str | None:
    """An Office document as Markdown. None: the Python reader (MarkItDown) should answer."""
    if suffix not in OFFICE_SUFFIXES:
        return None
    try:
        result = _worker.call("office", {"data": base64.b64encode(data).decode("ascii"), "suffix": suffix},
                              timeout=OFFICE_TIMEOUT_S)
    except WorkerError as exc:
        logger.debug(f"[rust] office lewat Python: {exc}")
        return None
    markdown = result.get("markdown")
    return markdown if isinstance(markdown, str) else None


def search(args: dict[str, Any]) -> dict[str, Any] | None:
    """file_search in Rust. None: the Python search should answer (not available, or a regex only
    Python's engine reads the same way)."""
    try:
        return _worker.call("search", args)
    except WorkerError as exc:
        logger.debug(f"[rust] search lewat Python: {exc}")
        return None


def extract(html: str) -> dict[str, Any] | None:
    """An HTML page as readable Markdown. None: the Python extractor should answer."""
    try:
        return _worker.call("extract", {"html": html})
    except WorkerError as exc:
        logger.debug(f"[rust] extract lewat Python: {exc}")
        return None


PDF_TIMEOUT_S = 120.0


def pdfium_library() -> Path | None:
    """The pdfium library pypdfium2 installed, which the worker loads to read PDFs."""
    try:
        import pypdfium2_raw
    except ImportError:
        return None
    folder = Path(pypdfium2_raw.__file__).parent
    return next((path for path in sorted(folder.iterdir()) if path.stem.lstrip("lib").startswith("pdfium")
                 and path.suffix in {".so", ".dll", ".dylib"}), None)


def pdf_pages(data: bytes) -> list[dict[str, Any]] | None:
    """Every page's characters and shapes, or None: pdfminer should read the PDF."""
    library = pdfium_library()
    if library is None:
        return None
    try:
        result = _worker.call("pdf", {"data": base64.b64encode(data).decode("ascii"), "library": str(library)},
                              timeout=PDF_TIMEOUT_S)
    except WorkerError as exc:
        logger.debug(f"[rust] pdf lewat pdfminer: {exc}")
        return None
    pages = result.get("pages")
    return pages if isinstance(pages, list) else None


def stop() -> None:
    _worker.stop()
