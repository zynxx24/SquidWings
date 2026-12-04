"""The OSINT engine (``osint``, Rust, addons/osint/rust): build it, run it, keep its site database current.

``python main.py addon install osint`` builds it into addons/osint/bin. The build runs in a temporary
folder, because the shared Rust core inside it makes a large one, and only the 3 MB program is kept.
A program older than its sources (after an update) is rebuilt on the next search.

Maigret's site database follows upstream like the GitHub skills (skills/sources.py), with the same
switches: checked as often as the skills (``SKILL_SOURCES_UPDATE_HOURS``, 0 = never) while online, used at once,
or held for ``python main.py addon approve osint`` when ``SKILL_SOURCES_AUTO_APPROVE=0``. The engine does
the update (update.rs); this module only schedules it. Updates live in the user data folder; the copy in
addons/osint/data stays as the fallback.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from brain.utils.logger import get_logger

logger = get_logger(__name__)

ADDON = Path(__file__).resolve().parent
CRATE = ADDON / "rust"
BIN_DIR = ADDON / "bin"
BINARY = BIN_DIR / ("osint.exe" if os.name == "nt" else "osint")
DATABASE = ADDON / "data" / "maigret_sites.json.gz"
BUILD_TIMEOUT_S = 1200.0
# How often the background thread asks the engine whether a check is due (the engine keeps the schedule).
CHECK_EVERY_S = 600.0
_build_lock = threading.Lock()
_started = threading.Lock()
_started_once = False


class OsintError(RuntimeError):
    """The engine is missing, failed, or refused the input. The message says what to do."""


def _sources() -> list[Path]:
    return [CRATE / "Cargo.toml", CRATE / "Cargo.lock", *sorted((CRATE / "src").glob("*.rs"))]


def data_dir() -> Path:
    """Where updates of the site database are kept (outside the checkout)."""
    from brain.config.paths import user_data_root

    custom = os.getenv("SQUIDWINGS_OSINT_DIR", "").strip()
    return Path(custom) if custom else user_data_root() / "addons" / "osint"


def stale() -> bool:
    try:
        built = BINARY.stat().st_mtime
    except OSError:
        return True
    return any(path.stat().st_mtime > built for path in _sources() if path.exists())


def build() -> str:
    """Compile the engine (release) and put it in addons/osint/bin. Raises OsintError when it cannot."""
    cargo = shutil.which("cargo")
    if not cargo:
        raise OsintError("Rust (cargo) belum terpasang. Pasang dari https://rustup.rs, "
                         "lalu jalankan: python main.py addon install osint")
    with _build_lock, tempfile.TemporaryDirectory(prefix="squidwings-osint-build-") as scratch:
        if not stale():
            return f"osint sudah terbaru: {BINARY}"
        env = {**os.environ, "CARGO_TARGET_DIR": scratch}
        command = [cargo, "build", "--release", "--locked", "--quiet"]
        try:
            done = subprocess.run([*command, "--offline"], cwd=CRATE, capture_output=True, text=True,
                                  timeout=BUILD_TIMEOUT_S, check=False, env=env)
            if done.returncode:   # crates not downloaded yet
                done = subprocess.run(command, cwd=CRATE, capture_output=True, text=True,
                                      timeout=BUILD_TIMEOUT_S, check=False, env=env)
        except subprocess.TimeoutExpired as exc:
            raise OsintError(f"Build osint lebih dari {BUILD_TIMEOUT_S / 60:.0f} menit; coba lagi") from exc
        if done.returncode:
            raise OsintError(f"Build osint gagal:\n{(done.stderr or done.stdout)[-1500:]}")
        BIN_DIR.mkdir(exist_ok=True)
        fresh = BINARY.with_name(BINARY.name + ".new")
        shutil.copy2(Path(scratch) / "release" / BINARY.name, fresh)
        os.replace(fresh, BINARY)
    return f"osint dibangun: {BINARY}"


def install() -> str:
    """addon.json's post_install."""
    return build()


def run(args: list[str], timeout: float) -> dict[str, Any]:
    """One run of the engine; its JSON answer. Raises OsintError with the engine's own reason."""
    if stale():
        build()
    try:
        done = subprocess.run([str(BINARY), *args], capture_output=True, text=True, encoding="utf-8",
                              timeout=timeout, check=False)
    except subprocess.TimeoutExpired as exc:
        raise OsintError(f"pencarian lebih dari {timeout:.0f} detik; kecilkan jumlah situs (top)") from exc
    except OSError as exc:
        raise OsintError(f"mesin osint tidak bisa dijalankan: {exc}") from exc
    try:
        answer = json.loads(done.stdout)
    except ValueError as exc:
        raise OsintError(f"mesin osint berhenti tanpa jawaban (kode {done.returncode}): "
                         f"{done.stderr.strip()[-500:]}") from exc
    if not isinstance(answer, dict):
        raise OsintError("jawaban mesin osint bukan objek JSON")
    if "error" in answer:
        raise OsintError(str(answer["error"]))
    return answer


