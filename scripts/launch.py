"""What linux.sh and windows.bat do before SquidWings starts, the same on every OS:

1. stop the older SquidWings session on the ports this start needs (the Go gateway with its Python server,
   a Python server alone, or the systemd user service that runs them, which would otherwise start again);
2. get the newest SquidWings and skills from GitHub (``main.py update``, ``main.py skills update``);
3. build what is compiled, when its sources are newer: the Rust core of the harness first (required since
   the move to Rust), then the Go gateway and the Rust worker;

then the launcher runs it. On a developer's checkout step 2 is skipped, and the app is started with
``--no-update``: the code there is the newest, and it is the developer who pushes. A checkout is a
developer's when ``git config squidwings.dev true`` was set in it (stays local, never committed) or
``SQUIDWINGS_DEV=1``.

    python scripts/launch.py prepare gateway|web|chat [the launcher's arguments]
    python scripts/launch.py check      # tools, versions, and what is built; exit 1 when the app cannot run
    python scripts/launch.py build      # build every part now (setup.py); exit 1 when the core fails
    python scripts/launch.py dev        # exit 0 on a developer's checkout

``prepare`` exits 3 when the update changed the checkout, so the launcher starts itself again on the new
code; 4 when the Rust core is missing and cannot be built, so the launcher stops with what to install
instead of starting an app that cannot work; 0 otherwise. A failed update, or a failed gateway or worker
build, is reported and the start goes on with what is there.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import toolchain  # noqa: E402  (scripts/toolchain.py: standard library only)

UPDATED = 3
NO_CORE = 4
TICK_S = 20.0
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


def _quiet_build_logs() -> None:
    """The builders log their own start, time and error; the launcher says those itself, once."""
    import logging

    logging.getLogger("brain.utils.native_worker").setLevel(logging.ERROR)


def timed(what: str, work: Callable[[], bool]) -> bool:
    """Run a build, saying every TICK_S seconds that it is still going and at the end how long it took."""
    _quiet_build_logs()
    say(f"{what}...")
    started = time.monotonic()
    done = threading.Event()

    def tick() -> None:
        while not done.wait(TICK_S):
            say(f"  masih berjalan ({time.monotonic() - started:.0f} detik)")

    ticker = threading.Thread(target=tick, daemon=True)
    ticker.start()
    try:
        ok = work()
    finally:
        done.set()
        ticker.join()
    say(f"  {'selesai' if ok else 'gagal'} dalam {time.monotonic() - started:.0f} detik")
    return ok


def show_error(text: str) -> None:
    lines = [line for line in text.strip().splitlines() if line.strip()][-20:]
    for line in lines:
        say(f"    {line}")


def _gateway_sources() -> list[Path]:
    folder = ROOT / "go"
    return [p for p in folder.rglob("*") if p.suffix == ".go" or p.name in ("go.mod", "go.sum")]


def gateway_current() -> bool:
    return _newer_than(GATEWAY, _gateway_sources())


def build_gateway() -> bool:
    """The Go gateway, when Go is here and the sources are newer. True when a current gateway is there."""
    if gateway_current():
        return True
    if not shutil.which("go"):
        if not GATEWAY.exists():
            say("Go belum terpasang, jadi server Python jalan sendiri tanpa gateway. Pasang Go supaya lebih cepat: "
                f"{toolchain.install_command('go')}")
        return False
    folder = ROOT / "go"

    def work() -> bool:
        done = subprocess.run(["go", "build", "-trimpath", "-o", str(GATEWAY.relative_to(folder)), "./cmd/squidwings"],
                              cwd=folder, check=False)
        return done.returncode == 0

    if not timed("Membangun gateway Go", work):
        say("  Build gateway Go gagal (pesannya di atas); server jalan dengan gateway lama atau Python saja.")
        return False
    return True


def build_worker() -> bool:
    """The Rust worker (documents, PDF, OCR, file search). True when a current worker is there."""
    from brain.utils import rust_worker

    if not rust_worker.enabled() or not rust_worker.stale():
        return True
    if not shutil.which("cargo"):
        say("Rust (cargo) belum terpasang, jadi worker Rust tidak bisa dibangun.")
        return False
    if not timed("Membangun worker Rust (pertama kali sekitar 3 menit)", lambda: rust_worker.build(wait=True)):
        say("  Build worker Rust gagal. Dokumen besar, PDF, dan OCR belum bisa dipakai sampai ini beres:")
        show_error(rust_worker.last_error())
        return False
    return True


def explain_missing_tools() -> None:
    """What is missing to build Rust here, and the commands that install it."""
    found = [toolchain.check_rust(), toolchain.check_linker(), toolchain.check_build_space()]
    say("Inti harness SquidWings ditulis dalam Rust sejak migrasi, jadi Rust wajib ada untuk menjalankannya.")
    say(toolchain.report(found))
    say("Setelah terpasang, buka terminal baru (supaya PATH ikut) lalu jalankan launcher ini lagi.")


def build_core() -> bool:
    """The Rust core of the harness, required: True when a current one is there."""
    from brain.utils import rust_core

    if not rust_core.stale():
        return True
    if not shutil.which("cargo"):
        explain_missing_tools()
        return False
    if timed("Membangun inti Rust harness (pertama kali sekitar 1 menit)", lambda: rust_core.build(wait=True)):
        return True
    say("  Build inti Rust gagal; SquidWings tidak bisa jalan tanpanya. Pesan dari cargo:")
    show_error(rust_core.last_error())
    lacking = toolchain.missing_required([toolchain.check_rust(), toolchain.check_linker(),
                                          toolchain.check_build_space()])
    if lacking:
        say(toolchain.report(lacking))
    else:
        say("  Kirim pesan di atas ke pengembang, atau coba lagi setelah internet stabil (cargo mengunduh crate).")
    return False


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
    if not build_core():
        return NO_CORE
    if mode == "gateway":
        build_gateway()
    build_worker()
    return 0


def build_all() -> int:
    """Every part now, the core first: setup.py's last step. 1 when the core could not be built."""
    if not build_core():
        return 1
    build_worker()
    build_gateway()
    return 0


