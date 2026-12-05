"""Set up SquidWings on Windows, macOS, or Linux with one command.

    python scripts/setup.py                  # check the tools, .venv + packages, build the Rust and Go parts
    python scripts/setup.py --check          # only check the tools and say what to install
    python scripts/setup.py --no-build       # leave the builds to the launcher's first start
    python scripts/setup.py --programs       # also every program the tools and skills use (no sudo)
    python scripts/setup.py --addon trading --addon studio

The launchers run it on their first start (``./linux.sh``, ``windows.bat``) and again with ``setup``. It
checks what the build needs (scripts/toolchain.py: Python, Rust, the C linker, Go, git, room to build),
makes ``.venv`` next to main.py (with uv when it is installed, otherwise ``python -m venv``), installs
requirements.txt held to requirements.lock, picks the GPU libraries, and builds the Rust core of the
harness (required since the move to Rust), the Rust worker and the Go gateway with every core, so the
first start does not wait for them. ``--programs`` then installs every program the tools and skills use
that is missing (cloudflared, Tesseract, Pandoc, jq...), never with sudo (``main.py tools install all``).
Add-ons stay off unless named: ``--addon`` runs ``main.py addon install <name>`` with the new environment.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VENV = ROOT / ".venv"
MIN_PYTHON = (3, 12)
WINDOWS = os.name == "nt"
LAUNCHER = "windows.bat" if WINDOWS else "./linux.sh"


def venv_python() -> Path:
    return VENV / ("Scripts/python.exe" if WINDOWS else "bin/python")


def run(argv: list[str], env: dict[str, str] | None = None) -> int:
    print("  $", " ".join(argv), flush=True)
    return subprocess.run(argv, cwd=ROOT, check=False, env=env).returncode


def step(number: int, total: int, title: str) -> None:
    print(f"\n==> [{number}/{total}] {title}", flush=True)


def venv_hint() -> str:
    """What a Python without its venv module needs (Debian and Ubuntu ship it apart)."""
    if WINDOWS or sys.platform == "darwin":
        return "Pasang ulang Python dari https://www.python.org/downloads"
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    return f"Di Debian atau Ubuntu: sudo apt install python{version}-venv (atau pasang uv: https://docs.astral.sh/uv)"


def make_venv(uv: str | None) -> bool:
    if venv_python().exists():
        print("  .venv sudah ada.")
        return True
    version = f"{sys.version_info[0]}.{sys.version_info[1]}"
    code = run([uv, "venv", "--seed", "--python", version, str(VENV)] if uv else [sys.executable, "-m", "venv", str(VENV)])
    if code == 0 and venv_python().exists():
        return True
    shutil.rmtree(VENV, ignore_errors=True)       # a half-made .venv would make the next start skip setup
    print(f"  .venv gagal dibuat. {venv_hint()}")
    return False


def install_packages(uv: str | None) -> bool:
    py = str(venv_python())
    # requirements.lock holds every package to a tested version, so a new upload upstream cannot slip in.
    held = ["-c", "requirements.lock"] if (ROOT / "requirements.lock").is_file() else []
    code = run([uv, "pip", "install", "--python", py, "-r", "requirements.txt", *held] if uv
               else [py, "-m", "pip", "install", "-r", "requirements.txt", *held])
    if code:
        print("  Paket Python gagal dipasang; lihat pesan di atas (sering karena internet putus: jalankan lagi).")
    return code == 0


def build_parts() -> bool:
    """The Rust core, the Rust worker and the Go gateway, built by the launcher's own code with every core
    (the person is waiting for it; a build behind a running app takes half)."""
    env = {**os.environ, "CARGO_BUILD_JOBS": str(os.cpu_count() or 2)}
    return run([str(venv_python()), "scripts/launch.py", "build"], env=env) == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--addon", action="append", default=[], help="Add-on to install and switch on (trading, studio)")
    parser.add_argument("--gpu", choices=("auto", "on", "off"), default="auto",
                        help="library GPU: auto (hanya bila ada NVIDIA), on, off")
    parser.add_argument("--check", action="store_true", help="hanya memeriksa alat yang dibutuhkan")
    parser.add_argument("--no-build", action="store_true", help="tidak membangun Rust dan Go sekarang")
    parser.add_argument("--programs", action="store_true",
                        help="pasang juga semua program pendukung tools dan skill (tanpa sudo)")
    args = parser.parse_args()
    if sys.version_info < MIN_PYTHON:
        print(f"Butuh Python {'.'.join(map(str, MIN_PYTHON))} atau lebih baru; ini {sys.version.split()[0]}.")
        print("Pasang dari https://www.python.org/downloads" + (" atau: winget install --id Python.Python.3.13 -e"
                                                                if WINDOWS else ""))
        return 1
    sys.path.insert(0, str(ROOT / "scripts"))
    import toolchain

    started = time.monotonic()
    total = 4 + bool(args.programs) + bool(args.addon)
    step(1, total, "Memeriksa alat")
    tools = toolchain.checks()
    print(toolchain.report(tools))
    lacking = toolchain.missing_required(tools)
    if args.check:
        return 1 if lacking else 0

    uv = shutil.which("uv")
    step(2, total, "Lingkungan Python (.venv) dan paket")
    if not make_venv(uv) or not install_packages(uv):
        return 1
    # An NVIDIA GPU gets ONNX Runtime with CUDA and the NVIDIA libraries in their own folder (OCR and
    # whisper use them); any other machine keeps the CPU engines and downloads nothing more.
    step(3, total, "Perangkat untuk kerja berat (GPU)")
    if args.gpu == "off":
        print("  Dilewati (--gpu off).")
    else:
        run([str(venv_python()), "-m", "brain.utils.hardware", "--install", *(["--force"] if args.gpu == "on" else [])])

    step(4, total, "Membangun inti Rust, worker Rust, dan gateway Go")
    rust_ready = not any(c.name.startswith(("Rust", "C linker", "Visual C++")) for c in lacking)
    built = False
    if args.no_build:
        print("  Dilewati (--no-build): launcher membangunnya saat start pertama.")
    elif not rust_ready:
        print("  Dilewati: Rust atau linker C belum siap (lihat langkah 1).")
    else:
        built = build_parts()

    programs_failed = False
    if args.programs:
        step(5, total, "Program pendukung (tanpa sudo)")
        programs_failed = run([str(venv_python()), "main.py", "--no-update", "tools", "install", "all"]) != 0

    failed_addons = []
    if args.addon:
        step(total, total, "Add-on")
        for name in args.addon:
            if run([str(venv_python()), "main.py", "--no-update", "addon", "install", name]):
                failed_addons.append(name)

    minutes = (time.monotonic() - started) / 60
    problems = [f"{c.name} ({c.fix})" if c.fix else c.name for c in lacking]
    if not args.no_build and rust_ready and not built:
        problems.append("build inti Rust (pesannya di atas)")
    problems += [f"add-on {name}" for name in failed_addons]
    if programs_failed:
        problems.append(f"sebagian program pendukung (lihat di atas; cek lagi: {LAUNCHER} tools)")
    if problems:
        print(f"\nBelum lengkap setelah {minutes:.1f} menit. Yang perlu dibereskan:")
        for problem in problems:
            print(f"  - {problem}")
        print(f"Setelah itu jalankan lagi: {LAUNCHER} setup   (cek kapan saja: {LAUNCHER} check)")
        return 1
    print(f"\nSelesai dalam {minutes:.1f} menit. Mulai dengan:\n"
          f"  {LAUNCHER}              web di http://127.0.0.1:8080\n"
          f"  {LAUNCHER} --tunnel     plus link untuk HP (Cloudflare)\n"
          f"  {LAUNCHER} chat         chat di terminal\n"
          f"  {LAUNCHER} check        cek alat dan bagian yang sudah dibangun\n"
          f"  {LAUNCHER} tools install all   program pendukung tools dan skill, tanpa sudo\n"
          "Add-on (trading, studio) mati bawaan: "
          f"{LAUNCHER} addon list")
    return 0


if __name__ == "__main__":
    sys.exit(main())
