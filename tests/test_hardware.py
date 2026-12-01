"""brain/utils/hardware.py: an NVIDIA GPU when there is one, else the CPU, with an override."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from brain.utils import hardware


@pytest.fixture(autouse=True)
def fresh(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SQUIDWINGS_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SQUIDWINGS_DEVICE", raising=False)
    hardware.nvidia_present.cache_clear()
    hardware.preload_cuda_libraries.cache_clear()


def _gpu_folder(root: Path) -> Path:
    capi = root / "gpu" / "onnxruntime" / "capi"
    capi.mkdir(parents=True)
    suffix = ".dll" if sys.platform == "win32" else ".so"
    library = capi / (f"onnxruntime{suffix}" if sys.platform == "win32" else "libonnxruntime.so.1.24.1")
    library.write_bytes(b"")
    (capi / f"{'' if sys.platform == 'win32' else 'lib'}onnxruntime_providers_cuda{suffix}").write_bytes(b"")
    (root / "gpu" / "nvidia" / "cublas" / ("bin" if sys.platform == "win32" else "lib")).mkdir(parents=True)
    return library


@pytest.mark.parametrize(("setting", "nvidia", "expected"), [
    ("auto", True, True), ("auto", False, False), ("cpu", True, False), ("cuda", False, True), ("aneh", False, False),
])
def test_the_device_follows_the_machine_and_the_override(monkeypatch: pytest.MonkeyPatch, setting: str, nvidia: bool,
                                                         expected: bool) -> None:
    monkeypatch.setenv("SQUIDWINGS_DEVICE", setting)
    monkeypatch.setattr(hardware, "nvidia_present", lambda: nvidia)
    assert hardware.use_cuda() is expected
    assert hardware.describe().startswith("NVIDIA" if expected else "CPU")


def test_a_cpu_machine_gets_no_gpu_library_and_no_extra_environment(monkeypatch: pytest.MonkeyPatch,
                                                                    tmp_path: Path) -> None:
    _gpu_folder(tmp_path / "home")
    monkeypatch.setattr(hardware, "nvidia_present", lambda: False)
    assert hardware.library_env() == {}
    assert hardware.preload_cuda_libraries() == 0
    assert hardware.install_gpu_libraries() is False


def test_an_nvidia_machine_finds_the_cuda_build_and_its_libraries(monkeypatch: pytest.MonkeyPatch,
                                                                  tmp_path: Path) -> None:
    from brain.utils import rust_worker

    library = _gpu_folder(tmp_path / "home")
    monkeypatch.setattr(hardware, "nvidia_present", lambda: True)
    assert hardware.onnxruntime_gpu_library() == library
    variable = "PATH" if sys.platform == "win32" else "LD_LIBRARY_PATH"
    assert "cublas" in hardware.library_env()[variable]
    assert rust_worker.onnxruntime_library() == library


def test_without_the_cuda_provider_the_library_is_not_taken_for_a_gpu_build(monkeypatch: pytest.MonkeyPatch,
                                                                            tmp_path: Path) -> None:
    capi = tmp_path / "home" / "gpu" / "onnxruntime" / "capi"
    capi.mkdir(parents=True)
    (capi / "libonnxruntime.so.1").write_bytes(b"")
    monkeypatch.setattr(hardware, "nvidia_present", lambda: True)
    assert hardware.onnxruntime_gpu_library() is None


def test_whisper_stays_on_the_cpu_without_nvidia(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.utils import whisper_stt

    monkeypatch.delenv("VOICE_STT_DEVICE", raising=False)
    monkeypatch.setattr(hardware, "nvidia_present", lambda: False)
    assert whisper_stt._device() == ("cpu", "int8")
