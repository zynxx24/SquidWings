"""What this machine needs to build and run SquidWings, checked the same way on Windows, macOS and Linux.

Since the move to Rust (docs/RUST_MIGRATION.md) the harness core is a Rust library, so Rust and the C
linker it links with are required. Go builds the web gateway; without it the Python server runs alone.
git keeps the checkout current. Each missing or too old tool comes with the command that installs it on
this system (apt, dnf, pacman, zypper, apk, Homebrew or winget). The minimum versions are read from the
sources: ``rust-version`` in rust/Cargo.toml and the ``go`` line of go/go.mod.

Standard library only: setup.py runs this with the system Python, before .venv exists. The programs the
media tools use (ffmpeg, Node, HyperFrames) are listed by ``main.py tools``.

    python scripts/toolchain.py        # the report; exit 1 when something required is missing
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = os.name == "nt"
MAC = sys.platform == "darwin"
MIN_PYTHON = (3, 12)
# The worker and the core built in their temporary folders took 750 MB (measured 2026-12-05); twice
# that leaves room for the crates downloaded on the way.
BUILD_SPACE_GB = 1.5
RUSTUP_UNIX = "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
VSWHERE = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / \
    "Microsoft Visual Studio" / "Installer" / "vswhere.exe"


@dataclass(frozen=True)
class Check:
    name: str
    found: str          # the version found, "" when missing
    need: str           # what is needed, in words
    ok: bool
    required: bool
    why: str            # what it is for, or what stops without it
    fix: str = ""       # how to install or upgrade it here


def version_of(text: str) -> tuple[int, ...]:
    """The first dotted version in a program's answer: 'rustc 1.96.0 (ac68 2026-05-25)' is (1, 96, 0)."""
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", text or "")
    return tuple(int(part) for part in match.groups() if part is not None) if match else ()


def dotted(numbers: tuple[int, ...]) -> str:
    return ".".join(map(str, numbers))


def at_least(have: tuple[int, ...], need: tuple[int, ...]) -> bool:
    width = max(len(have), len(need))
    return bool(have) and have + (0,) * (width - len(have)) >= need + (0,) * (width - len(need))


