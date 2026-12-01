"""The shared worker client (brain/utils/native_worker.py) without a real binary."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import pytest

from brain.utils import native_worker


@pytest.mark.skipif(shutil.which("true") is None, reason="needs the `true` program")
def test_a_stale_binary_starts_a_build_and_the_call_returns_at_once(tmp_path: Path) -> None:
    source = tmp_path / "main.src"
    source.write_text("x")
    spec = native_worker.Spec(
        label="Tes", env="SQUIDWINGS_TES_WORKER", protocol=1, folder=tmp_path, binary=tmp_path / "missing-bin",
        toolchain="true", build_args=(), sources=lambda: [source], install_hint="-",
    )
    worker = native_worker.NativeWorker(spec)
    outcome: list[BaseException] = []

    def call() -> None:
        try:
            worker.call("hello", {})
        except native_worker.WorkerError as exc:
            outcome.append(exc)

    caller = threading.Thread(target=call, daemon=True)
    caller.start()
    caller.join(timeout=10)
    assert not caller.is_alive(), "call() deadlocked while asking for a build"
    assert outcome and "belum tersedia" in str(outcome[0])


def test_it_can_be_switched_off(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    spec = native_worker.Spec(
        label="Tes", env="SQUIDWINGS_TES_WORKER", protocol=1, folder=tmp_path, binary=tmp_path / "bin",
        toolchain="true", build_args=(), sources=lambda: [], install_hint="-",
    )
    monkeypatch.setenv("SQUIDWINGS_TES_WORKER", "off")
    with pytest.raises(native_worker.WorkerError, match="SQUIDWINGS_TES_WORKER=off"):
        native_worker.NativeWorker(spec).call("hello", {})


def _spec(tmp_path: Path, source: Path, **extra: object) -> native_worker.Spec:
    return native_worker.Spec(
        label="Tes", env="SQUIDWINGS_TES_WORKER", protocol=1, folder=tmp_path, binary=tmp_path / "bin" / "worker",
        toolchain="true", build_args=(), sources=lambda: [source], install_hint="-", **extra,  # type: ignore[arg-type]
    )


def test_a_program_the_developer_built_is_used_instead_of_a_new_build(tmp_path: Path) -> None:
    import os
    import time

    source = tmp_path / "main.src"
    source.write_text("x")
    prebuilt = tmp_path / "target" / "worker"
    prebuilt.parent.mkdir()
    prebuilt.write_bytes(b"fresh program")
    now = time.time()
    os.utime(source, (now - 60, now - 60))
    worker = native_worker.NativeWorker(_spec(tmp_path, source, prebuilt=prebuilt))
    assert worker.build() is True
    assert (tmp_path / "bin" / "worker").read_bytes() == b"fresh program"
    assert not worker.stale()


def test_a_developer_build_older_than_the_sources_is_not_used(tmp_path: Path) -> None:
    import os
    import time

    source = tmp_path / "main.src"
    source.write_text("x")
    prebuilt = tmp_path / "target" / "worker"
    prebuilt.parent.mkdir()
    prebuilt.write_bytes(b"old program")
    now = time.time()
    os.utime(prebuilt, (now - 60, now - 60))
    worker = native_worker.NativeWorker(_spec(tmp_path, source, prebuilt=prebuilt))
    worker.build(wait=True)        # built by the toolchain (`true`), not copied
    binary = tmp_path / "bin" / "worker"
    assert not binary.exists() or binary.read_bytes() != b"old program"


def test_only_one_process_builds_at_a_time(tmp_path: Path) -> None:
    import os
    import time

    source = tmp_path / "main.src"
    source.write_text("x")
    spec = _spec(tmp_path, source)
    lock = spec.binary.with_name("worker.building")
    lock.parent.mkdir(parents=True)
    lock.write_text(str(os.getpid()))   # another process (alive: this one) is building
    assert native_worker.NativeWorker(spec).build() is False      # a caller that does not wait gets Python at once
    old = time.time() - native_worker.BUILD_TIMEOUT_S - 5
    os.utime(lock, (old, old))     # ... or it died long ago: the lock is taken over and released
    native_worker.NativeWorker(spec).build(wait=True)
    assert not lock.exists()


def test_a_caller_that_waits_gets_the_build_another_process_finishes(tmp_path: Path) -> None:
    import os

    source = tmp_path / "main.src"
    source.write_text("x")
    spec = _spec(tmp_path, source)
    lock = spec.binary.with_name("worker.building")
    lock.parent.mkdir(parents=True)
    lock.write_text(str(os.getpid()))

    def other_process_finishes() -> None:
        spec.binary.write_bytes(b"built elsewhere")
        lock.unlink()

    timer = threading.Timer(0.6, other_process_finishes)
    timer.start()
    try:
        assert native_worker.NativeWorker(spec).build(wait=True) is True
    finally:
        timer.cancel()


def test_a_lock_left_by_a_process_that_died_is_taken_over(tmp_path: Path) -> None:
    import subprocess
    import sys

    source = tmp_path / "main.src"
    source.write_text("x")
    spec = _spec(tmp_path, source)
    gone = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True,
                          check=True).stdout.strip()
    lock = spec.binary.with_name("worker.building")
    lock.parent.mkdir(parents=True)
    lock.write_text(gone)
    native_worker.NativeWorker(spec).build(wait=True)
    assert not lock.exists()