def username(name: str, top: int = 500, tags: str = "", timeout_s: int = 10) -> dict[str, Any]:
    args = ["username", "--top", str(top), "--timeout", str(timeout_s), "--db", str(DATABASE), "--data-dir", str(data_dir())]
    if tags.strip():
        args += ["--tags", tags]
    args += ["--", name]
    # Every site gets timeout_s; 48 at a time, so the slowest case is about top / 48 rounds.
    return run(args, timeout=60 + timeout_s * (top // 48 + 2))


def ahmia(query: str, limit: int = 20, base: str = "") -> dict[str, Any]:
    args = ["ahmia", "--limit", str(limit)]
    if base:
        args += ["--base", base]
    args += ["--", query]
    return run(args, timeout=90)


# ── the site database follows upstream ───────────────────────────────


def update(force: bool = False, upstream: dict[str, str] | None = None) -> dict[str, Any]:
    """One scheduled check (``force``: now). Bases in ``upstream`` (git, raw) are for tests."""
    from brain.utils import online
    from skills import sources

    hours = online.every_hours("SKILL_SOURCES_UPDATE_HOURS")
    args = ["update", "--data-dir", str(data_dir()), "--db", str(DATABASE), "--every-hours", str(hours)]
    if not sources.auto_approve():
        args += ["--hold", "1"]
    if force:
        args += ["--force", "1"]
    for flag, base in (upstream or {}).items():
        args += [f"--{flag}", base]
    return run(args, timeout=300)


def approve() -> dict[str, Any]:
    return run(["approve", "--data-dir", str(data_dir())], timeout=60)


def status() -> dict[str, Any]:
    return run(["status", "--data-dir", str(data_dir()), "--db", str(DATABASE)], timeout=60)


def _when(at: Any) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(at))) if isinstance(at, (int, float)) else "-"


def _change_line(change: dict[str, Any]) -> str:
    return (f"{str(change.get('from', ''))[:12]} -> {str(change.get('to', ''))[:12]}: {change.get('sites')} situs, "
            f"+{change.get('added_count', 0)} -{change.get('removed_count', 0)} ~{change.get('changed_count', 0)}")


def _result_lines(answer: dict[str, Any]) -> list[str]:
    action = answer.get("action")
    change = answer.get("change") or {}
    if action in ("updated", "approved"):
        return [f"database situs diperbarui: {_change_line(change)}"]
    if action == "pending":
        return [f"update menunggu persetujuan: {_change_line(change) if change else str(answer.get('pending'))[:12]}",
                "setujui dengan: python main.py addon approve osint"]
    labels = {"current": "sudah terbaru", "not_due": "belum waktunya dicek", "off": "update otomatis dimatikan",
              "busy": "update lain sedang berjalan", "nothing": "tidak ada update yang menunggu"}
    return [f"{labels.get(str(action), str(action))} (commit {str(answer.get('commit', ''))[:12]})"]


# Commands for ``python main.py addon <command> osint`` (addon.json "commands"): each returns its lines.
def update_command() -> list[str]:
    return _result_lines(update(force=True))


def approve_command() -> list[str]:
    return _result_lines(approve())


def history_command() -> list[str]:
    state = status()
    lines = [f"dipakai: commit {str(state.get('commit', ''))[:12]} ({state.get('source')}), {state.get('sites')} situs, "
             f"dicek {_when(state.get('checked_at'))}"]
    if state.get("last_error"):
        lines.append(f"gagal terakhir: {_when(state['last_error'].get('at'))} {state['last_error'].get('reason')}")
    if state.get("pending"):
        lines.append(f"menunggu persetujuan: {_change_line(state['pending'])}")
    lines += [f"{_when(move.get('at'))}  {_change_line(move)}" for move in (state.get("history") or [])[-20:]]
    return lines


def start_background() -> bool:
    """Check upstream on schedule, in a daemon thread started once per process (addon.json "background").
    False under tests or when already started."""
    global _started_once
    if "pytest" in sys.modules or os.getenv("PYTEST_CURRENT_TEST"):
        return False
    with _started:
        if _started_once:
            return False
        _started_once = True

    def worker() -> None:
        from brain.utils import online

        while True:
            try:
                if online.is_online():
                    answer = update()
                    if answer.get("action") in ("updated", "pending"):
                        logger.info(f"[osint] {' '.join(_result_lines(answer))}")
            except OsintError as exc:
                logger.warning(f"[osint] update database situs gagal: {exc}")
            except Exception as exc:  # noqa: BLE001 - an update must never stop the app
                logger.warning(f"[osint] update database situs gagal: {type(exc).__name__}: {exc}")
            time.sleep(CHECK_EVERY_S)

    threading.Thread(target=worker, name="osint-update", daemon=True).start()
    return True
