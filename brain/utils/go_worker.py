"""The heavy tools in Go: one worker process started by Python itself (docs/GO_MIGRATION.md).

``go/bin/squidwings worker`` reads one JSON request per line on stdin and answers on stdout, so
it has no port and nothing on the network can reach it. It exits when Python does (its stdin
closes), so the app is still one run: ``./linux.sh`` or ``main.py`` starts everything.

What it does today, measured against the Python code it replaces:

* ``search``  file_search over a workspace, files read in parallel;
* ``extract`` an HTML page to readable Markdown (web_reader.extract_page).

When the binary is missing or older than the Go sources (after an update), it is built in the
background with the local Go toolchain; until then, and on any machine without Go, the Python
code answers as before and the log says why once. ``SQUIDWINGS_GO_WORKER=off`` keeps it off.
"""

from __future__ import annotations

import atexit
import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from brain.utils.logger import get_logger

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
GO_DIR = ROOT / "go"
PROTOCOL = 1
CALL_TIMEOUT_S = 60.0
BUILD_TIMEOUT_S = 600.0
MAX_RESTARTS = 3            # crashes within RESTART_WINDOW_S before the worker is left off
RESTART_WINDOW_S = 60.0
REST_AFTER_CRASHES_S = 600.0


class GoWorkerError(RuntimeError):
    """The worker could not answer this call. The caller runs the Python code instead."""


def enabled() -> bool:
    return os.getenv("SQUIDWINGS_GO_WORKER", "on").strip().lower() not in {"0", "off", "false", "no"}


def binary_path() -> Path:
    return GO_DIR / "bin" / ("squidwings.exe" if sys.platform == "win32" else "squidwings")


def _newest_source() -> float:
    newest = 0.0
    for path in [GO_DIR / "go.mod", GO_DIR / "go.sum", *GO_DIR.rglob("*.go")]:
        try:
            newest = max(newest, path.stat().st_mtime)
        except OSError:
            continue
    return newest


def _stale() -> bool:
    try:
        return binary_path().stat().st_mtime < _newest_source()
    except OSError:
        return True


