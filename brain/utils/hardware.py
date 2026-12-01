"""Which device heavy work runs on: an NVIDIA GPU when the machine has one, else the CPU.

One answer for every engine (OCR in the Rust worker, whisper, anything added later), on Linux,
Windows and macOS. ``SQUIDWINGS_DEVICE`` overrides it: ``auto`` (default), ``cpu``, or ``cuda``.

The GPU libraries (ONNX Runtime with CUDA, cuDNN, cuBLAS) are not swapped into the Python packages:
``scripts/setup.py`` installs them into their own folder (``gpu_dir()``) on a machine with an NVIDIA
GPU, and the engines load them from there. A machine without one never downloads them.
"""

from __future__ import annotations

import ctypes
import functools
import os
import shutil
import subprocess
import sys
from pathlib import Path

from brain.utils.logger import get_logger

logger = get_logger(__name__)

GPU_PACKAGES = ("onnxruntime-gpu", "nvidia-cudnn-cu12", "nvidia-cublas-cu12", "nvidia-cuda-runtime-cu12",
                "nvidia-cufft-cu12", "nvidia-curand-cu12", "nvidia-cuda-nvrtc-cu12")


def wanted() -> str:
    choice = os.getenv("SQUIDWINGS_DEVICE", "auto").strip().lower()
    return choice if choice in {"auto", "cpu", "cuda"} else "auto"


@functools.cache
def nvidia_present() -> bool:
    """An NVIDIA GPU with its driver loaded on this machine."""
    if sys.platform == "darwin":
        return False
    if sys.platform.startswith("linux") and (Path("/proc/driver/nvidia/version").exists() or Path("/dev/nvidia0").exists()):
        return True
    tool = shutil.which("nvidia-smi") or (r"C:\Windows\System32\nvidia-smi.exe" if sys.platform == "win32" else None)
    if tool is None or not Path(tool).exists():
        return False
    try:
        found = subprocess.run([tool, "-L"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return found.returncode == 0 and "GPU" in found.stdout


def use_cuda() -> bool:
    """Whether heavy work should try the NVIDIA GPU (it still falls back to the CPU if that fails)."""
    choice = wanted()
    if choice == "cpu":
        return False
    return choice == "cuda" or nvidia_present()


def gpu_dir() -> Path:
    """Where setup puts the CUDA builds of the engines (outside the checkout and the venv)."""
    from brain.config.paths import user_data_root

    return user_data_root() / "gpu"


def cuda_library_dirs() -> list[Path]:
    """The folders holding the CUDA libraries the pip packages brought (nvidia/*/lib, onnxruntime/capi)."""
    root = gpu_dir()
    if not root.is_dir():
        return []
    lib = "bin" if sys.platform == "win32" else "lib"
    folders = sorted(p for p in (root / "nvidia").glob(f"*/{lib}") if p.is_dir())
    capi = root / "onnxruntime" / "capi"
    return [*folders, *([capi] if capi.is_dir() else [])]


def onnxruntime_gpu_library() -> Path | None:
    """The ONNX Runtime library with the CUDA provider, when setup installed it."""
    capi = gpu_dir() / "onnxruntime" / "capi"
    if not capi.is_dir():
        return None
    has_cuda = any(p.name.startswith(("libonnxruntime_providers_cuda", "onnxruntime_providers_cuda")) for p in capi.iterdir())
    main = next((p for p in sorted(capi.iterdir()) if p.name.startswith(("libonnxruntime.so", "onnxruntime.dll"))), None)
    return main if has_cuda else None


def library_env() -> dict[str, str]:
    """Environment for a child process (the Rust worker) so it finds the CUDA libraries."""
    folders = [str(p) for p in cuda_library_dirs()]
    if not folders or not use_cuda():
        return {}
    name = "PATH" if sys.platform == "win32" else "LD_LIBRARY_PATH"
    current = os.environ.get(name, "")
    return {name: os.pathsep.join([*folders, *([current] if current else [])])}


@functools.cache
def preload_cuda_libraries() -> int:
    """Load cuBLAS, cuDNN and the CUDA runtime into this process (for whisper's CTranslate2), which
    finds them by name only. Returns how many were loaded."""
    if not use_cuda():
        return 0
    loaded = 0
    pattern = "*.dll" if sys.platform == "win32" else "lib*.so*"
    for folder in cuda_library_dirs():
        if folder.name == "capi":
            continue
        for path in sorted(folder.glob(pattern)):
            try:
                ctypes.CDLL(str(path), mode=getattr(ctypes, "RTLD_GLOBAL", 0))
                loaded += 1
            except OSError as exc:
                logger.debug(f"[gpu] {path.name} tidak termuat: {exc}")
    return loaded


def install_gpu_libraries(force: bool = False) -> bool:
    """Put ONNX Runtime with CUDA and the NVIDIA libraries into ``gpu_dir()`` (about 1.5 GB), only on a
    machine with an NVIDIA GPU (or ``force``). Uses the running Python's pip, through uv when present."""
    if not (force or use_cuda()):
        print("Tidak ada GPU NVIDIA: OCR dan whisper memakai CPU, tidak ada yang diunduh.")
        return False
    target = gpu_dir()
    target.mkdir(parents=True, exist_ok=True)
    uv = shutil.which("uv")
    argv = ([uv, "pip", "install", "--python", sys.executable] if uv else [sys.executable, "-m", "pip", "install"])
    argv += ["--upgrade", "--target", str(target), *GPU_PACKAGES]
    print("  $", " ".join(argv))
    done = subprocess.run(argv, check=False)
    if done.returncode != 0 or onnxruntime_gpu_library() is None:
        print("Library GPU gagal dipasang; OCR dan whisper tetap jalan di CPU.")
        return False
    print(f"Library GPU terpasang di {target}.")
    return True


def describe() -> str:
    if use_cuda():
        return "NVIDIA (CUDA)" + ("" if onnxruntime_gpu_library() else ", library GPU belum terpasang: jalankan setup")
    return "CPU"


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Perangkat untuk kerja berat: NVIDIA bila ada, selain itu CPU")
    parser.add_argument("--install", action="store_true", help="pasang library GPU bila ada NVIDIA")
    parser.add_argument("--force", action="store_true", help="pasang walau NVIDIA tidak terdeteksi")
    options = parser.parse_args()
    print(f"Perangkat: {describe()}")
    if options.install:
        install_gpu_libraries(force=options.force)


__all__ = ["cuda_library_dirs", "describe", "gpu_dir", "install_gpu_libraries", "library_env", "nvidia_present", "onnxruntime_gpu_library",
           "preload_cuda_libraries", "use_cuda", "wanted"]
