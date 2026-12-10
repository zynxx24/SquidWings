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
* ``pdf_text`` every PDF page as Markdown blocks: pdfminer's reading of the content streams, pdfplumber's
  words, lines and tables, and brain/utils/extract.py's page logic, ported to the character
  (rust/src/pdfread); a page it cannot promise that for is left to pdfminer (683 pages: Python 24.9 s,
  Rust 5.7 s, every page the same);
* ``hmm_fit``/``hmm_filter`` the trading add-on's Gaussian HMM (addons/trading/quant/hmm.py);
* ``candle_predict`` the trading add-on's fast candle model (rust/src/candle, addons/trading/quant/candle_boost.py):
  quantile trees trained by ``squidwings candle fit``, also the GPT candle model's starting guesses;
* ``doc_*``   large documents (rust/src/doc.rs): outline, ranked search, lines or a section, emails, phones,
  dates and amounts, and filters, groups and sums over a CSV or a sheet; a 70 MB file answers in under half a
  second, kept in the worker's memory for the next question (tools/toolbox/document_tools.py);
* ``ocr``     images read into text: brain/utils/local_ocr.py's whole reading (turns, clean-up passes,
  line retries, reading order) on RapidOCR's PP-OCRv6 models, run by OpenVINO or the ONNX Runtime
  library the Python packages installed, or on an NVIDIA GPU through the CUDA build setup installs
  (brain/utils/hardware.py: NVIDIA when there is one, else the CPU). Python decodes each image.
  On 39 real images: 98% of the words the same (16 images identical), 18% faster in all. The lines of a
  full page are recognised two batches at a time on two thirds of the threads (rust/src/ocr/mod.rs ``Many``).
* ``look``    a picture as words and numbers for a model that cannot see it (rust/src/look): palette with
  where each colour sits, the thirds of the frame, where the eye goes, empty space, and every line of text
  with its box, ink and background colour and contrast. The text is the ``ocr`` op's whole reading, and unsure or
  very short lines are read again from an enlarged cut-out of their own; the reading comes back as ``reading``.
"""

from __future__ import annotations

import atexit
import base64
import importlib.util
import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from brain.utils.logger import get_logger
from brain.utils.native_worker import ROOT, NativeWorker, Spec, WorkerError, executable

logger = get_logger(__name__)

RUST_DIR = ROOT / "rust"
PROTOCOL = 2
OFFICE_SUFFIXES = frozenset({".xlsx", ".xlsm", ".xls", ".ods", ".docx", ".pptx"})
OFFICE_TIMEOUT_S = 120.0
# A 500 MB file read cold; a 70 MB one takes a quarter of a second.
DOCUMENT_TIMEOUT_S = 30.0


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
    prebuilt=executable(RUST_DIR / "target" / "release" / "squidwings"),
    run_env=lambda: _hardware().library_env(),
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


def last_error() -> str:
    """Why the last build failed: the end of cargo's message, '' after a good build."""
    return _worker.last_error


def stale() -> bool:
    """True when the binary is missing or older than its sources (the launcher builds it before starting)."""
    return _worker.stale()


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


def document(op: str, args: dict[str, Any]) -> dict[str, Any]:
    """One ``doc_*`` operation on a file. Raises WorkerError when Rust cannot answer (the message says why)."""
    return _worker.call(op, args, timeout=DOCUMENT_TIMEOUT_S)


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


def hmm_fit(data: list[list[float]], states: int, iters: int) -> dict[str, Any] | None:
    """addons/trading/quant/hmm.py's Baum-Welch training in Rust (pi, A, mu, var), or None: Python fits."""
    try:
        return _worker.call("hmm_fit", {"data": data, "states": states, "iters": iters}, timeout=600)
    except WorkerError as exc:
        logger.debug(f"[rust] hmm lewat Python: {exc}")
        return None


def hmm_filter(model: dict[str, Any], data: list[list[float]]) -> list[list[float]] | None:
    """The causal forward filter of the same model in Rust, or None: Python filters."""
    try:
        found = _worker.call("hmm_filter", {"model": model, "data": data}, timeout=600).get("posterior")
    except WorkerError as exc:
        logger.debug(f"[rust] hmm lewat Python: {exc}")
        return None
    return found if isinstance(found, list) else None


def candle_predict(args: dict[str, Any], timeout: float) -> dict[str, Any]:
    """addons/trading/quant/candle_boost.py's forecast (rust/src/candle). Raises WorkerError: there is no Python twin."""
    return _worker.call("candle_predict", args, timeout=timeout)


PDF_TIMEOUT_S = 120.0


def pdf_text(data: bytes) -> list[list[str] | None] | None:
    """Every page's Markdown blocks read by Rust the way pdfminer and pdfplumber read them; None for a
    page (or the whole document) Python should read."""
    try:
        result = _worker.call("pdf_text", {"data": base64.b64encode(data).decode("ascii")}, timeout=PDF_TIMEOUT_S)
    except WorkerError as exc:
        logger.debug(f"[rust] pdf_text lewat pdfminer: {exc}")
        return None
    pages = result.get("pages")
    return pages if isinstance(pages, list) else None


