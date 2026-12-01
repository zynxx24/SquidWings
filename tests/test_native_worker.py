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
