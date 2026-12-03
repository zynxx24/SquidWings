"""What linux.sh and windows.bat do before SquidWings starts, the same on every OS:

1. stop the older SquidWings session on the ports this start needs (the Go gateway with its Python server,
   a Python server alone, or the systemd user service that runs them, which would otherwise start again);
2. get the newest SquidWings and skills from GitHub (``main.py update``, ``main.py skills update``);
3. build what is compiled: the Go gateway and the Rust worker, when their sources are newer;

then the launcher runs it. On a developer's checkout step 2 is skipped, and the app is started with
``--no-update``: the code there is the newest, and it is the developer who pushes. A checkout is a
developer's when ``git config squidwings.dev true`` was set in it (stays local, never committed) or
``SQUIDWINGS_DEV=1``.

    python scripts/launch.py prepare gateway|web|chat [the launcher's arguments]
    python scripts/launch.py dev        # exit 0 on a developer's checkout

``prepare`` exits 3 when the update changed the checkout, so the launcher starts itself again on the new
code; 0 otherwise. A failed update or build is reported and the start goes on with what is there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

UPDATED = 3
WINDOWS = os.name == "nt"
PYTHON = ROOT / ".venv" / ("Scripts/python.exe" if WINDOWS else "bin/python")
GATEWAY = ROOT / "go" / "bin" / ("squidwings.exe" if WINDOWS else "squidwings")


def say(text: str) -> None:
    print(text, flush=True)


def is_dev() -> bool:
    if os.environ.get("SQUIDWINGS_DEV", "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    try:
        done = subprocess.run(["git", "config", "--get", "--bool", "squidwings.dev"], cwd=ROOT,
                              capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return done.stdout.strip() == "true"


def option(args: list[str], name: str, default: str) -> str:
    """The value of --name / -name, given as two words or with '=' (Go's flag package takes both)."""
    for i, arg in enumerate(args):
        for dash in ("--", "-"):
            flag = dash + name
            if arg == flag and i + 1 < len(args):
                return args[i + 1]
            if arg.startswith(flag + "="):
                return arg.split("=", 1)[1]
    return default


def needed_ports(mode: str, args: list[str]) -> list[tuple[str, int]]:
    """(host, port) this start will listen on: the gateway's and its Python server's, or the web server's."""
    try:
        if mode == "gateway":
            if option(args, "attach", ""):
                return [(option(args, "host", "127.0.0.1"), int(option(args, "port", "8080")))]
            return [(option(args, "host", "127.0.0.1"), int(option(args, "port", "8080"))),
                    ("127.0.0.1", int(option(args, "backend-port", "8090")))]
        if mode == "web":
            port = option(args, "port", "") or option(args, "p", "8080")
            return [(option(args, "host", "127.0.0.1"), int(port))]
    except ValueError:
        return []
    return []


def stop_old(places: Iterable[tuple[str, int]]) -> None:
    """Stop an older SquidWings on these ports. A program that is not SquidWings is left alone."""
    from brain.utils import ports

    for host, port in places:
        if ports.port_free(host, port):
            continue
        holder = ports.holder(host, port)
        if not holder.squidwings:
            say(f"Port {port} dipakai {holder.describe()}, bukan SquidWings: dibiarkan.")
            continue
        say(f"Menghentikan sesi SquidWings lama di port {port}: {holder.describe()}...")
        if ports.stop(holder.pid, port, host, unit=holder.unit):
            if holder.unit and holder.unit != ports.unit_of("self"):
                say(f"  Layanan {holder.unit} dihentikan. Nyalakan lagi nanti: systemctl --user start {holder.unit}")
            say(f"  Port {port} bebas.")
        else:
            hint = f"systemctl --user stop {holder.unit}" if holder.unit else f"kill {holder.pid}"
            say(f"  Sesi lama belum berhenti. Hentikan sendiri ({hint}), lalu jalankan lagi.")


def head() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True,
                              timeout=10, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def app(*args: str, timeout: int) -> None:
    """Run a main.py command with the app's Python; a failure is reported, the start goes on."""
    try:
        done = subprocess.run([str(PYTHON), "main.py", *args], cwd=ROOT, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        say(f"  main.py {' '.join(args)} lebih dari {timeout // 60} menit; dilewati.")
        return
    if done.returncode:
        say(f"  main.py {' '.join(args)} gagal (kode {done.returncode}); jalan dengan versi yang ada.")


def update() -> bool:
    """Newest SquidWings and skills from GitHub. True when the checkout moved."""
    before = head()
    say("Mengambil versi terbaru SquidWings dari GitHub...")
    app("update", timeout=1200)
    say("Mengambil versi terbaru skills dari GitHub...")
    app("--no-update", "skills", "update", timeout=900)
    return bool(before) and head() != before


def _newer_than(binary: Path, sources: Iterable[Path]) -> bool:
    try:
        built = binary.stat().st_mtime
    except OSError:
        return False
    return all(path.stat().st_mtime <= built for path in sources)


def build_gateway() -> None:
    folder = ROOT / "go"
    sources = [p for p in folder.rglob("*") if p.suffix == ".go" or p.name in ("go.mod", "go.sum")]
    if _newer_than(GATEWAY, sources):
        return
    if not shutil.which("go"):
        if not GATEWAY.exists():
            say("Go belum terpasang, jadi server Python jalan sendiri tanpa gateway. Pasang Go dari https://go.dev/dl supaya lebih cepat.")
        return
    say("Membangun gateway Go...")
    done = subprocess.run(["go", "build", "-trimpath", "-o", str(GATEWAY.relative_to(folder)), "./cmd/squidwings"],
                          cwd=folder, check=False)
    if done.returncode:
        say("  Build gateway Go gagal; lihat pesan di atas.")


def build_worker() -> None:
    from brain.utils import rust_worker

    if not rust_worker.enabled():
        return
    if not rust_worker.stale():
        return
    if not shutil.which("cargo"):
        say("Rust (cargo) belum terpasang: pekerjaan berat jalan di Python. Pasang dari https://rustup.rs supaya lebih cepat.")
        return
    say("Membangun worker Rust (pertama kali bisa beberapa menit)...")
    if not rust_worker.build(wait=True):
        say("  Build worker Rust gagal; pekerjaan berat jalan di Python dulu.")


def build_core() -> None:
    from brain.utils import rust_core

    if not rust_core.stale():
        return
    if not shutil.which("cargo"):
        say(f"Rust wajib untuk SquidWings: {rust_core.INSTALL_HINT}.")
        return
    say("Membangun inti Rust harness...")
    if not rust_core.build(wait=True):
        say("  Build inti Rust gagal; lihat pesan di atas.")


def prepare(mode: str, args: list[str]) -> int:
    stop_old(needed_ports(mode, args))
    moved = False
    if is_dev():
        say("Checkout developer (git config squidwings.dev): tidak mengambil dari GitHub.")
    elif os.environ.get("SQUIDWINGS_LAUNCH_UPDATED"):
        pass                                      # just started again on the new code: no second pull
    else:
        moved = update()
    if moved:
        say("Versi baru terpasang; launcher dijalankan ulang dengan kode baru.")
        return UPDATED
    if mode == "gateway":
        build_gateway()
    build_worker()
    build_core()
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["dev"]:
        return 0 if is_dev() else 1
    if len(argv) >= 2 and argv[0] == "prepare" and argv[1] in ("gateway", "web", "chat"):
        return prepare(argv[1], argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