# The model files RapidOCR downloads for each OCR tier (detection, recognition); the direction model
# is the same for all. A tier whose files are not there yet is read by Python, which fetches them.
OCR_MODELS = {"best": ("PP-OCRv6_det_small.onnx", "PP-OCRv6_rec_small.onnx"),
              "max": ("PP-OCRv6_det_medium.onnx", "PP-OCRv6_rec_medium.onnx")}
OCR_CLS_MODEL = "ch_ppocr_mobile_v2.0_cls_mobile.onnx"


def _hardware() -> Any:
    from brain.utils import hardware

    return hardware


def onnxruntime_library() -> Path | None:
    """The ONNX Runtime library the worker loads: the CUDA build setup installed when this machine has
    an NVIDIA GPU (brain/utils/hardware.py), else the one the onnxruntime package installed."""
    hardware = _hardware()
    if hardware.use_cuda():
        gpu = hardware.onnxruntime_gpu_library()
        if gpu is not None:
            return Path(gpu)
    spec = importlib.util.find_spec("onnxruntime")
    if spec is None or spec.origin is None:
        return None
    folder = Path(spec.origin).parent / "capi"
    if not folder.is_dir():
        return None
    return next((path for path in sorted(folder.iterdir()) if path.name.startswith(("libonnxruntime.so", "onnxruntime.dll"))
                 or (path.name.startswith("libonnxruntime") and path.suffix == ".dylib")), None)


def openvino_library() -> Path | None:
    """OpenVINO's C library from the openvino package (Intel and AMD processors), unless OCR_ENGINE
    asks for ONNX Runtime."""
    if os.getenv("OCR_ENGINE", "auto").strip().lower() in {"onnxruntime", "cpu"}:
        return None
    spec = importlib.util.find_spec("openvino")
    if spec is None or spec.origin is None:
        return None
    folder = Path(spec.origin).parent / "libs"
    if not folder.is_dir():
        folder = Path(spec.origin).parent
    return next((path for path in sorted(folder.iterdir()) if path.name.startswith(("libopenvino_c.so", "openvino_c.dll"))
                 or (path.name.startswith("libopenvino_c") and path.suffix == ".dylib")), None)


def ocr_models(tier: str) -> dict[str, str] | None:
    names = OCR_MODELS.get(tier)
    spec = importlib.util.find_spec("rapidocr")
    if names is None or spec is None or spec.origin is None:
        return None
    folder = Path(spec.origin).parent / "models"
    paths = {"det": folder / names[0], "rec": folder / names[1], "cls": folder / OCR_CLS_MODEL}
    return {key: str(path) for key, path in paths.items()} if all(p.is_file() for p in paths.values()) else None


def ocr_read(images: list[Any], tier: str, image_s: float, total_s: float) -> list[dict[str, Any] | None] | None:
    """Each image's text, confidence and passes (None for one not read), or None: Python should read.

    An image is a file's bytes, or pixels already prepared by local_ocr (a BGR uint8 array of shape
    (height, width, 3)), which the worker reads as they are."""
    if os.getenv("OCR_RUST", "on").strip().lower() in {"0", "off", "false", "no"}:
        return None
    engine = ocr_engine(tier)
    if engine is None:
        return None
    args = {**engine, "image_s": image_s, "total_s": total_s, "images": [_ocr_image(image) for image in images]}
    try:
        result = _worker.call("ocr", args, timeout=total_s + 60)
    except WorkerError as exc:
        logger.debug(f"[rust] ocr lewat Python: {exc}")
        return None
    found = result.get("results")
    return found if isinstance(found, list) and len(found) == len(images) else None


def ocr_engine(tier: str) -> dict[str, Any] | None:
    """The OCR engine files the worker loads, or None when this machine has none for the tier."""
    library, models = onnxruntime_library(), ocr_models(tier)
    if library is None or models is None:
        return None
    openvino = openvino_library()
    cuda = _hardware().use_cuda() and _hardware().onnxruntime_gpu_library() == library
    return {"library": str(library), "openvino": str(openvino) if openvino else "", "cuda": cuda, **models}


def look(data: bytes, ocr: dict[str, Any] | None, timeout: float) -> dict[str, Any]:
    """The map of one picture (rust/src/look). Raises WorkerError when the worker cannot answer."""
    args: dict[str, Any] = {"data": base64.b64encode(data).decode("ascii")}
    if ocr:
        args["ocr"] = ocr
    return _worker.call("look", args, timeout=timeout)


def _ocr_image(image: Any) -> Any:
    if isinstance(image, bytes | bytearray):
        return base64.b64encode(image).decode("ascii")
    height, width = image.shape[:2]
    return {"width": int(width), "height": int(height), "bgr": base64.b64encode(image.tobytes()).decode("ascii")}


def stop() -> None:
    _worker.stop()