class _Worker:
    def __init__(self) -> None:
        self._lock = threading.Lock()          # start, stop, build state
        self._write = threading.Lock()         # one request line at a time
        self._proc: subprocess.Popen[bytes] | None = None
        self._pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._ids = itertools.count(1)
        self._crashes: list[float] = []
        self._resting_until = 0.0
        self._building = False
        self._said: set[str] = set()

    # ── why not, said once ─────────────────────────────────────────────
    def _note(self, reason: str) -> None:
        if reason not in self._said:
            self._said.add(reason)
            logger.info(f"[go] worker Go tidak dipakai: {reason}; Python yang mengerjakan")

    # ── building ───────────────────────────────────────────────────────
    def build(self, wait: bool = False) -> bool:
        """Build go/bin/squidwings when it is missing or older than the sources. True when it is usable."""
        if not _stale():
            return True
        go = shutil.which("go")
        if go is None:
            self._note("binary belum ada dan Go belum terpasang (https://go.dev/dl)")
            return False
        with self._lock:
            if self._building:
                return False
            self._building = True

        def run() -> bool:
            started = time.monotonic()
            try:
                done = subprocess.run(
                    [go, "build", "-trimpath", "-o", str(binary_path()), "./cmd/squidwings"],
                    cwd=GO_DIR, capture_output=True, text=True, timeout=BUILD_TIMEOUT_S, check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                logger.warning(f"[go] build gagal: {type(exc).__name__}: {exc}")
                return False
            finally:
                with self._lock:
                    self._building = False
            if done.returncode != 0:
                logger.warning(f"[go] build gagal: {(done.stderr or done.stdout).strip()[-800:]}")
                return False
            logger.info(f"[go] worker Go dibangun dalam {time.monotonic() - started:.1f} detik")
            self.stop()   # an older worker still running is replaced on the next call
            return True

        if wait:
            return run()
        threading.Thread(target=run, name="go-build", daemon=True).start()
        return False

    # ── the process ────────────────────────────────────────────────────
    def _start(self) -> subprocess.Popen[bytes] | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if time.monotonic() < self._resting_until:
            return None
        if _stale():
            self.build()
            self._note("binary sedang dibangun atau belum ada")
            return None
        try:
            proc = subprocess.Popen(
                [str(binary_path()), "worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=None, cwd=ROOT, bufsize=0,
            )
        except OSError as exc:
            self._note(f"tidak bisa dijalankan ({type(exc).__name__}: {exc})")
            return None
        self._proc = proc
        threading.Thread(target=self._read, args=(proc,), name="go-worker-read", daemon=True).start()
        return proc

    def _read(self, proc: subprocess.Popen[bytes]) -> None:
        assert proc.stdout is not None
        for raw in proc.stdout:
            try:
                answer = json.loads(raw)
            except ValueError:
                continue
            waiter = self._pending.pop(int(answer.get("id", -1)), None)
            if waiter is not None:
                waiter[1].append(answer)
                waiter[0].set()
        # The worker ended: wake everyone still waiting.
        with self._lock:
            if self._proc is proc:
                self._proc = None
        for event, slot in list(self._pending.values()):
            slot.append({"ok": False, "error": "worker Go berhenti"})
            event.set()
        self._pending.clear()
        if proc.wait() not in (0, None):
            now = time.monotonic()
            self._crashes = [t for t in self._crashes if now - t < RESTART_WINDOW_S] + [now]
            if len(self._crashes) >= MAX_RESTARTS:
                self._resting_until = now + REST_AFTER_CRASHES_S
                logger.warning(f"[go] worker Go berhenti {len(self._crashes)} kali dalam semenit; "
                               f"istirahat {int(REST_AFTER_CRASHES_S // 60)} menit, Python yang mengerjakan")

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            try:
                assert proc.stdin is not None
                proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()

    def call(self, op: str, args: dict[str, Any], timeout: float = CALL_TIMEOUT_S) -> dict[str, Any]:
        """One request. Raises GoWorkerError when the worker cannot answer it."""
        if not enabled():
            raise GoWorkerError("dimatikan (SQUIDWINGS_GO_WORKER=off)")
        with self._lock:
            proc = self._start()
            fresh = proc is not None and not getattr(proc, "_sq_checked", False)
        if proc is None:
            raise GoWorkerError("belum tersedia")
        if fresh:
            hello = self._send(proc, "hello", {}, 10.0)
            if (hello.get("result") or {}).get("protocol") != PROTOCOL:
                self._resting_until = time.monotonic() + REST_AFTER_CRASHES_S
                self.stop()
                self._note("versi binary tidak cocok dengan kode Python; bangun ulang dengan ./linux.sh go")
                raise GoWorkerError("versi tidak cocok")
            proc._sq_checked = True  # type: ignore[attr-defined]
        answer = self._send(proc, op, args, timeout)
        if not answer.get("ok"):
            raise GoWorkerError(str(answer.get("error") or "gagal"))
        result = answer.get("result")
        return result if isinstance(result, dict) else {}

    def _send(self, proc: subprocess.Popen[bytes], op: str, args: dict[str, Any], timeout: float) -> dict[str, Any]:
        request_id = next(self._ids)
        event: threading.Event = threading.Event()
        slot: list[dict[str, Any]] = []
        self._pending[request_id] = (event, slot)
        line = json.dumps({"id": request_id, "op": op, "args": args}, ensure_ascii=False).encode("utf-8") + b"\n"
        try:
            with self._write:
                assert proc.stdin is not None
                proc.stdin.write(line)
                proc.stdin.flush()
        except (OSError, ValueError) as exc:
            self._pending.pop(request_id, None)
            raise GoWorkerError(f"tidak bisa mengirim ke worker ({type(exc).__name__})") from None
        if not event.wait(timeout):
            self._pending.pop(request_id, None)
            raise GoWorkerError(f"{op} lebih dari {timeout:.0f} detik")
        return slot[0] if slot else {"ok": False, "error": "tanpa jawaban"}


_worker = _Worker()
atexit.register(_worker.stop)


def warm() -> None:
    """Build the binary in the background if it is missing or stale (called at start)."""
    if enabled():
        _worker.build()


def build(wait: bool = True) -> bool:
    return _worker.build(wait=wait)


def search(args: dict[str, Any]) -> dict[str, Any] | None:
    """file_search in Go. None: the Python search should answer (not available, or a regex only
    Python's engine reads the same way)."""
    try:
        return _worker.call("search", args)
    except GoWorkerError as exc:
        logger.debug(f"[go] search lewat Python: {exc}")
        return None


def extract(html: str) -> dict[str, Any] | None:
    """An HTML page as readable Markdown. None: the Python extractor should answer."""
    try:
        return _worker.call("extract", {"html": html})
    except GoWorkerError as exc:
        logger.debug(f"[go] extract lewat Python: {exc}")
        return None


def stop() -> None:
    _worker.stop()