def answer(*argv: str) -> str:
    """What a program prints for its version, or '' when it is not there or fails."""
    if shutil.which(argv[0]) is None:
        return ""
    try:
        done = subprocess.run(list(argv), capture_output=True, text=True, timeout=20, check=False,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return (done.stdout or "") + (done.stderr or "") if done.returncode == 0 else ""


def min_rust() -> tuple[int, ...]:
    """The ``rust-version`` rust/Cargo.toml declares: the newest one any locked crate needs."""
    import tomllib

    try:
        manifest = tomllib.loads((ROOT / "rust" / "Cargo.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return ()
    return version_of(str(manifest.get("package", {}).get("rust-version", "")))


def min_go() -> tuple[int, ...]:
    try:
        text = (ROOT / "go" / "go.mod").read_text(encoding="utf-8")
    except OSError:
        return ()
    match = re.search(r"^go\s+(\S+)", text, re.MULTILINE)
    return version_of(match.group(1)) if match else ()


def package_manager(release: str | None = None) -> str:
    """The system's package manager: winget, brew, apt, dnf, pacman, zypper or apk; '' when none is known.
    ``release`` is /etc/os-release's text (read when not given)."""
    if WINDOWS:
        return "winget" if shutil.which("winget") else ""
    if MAC:
        return "brew" if shutil.which("brew") else ""
    if release is None:
        try:
            release = Path("/etc/os-release").read_text(encoding="utf-8")
        except OSError:
            release = ""
    release = release.lower()
    families = " ".join(re.findall(r"^(?:id|id_like)=\"?([^\"\n]+)", release, re.MULTILINE))
    for manager, names in (("apt", ("debian", "ubuntu")), ("dnf", ("fedora", "rhel", "centos")),
                           ("pacman", ("arch",)), ("zypper", ("suse",)), ("apk", ("alpine",))):
        if any(name in families.split() for name in names) and shutil.which(manager if manager != "apt" else "apt-get"):
            return manager
    return ""


# How to install each tool, by package manager. Rust on Linux and macOS comes from rustup, as the Rust
# project recommends: distribution packages are often too old for the crates' rust-version.
INSTALL = {
    "git": {"winget": "winget install --id Git.Git -e", "brew": "brew install git", "apt": "sudo apt install git",
            "dnf": "sudo dnf install git", "pacman": "sudo pacman -S git", "zypper": "sudo zypper install git",
            "apk": "sudo apk add git", "": "https://git-scm.com/downloads"},
    "rust": {"winget": "winget install --id Rustlang.Rustup -e", "": RUSTUP_UNIX},
    "linker": {"winget": "winget install --id Microsoft.VisualStudio.2022.BuildTools -e --override "
                         "\"--quiet --wait --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended\"",
               "brew": "xcode-select --install", "apt": "sudo apt install build-essential",
               "dnf": "sudo dnf install gcc", "pacman": "sudo pacman -S base-devel",
               "zypper": "sudo zypper install gcc", "apk": "sudo apk add build-base",
               "": "xcode-select --install" if MAC else "pasang gcc atau clang dari paket sistem Anda"},
    "go": {"winget": "winget install --id GoLang.Go -e", "brew": "brew install go", "apt": "sudo apt install golang-go",
           "dnf": "sudo dnf install golang", "pacman": "sudo pacman -S go", "zypper": "sudo zypper install go",
           "apk": "sudo apk add go", "": "https://go.dev/dl"},
}


def install_command(tool: str, manager: str | None = None) -> str:
    table = INSTALL[tool]
    manager = package_manager() if manager is None else manager
    return table.get(manager) or table[""]


def check_python() -> Check:
    have = sys.version_info[:3]
    return Check("Python", dotted(have), f"{dotted(MIN_PYTHON)} atau lebih baru", have >= MIN_PYTHON, True,
                 "agent, model AI, dan server web", "https://www.python.org/downloads")


def check_git() -> Check:
    found = version_of(answer("git", "--version"))
    return Check("git", dotted(found), "versi apa saja", bool(found), False,
                 "mengambil versi terbaru SquidWings dan skills dari GitHub", install_command("git"))


def check_rust() -> Check:
    need = min_rust()
    have = version_of(answer("rustc", "--version"))
    cargo = bool(answer("cargo", "--version"))
    ok = cargo and at_least(have, need)
    if have and cargo and not ok:
        fix = "rustup update stable" if shutil.which("rustup") else install_command("rust")
    else:
        fix = install_command("rust")
    return Check("Rust (cargo)", dotted(have) if cargo else "", f"{dotted(need) or '?'} atau lebih baru", ok, True,
                 "inti harness dan worker untuk dokumen, PDF, OCR, dan pencarian file (wajib sejak migrasi)", fix)


def _msvc() -> str:
    """The installed Visual C++ build tools' version, or ''."""
    if not VSWHERE.exists():
        return ""
    found = answer(str(VSWHERE), "-latest", "-products", "*", "-requires",
                   "Microsoft.VisualStudio.Component.VC.Tools.x86.x64", "-property", "catalog_productDisplayVersion")
    return found.strip().splitlines()[0] if found.strip() else ""


def check_linker() -> Check:
    if WINDOWS:
        found = _msvc()
        return Check("Visual C++ Build Tools", found, "workload C++ (VCTools)", bool(found), True,
                     "linker yang dipakai Rust di Windows", install_command("linker"))
    for compiler in ("cc", "clang", "gcc"):
        found = version_of(answer(compiler, "--version"))
        if found:
            return Check("C linker", f"{compiler} {dotted(found)}", "cc, gcc, atau clang", True, True,
                         "linker yang dipakai Rust")
    return Check("C linker", "", "cc, gcc, atau clang", False, True, "linker yang dipakai Rust",
                 install_command("linker"))


def check_go() -> Check:
    need = min_go()
    have = version_of(answer("go", "version"))
    ok = at_least(have, need)
    why = "gateway web yang lebih cepat (tanpa Go, server Python jalan sendiri)"
    if have and not ok and at_least(have, (1, 21)):
        # Go 1.21 and newer fetches the version go.mod names on its own (GOTOOLCHAIN=auto).
        return Check("Go", dotted(have), f"{dotted(need)} atau lebih baru", True, False,
                     f"{why}; versi {dotted(need)} diunduh Go sendiri saat build pertama (butuh internet)")
    return Check("Go", dotted(have), f"{dotted(need) or '?'} atau lebih baru", ok, False, why, install_command("go"))


def free_gb(folder: Path) -> float:
    try:
        return shutil.disk_usage(folder).free / 1024 ** 3
    except OSError:
        return 0.0


def check_build_space() -> Check:
    folder = Path(tempfile.gettempdir())
    free = free_gb(folder)
    fix = "kosongkan ruang di sana, atau pilih folder lain: TMPDIR=/folder/lain ./linux.sh" if not WINDOWS \
        else "kosongkan ruang di sana, atau arahkan TEMP ke drive lain"
    return Check(f"Ruang build ({folder})", f"{free:.1f} GB kosong", f"{BUILD_SPACE_GB:g} GB", free >= BUILD_SPACE_GB,
                 True, "folder sementara tempat Rust dan Go dibangun (dihapus setelah selesai)", fix)


def checks() -> list[Check]:
    return [check_python(), check_git(), check_rust(), check_linker(), check_go(), check_build_space()]


def missing_required(found: list[Check]) -> list[Check]:
    return [c for c in found if c.required and not c.ok]


def report(found: list[Check]) -> str:
    """The checks as plain lines: a mark, the tool, its version, and for a problem what to run."""
    lines = []
    for c in found:
        mark = "OK " if c.ok else ("GAGAL" if c.required else "  - ")
        version = c.found or "tidak ada"
        lines.append(f"  [{mark:5}] {c.name}: {version} (perlu {c.need}) - {c.why}")
        if not c.ok and c.fix:
            lines.append(f"            pasang: {c.fix}")
    return "\n".join(lines)


def main() -> int:
    found = checks()
    print("Alat untuk membangun dan menjalankan SquidWings:")
    print(report(found))
    lacking = missing_required(found)
    if lacking:
        print(f"\nYang wajib belum siap: {', '.join(c.name for c in lacking)}. Pasang dulu, lalu jalankan lagi.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