def parts() -> list[tuple[str, str, bool]]:
    """(part, its state in words, whether the app can use it) for what is compiled."""
    from brain.utils import rust_core, rust_worker

    def state(path: Path, stale: bool) -> str:
        if not path.exists():
            return "belum dibangun"
        return "perlu dibangun ulang (sumbernya lebih baru)" if stale else "terbaru"

    core_stale, worker_stale = rust_core.stale(), rust_worker.stale()
    return [
        ("Inti Rust harness", state(rust_core.library_path(), core_stale), not core_stale),
        ("Worker Rust", state(rust_worker.binary_path(), worker_stale), not worker_stale),
        ("Gateway Go", state(GATEWAY, not gateway_current()), gateway_current()),
    ]


def check() -> int:
    """The machine's tools and the compiled parts; 1 when something required is missing."""
    found = toolchain.checks()
    say("Alat:")
    say(toolchain.report(found))
    say("\nBagian yang dikompilasi (dibangun otomatis oleh launcher):")
    for name, words, ready in parts():
        say(f"  [{'OK' if ready else '..':5}] {name}: {words}")
    say(f"\nCheckout developer: {'ya, tidak mengambil dari GitHub' if is_dev() else 'tidak, mengikuti GitHub'}")
    launcher = "windows.bat" if WINDOWS else "./linux.sh"
    say(f"Program untuk video, audio, dan render (ffmpeg, Node, HyperFrames): {launcher} tools")
    lacking = toolchain.missing_required(found)
    if lacking:
        say(f"\nYang wajib belum siap: {', '.join(c.name for c in lacking)}.")
        return 1
    say("\nSemua yang wajib sudah siap.")
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["dev"]:
        return 0 if is_dev() else 1
    if argv[:1] == ["check"]:
        return check()
    if argv[:1] == ["build"]:
        return build_all()
    if len(argv) >= 2 and argv[0] == "prepare" and argv[1] in ("gateway", "web", "chat"):
        return prepare(argv[1], argv[2:])
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
