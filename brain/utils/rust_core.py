"""The harness in Rust, loaded into this Python process (docs/RUST_MIGRATION.md, fase 11).

``brain/`` moves to Rust one module at a time, and the Python file goes once its module is in Rust (the
owner's decision, 2026-12-03: everything becomes Rust). The ported code lives in ``rust/core`` (crate
``squidwings-core``). Built with its ``python`` feature it is a Python extension, ``squidwings_core``,
which the Python code that is left calls like a Python module: no worker process, no JSON.

    from brain.utils import rust_core
    index = rust_core.core().Index({"id": [("text", 1.0)]})

Rust is therefore required. The library is built like the Rust worker (brain/utils/native_worker.py):
at low priority, in a temporary folder deleted afterwards, so only the 0.5 MB library stays in
``rust/bin/``. The launcher and the web server build it at start; ``core()`` builds it and waits when
it is still missing or older than its sources, and raises ``CoreMissingError`` with what to install when it
cannot be built.
"""

from __future__ import annotations

import importlib.machinery
import importlib.util
import shutil
import sys
import threading
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Protocol, cast

from brain.utils.logger import get_logger
from brain.utils.native_worker import ROOT, NativeWorker, Spec

logger = get_logger(__name__)

CORE_DIR = ROOT / "rust" / "core"
PROTOCOL = 2
MODULE = "squidwings_core"
INSTALL_HINT = "pasang Rust dari https://rustup.rs, lalu jalankan ulang SquidWings"


class Index(Protocol):
    """BM25 over weighted fields (rust/core/src/relevance.rs)."""

    def __len__(self) -> int: ...
    def idf(self, term: str) -> float: ...
    def score(self, doc_id: str, query_terms: Iterable[str]) -> float: ...
    def rank(self, query: str, limit: int = 10, min_score: float = 0.0,
             only: Iterable[str] | None = None) -> list[tuple[str, float]]: ...


class TriggerWeights(Protocol):
    """IDF weights of exact trigger phrases (rust/core/src/relevance.rs)."""

    def __contains__(self, doc_id: str) -> bool: ...
    def weight(self, phrase: str) -> float: ...
    def score(self, doc_id: str, text: str) -> float: ...
    def matched(self, doc_id: str, text: str) -> list[str]: ...


class Core(Protocol):
    """What ``squidwings_core`` offers; grows with every ported module."""

    PROTOCOL: int

    def Index(self, docs: Mapping[str, Sequence[tuple[str | None, float]]]) -> Index: ...  # noqa: N802
    def TriggerWeights(self, triggers: Mapping[str, Sequence[str]]) -> TriggerWeights: ...  # noqa: N802
    def words(self, text: str) -> list[str]: ...
    def has_phrase(self, phrase: str, text: str) -> bool: ...


class CoreMissingError(RuntimeError):
    """The Rust core is not built and cannot be built here."""


def _built_name() -> str:
    """The library cargo writes, by platform."""
    if sys.platform == "win32":
        return "release/squidwings_core.dll"
    if sys.platform == "darwin":
        return "release/libsquidwings_core.dylib"
    return "release/libsquidwings_core.so"


def library_path() -> Path:
    return ROOT / "rust" / "bin" / ("squidwings_core.pyd" if sys.platform == "win32" else "squidwings_core.so")


def _sources() -> Iterator[Path]:
    yield ROOT / "rust" / "Cargo.toml"     # the workspace: release profile, members
    yield ROOT / "rust" / "Cargo.lock"
    yield CORE_DIR / "Cargo.toml"
    yield CORE_DIR / "build.rs"
    yield from (CORE_DIR / "src").rglob("*.rs")


_builder = NativeWorker(Spec(
    label="Rust-core", env="SQUIDWINGS_RUST_CORE", protocol=PROTOCOL, folder=ROOT / "rust",
    binary=library_path(), toolchain="cargo",
    build_args=("build", "--release", "--locked", "--quiet", "-p", "squidwings-core", "--features", "python"),
    sources=_sources, install_hint="https://rustup.rs",
    scratch_env="CARGO_TARGET_DIR", built=_built_name(),
    # PyO3 reads the interpreter it builds for from here: the one running SquidWings.
    build_env=lambda: {"PYO3_PYTHON": sys.executable},
))

_lock = threading.Lock()
_module: Core | None = None


def stale() -> bool:
    return _builder.stale()


def build(wait: bool = True) -> bool:
    """Build the library if it is missing or older than its sources. True when it is ready."""
    return _builder.build(wait=wait)


def warm() -> None:
    """Start a background build at start-up when the library is missing or stale."""
    _builder.build()


def core() -> Core:
    """The loaded ``squidwings_core`` module. Built first, waiting, when missing or stale."""
    global _module
    if _module is not None:
        return _module
    with _lock:
        if _module is not None:
            return _module
        if _builder.stale():
            if shutil.which("cargo") is None:
                raise CoreMissingError(f"Inti Rust SquidWings belum dibangun dan cargo tidak ada: {INSTALL_HINT}.")
            logger.info("[rust-core] membangun inti Rust (sekali, sekitar setengah menit)")
            if not _builder.build(wait=True):
                raise CoreMissingError("Build inti Rust (rust/core) gagal; lihat log di atas, atau jalankan "
                                  "`cd rust && cargo build --release -p squidwings-core --features python`.")
        _module = _load(library_path())
        return _module


def _load(path: Path) -> Core:
    loader = importlib.machinery.ExtensionFileLoader(MODULE, str(path))
    spec = importlib.util.spec_from_file_location(MODULE, path, loader=loader)
    if spec is None:
        raise CoreMissingError(f"{path} tidak bisa dibaca")
    module = importlib.util.module_from_spec(spec)
    try:
        loader.exec_module(module)
    except (ImportError, OSError) as exc:
        raise CoreMissingError(f"{path.name} gagal dimuat: {exc}") from exc
    if getattr(module, "PROTOCOL", None) != PROTOCOL:
        raise CoreMissingError(f"{path.name} protokol {getattr(module, 'PROTOCOL', None)}, perlu {PROTOCOL}: "
                          "hapus file itu supaya dibangun ulang")
    logger.info(f"[rust-core] {path.name} dimuat")
    return cast(Core, module)

