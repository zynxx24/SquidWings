"""A compiled helper Python starts as a child process for heavy work: the Go worker and the Rust worker.

The binary reads one JSON request per line on stdin and answers on stdout, so it has no port and
nothing on the network can reach it. It exits when Python does (its stdin closes), so the app is
still one run.

When the binary is missing or older than its sources (after an update), it is built in the
background with the local toolchain; until then, and on any machine without that toolchain, the
Python code answers as before and the log says why once.
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain.utils import platform_compat
from brain.utils.logger import get_logger

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[2]
CALL_TIMEOUT_S = 60.0
BUILD_TIMEOUT_S = 600.0
MAX_RESTARTS = 3            # crashes within RESTART_WINDOW_S before the worker is left off
RESTART_WINDOW_S = 60.0
REST_AFTER_CRASHES_S = 600.0
PIPE_BUFFER = 1 << 16


class WorkerError(RuntimeError):
    """The worker could not answer this call. The caller runs the Python code instead."""


class WorkerRefusedError(WorkerError):
    """The worker answered, and the answer is that the request cannot be done (a file that is not a table,
    a column that is not there): the message says why, and running the worker again will not change it."""


@dataclass(frozen=True)
class Spec:
    """What differs between the Go and the Rust worker."""

    label: str                          # "Go", "Rust": for the log
    env: str                            # the on/off switch
    protocol: int
    folder: Path                        # where the build runs
    binary: Path
    toolchain: str                      # the program that builds it
    build_args: tuple[str, ...]
    sources: Callable[[], Iterable[Path]]
    install_hint: str
    # Build in a temporary folder named by this variable (CARGO_TARGET_DIR), copy `built` from it to
    # `binary`, then delete it: a user keeps a 5 MB program instead of a 200 MB build folder.
    scratch_env: str = ""
    built: str = ""
    # A program a developer already built from these sources (``cargo build --release``): copied in
    # place of a build of its own when it is newer than every source.
    prebuilt: Path | None = None
    # Extra environment for the worker process (where the CUDA libraries are, on an NVIDIA machine).
    run_env: Callable[[], dict[str, str]] | None = None
    # Extra environment for the build (PYO3_PYTHON for the in-process Rust core).
    build_env: Callable[[], dict[str, str]] | None = None


class NativeWorker:
    def __init__(self, spec: Spec) -> None:
        self.spec = spec
        # Start, stop, build state. Re-entrant: call() holds it while _start() asks for a build of a
        # stale binary; a plain Lock deadlocked there and every call after an update hung.
        self._lock = threading.RLock()
        self._write = threading.Lock()         # one request line at a time
        self._proc: subprocess.Popen[bytes] | None = None
        self._pending: dict[int, tuple[threading.Event, list[dict[str, Any]]]] = {}
        self._ids = itertools.count(1)
        self._crashes: list[float] = []
        self._resting_until = 0.0
        self._building = False
        self._said: set[str] = set()
        # Why the last build failed (the end of cargo's or go's message), for the launcher to show.
        self.last_error = ""

    @property
    def tag(self) -> str:
        return self.spec.label.lower()

    def enabled(self) -> bool:
        return os.getenv(self.spec.env, "on").strip().lower() not in {"0", "off", "false", "no"}

    def stale(self) -> bool:
        """True when the binary is missing or older than any of its sources."""
        return not self._current(self.spec.binary)

    def _current(self, binary: Path) -> bool:
        try:
            built = binary.stat().st_mtime
        except OSError:
            return False
        for path in self.spec.sources():
            try:
                if path.stat().st_mtime > built:
                    return False
            except OSError:
                continue
        return True

    def _build_lock(self) -> Path:
        return self.spec.binary.with_name(self.spec.binary.name + ".building")

    def _claim_build(self) -> bool:
        """One build at a time across processes (the web server and a terminal chat each have a worker):
        a lock file holding the builder's process id, taken over when that process is gone or the lock
        is older than a build may take."""
        lock = self._build_lock()
        lock.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(2):
            try:
                handle = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                if self._lock_held(lock):
                    return False
                lock.unlink(missing_ok=True)
                continue
            with os.fdopen(handle, "w") as out:
                out.write(str(os.getpid()))
            return True
        return False

    @staticmethod
    def _lock_held(lock: Path) -> bool:
        try:
            if time.time() - lock.stat().st_mtime >= BUILD_TIMEOUT_S:
                return False
            owner = int(lock.read_text().strip() or 0)
        except (OSError, ValueError):
            return True      # being written right now
        return owner <= 0 or platform_compat.process_alive(owner)

    def _wait_for_other_build(self) -> bool:
        """For a caller that asked to wait: the build already running (here or in another process) ends."""
        until = time.monotonic() + BUILD_TIMEOUT_S
        lock = self._build_lock()
        while time.monotonic() < until and (self._building or (lock.exists() and self._lock_held(lock))):
            time.sleep(0.5)
        return not self.stale()

    # ── why not, said once ─────────────────────────────────────────────
    def _note(self, reason: str) -> None:
        if reason not in self._said:
            self._said.add(reason)
            logger.info(f"[{self.tag}] worker {self.spec.label} tidak dipakai: {reason}; Python yang mengerjakan")

    # ── building ───────────────────────────────────────────────────────
    def build(self, wait: bool = False) -> bool:
        """Build the binary when it is missing or older than the sources. True when it is usable."""
        if not self.stale():
            return True
        tool = shutil.which(self.spec.toolchain)
        if tool is None:
            self._note(f"binary belum ada dan {self.spec.toolchain} belum terpasang ({self.spec.install_hint})")
            return False
        prebuilt = self.spec.prebuilt
        if prebuilt is not None and prebuilt != self.spec.binary and self._current(prebuilt):
            with self._lock:
                self._install(prebuilt)
            logger.info(f"[{self.tag}] worker {self.spec.label} memakai hasil build {prebuilt}")
            return True
        with self._lock:
            busy = self._building or not self._claim_build()
            if not busy:
                self._building = True
        if busy:
            return self._wait_for_other_build() if wait else False

        def run() -> bool:
            started = time.monotonic()
            old = self._proc
            scratch = Path(tempfile.mkdtemp(prefix=f"squidwings-{self.tag}-build-")) if self.spec.scratch_env else None
            env = _build_env()
            if self.spec.build_env is not None:
                env.update(self.spec.build_env())
            if scratch is not None:
                env[self.spec.scratch_env] = str(scratch)
            try:
                # Lowest priority and half the cores: the first build after an update (about a minute)
                # must not make the computer feel slow while someone is using it.
                done = subprocess.run(
                    [tool, *self.spec.build_args], cwd=self.spec.folder, capture_output=True, text=True,
                    timeout=BUILD_TIMEOUT_S, check=False, env=env,
                    **platform_compat.low_priority_kwargs(19),
                )
                if done.returncode == 0 and scratch is not None:
                    self._install(scratch / self.spec.built)
            except (OSError, subprocess.SubprocessError) as exc:
                self.last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(f"[{self.tag}] build gagal: {self.last_error}")
                return False
            finally:
                if scratch is not None:
                    shutil.rmtree(scratch, ignore_errors=True)
                self._build_lock().unlink(missing_ok=True)
                with self._lock:
                    self._building = False
            if done.returncode != 0:
                self.last_error = (done.stderr or done.stdout).strip()[-1500:]
                logger.warning(f"[{self.tag}] build gagal: {self.last_error[-800:]}")
                return False
            self.last_error = ""
            if self.stale():      # a no-op build leaves the old file: mark it current
                self.spec.binary.touch()
            logger.info(f"[{self.tag}] worker {self.spec.label} dibangun dalam {time.monotonic() - started:.1f} detik")
            self._retire(old)   # the worker on the old binary goes; the next call starts the new one
            return True

        if wait:
            return run()
        threading.Thread(target=run, name=f"{self.tag}-build", daemon=True).start()
        return False

    def _install(self, built: Path) -> None:
        """Put the freshly built program in place in one step (a half-copied file is never started)."""
        target = self.spec.binary
        target.parent.mkdir(parents=True, exist_ok=True)
        fresh = target.with_name(target.name + ".new")
        shutil.copy2(built, fresh)
        self.stop()               # Windows cannot replace a program that is running
        os.replace(fresh, target)

    # ── the process ────────────────────────────────────────────────────
    def _start(self) -> subprocess.Popen[bytes] | None:
        if self._proc is not None and self._proc.poll() is None:
            return self._proc
        if time.monotonic() < self._resting_until:
            return None
        if self.stale() and not self.build():
            self._note("binary sedang dibangun atau belum ada")
            return None
        try:
            proc = subprocess.Popen(
                [str(self.spec.binary), "worker"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                # Buffered: unbuffered, each answer line was read a byte at a time (7 MB: 1.7 s, now 35 ms).
                # Every request is flushed, so nothing waits in the buffer.
                stderr=None, cwd=ROOT, bufsize=PIPE_BUFFER, env=self._run_env(),
                # Below what the person is doing: a page being read must not make the desktop stutter.
                **platform_compat.low_priority_kwargs(),
            )
        except OSError as exc:
            self._note(f"tidak bisa dijalankan ({type(exc).__name__}: {exc})")
            return None
        self._proc = proc
        threading.Thread(target=self._read, args=(proc,), name=f"{self.tag}-worker-read", daemon=True).start()
        return proc

    def _run_env(self) -> dict[str, str] | None:
        extra = self.spec.run_env() if self.spec.run_env is not None else {}
        return {**os.environ, **extra} if extra else None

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
            slot.append({"ok": False, "error": f"worker {self.spec.label} berhenti", "ended": True})
            event.set()
        self._pending.clear()
        if proc.wait() not in (0, None):
            now = time.monotonic()
            self._crashes = [t for t in self._crashes if now - t < RESTART_WINDOW_S] + [now]
            if len(self._crashes) >= MAX_RESTARTS:
                self._resting_until = now + REST_AFTER_CRASHES_S
                logger.warning(f"[{self.tag}] worker {self.spec.label} berhenti {len(self._crashes)} kali dalam semenit; "
                               f"istirahat {int(REST_AFTER_CRASHES_S // 60)} menit, Python yang mengerjakan")

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        self._close(proc)

    def _retire(self, old: subprocess.Popen[bytes] | None) -> None:
        """Stop the worker that ran the previous binary. One a caller started from the new binary while the
        build was ending keeps running: stopping it cut its handshake short."""
        with self._lock:
            if old is None or self._proc is not old:
                return
            self._proc = None
        self._close(old)

    @staticmethod
    def _close(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is not None and proc.poll() is None:
            try:
                assert proc.stdin is not None
                proc.stdin.close()
                proc.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                proc.kill()

    def call(self, op: str, args: dict[str, Any], timeout: float = CALL_TIMEOUT_S) -> dict[str, Any]:
        """One request. Raises WorkerError when the worker cannot answer it."""
        if not self.enabled():
            raise WorkerError(f"dimatikan ({self.spec.env}=off)")
        with self._lock:
            proc = self._start()
            fresh = proc is not None and not getattr(proc, "_sq_checked", False)
        if proc is None:
            raise WorkerError("belum tersedia")
        if fresh:
            hello = self._send(proc, "hello", {}, 10.0)
            if hello.get("ended"):
                # It ended before answering (stopped, crashed): the next call starts it again.
                raise WorkerError(str(hello.get("error") or "berhenti"))
            if (hello.get("result") or {}).get("protocol") != self.spec.protocol:
                self._resting_until = time.monotonic() + REST_AFTER_CRASHES_S
                self.stop()
                self._note("versi binary tidak cocok dengan kode Python; bangun ulang dengan ./linux.sh")
                raise WorkerError("versi tidak cocok")
            proc._sq_checked = True  # type: ignore[attr-defined]
        answer = self._send(proc, op, args, timeout)
        if not answer.get("ok"):
            error = str(answer.get("error") or "gagal")
            raise WorkerError(error) if answer.get("ended") else WorkerRefusedError(error)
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
            raise WorkerError(f"tidak bisa mengirim ke worker ({type(exc).__name__})") from None
        if not event.wait(timeout):
            self._pending.pop(request_id, None)
            raise WorkerError(f"{op} lebih dari {timeout:.0f} detik")
        return slot[0] if slot else {"ok": False, "error": "tanpa jawaban", "ended": True}


def _build_env() -> dict[str, str]:
    """Half the cores, so a build behind a running app leaves the computer usable; a CARGO_BUILD_JOBS
    already set (setup.py sets every core, the person is waiting for it) is kept."""
    jobs = os.environ.get("CARGO_BUILD_JOBS") or str(max(1, (os.cpu_count() or 2) // 2))
    return {**os.environ, "CARGO_BUILD_JOBS": jobs, "GOMAXPROCS": jobs}


def executable(path: Path) -> Path:
    return path.with_suffix(".exe") if sys.platform == "win32" else path
