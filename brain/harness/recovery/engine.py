"""The catalog, the matcher and the safe automatic actions (see the package docstring).

Loading the catalog and matching an error against its 600+ patterns are Rust (rust/core/src/recovery.rs, on the
ported regex engine): the same case, stretch and wait as the old Python matcher on 6,913 errors
(tests/eval_data/recovery_golden.json.gz). This file keeps what acts: retries, waits, folders, the journal."""

from __future__ import annotations

import asyncio
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.harness.guards import tool_failed
from brain.utils import rust_core
from brain.utils.logger import get_logger

logger = get_logger(__name__)

CASES_DIR = Path(__file__).resolve().parent / "cases"
ACTIONS = ("retry", "wait", "mkdir", "worker", "hint", "ask", "stop")
AUTOMATIC = frozenset({"retry", "wait", "mkdir", "worker"})
MAX_AUTO_TRIES = 2
MAX_WAIT_S = 30.0
BACKOFF_S = (1.0, 3.0)
JOURNAL_SIZE = 200
SHELL_TOOLS = frozenset({"execute_command", "run_command", "shell", "terminal_run"})


@dataclass(frozen=True)
class Case:
    id: str
    domain: str
    pattern: str            # the regular expression (IGNORECASE), matched in Rust
    example: str
    action: str
    fix: str
    safe: bool = False      # the failure guarantees nothing happened (refused, not reached): a retry cannot do it twice


@dataclass
class Diagnosis:
    case: Case
    matched: str
    retry_after: float = 0.0
    tries: int = 0          # how many times the harness re-ran the call for this case

    @property
    def automatic(self) -> bool:
        return self.case.action in AUTOMATIC


_lock = threading.Lock()
_catalog: list[Case] | None = None
_matcher: Any = None
_journal: deque[dict[str, Any]] = deque(maxlen=JOURNAL_SIZE)
_counts: dict[str, int] = {}


def _load() -> tuple[list[Case], Any]:
    matcher = rust_core.core().recovery.RecoveryCatalog(str(CASES_DIR))
    cases = [Case(id=i, domain=d, pattern=p, example=e, action=a, fix=f, safe=sf)
             for i, d, p, e, a, f, sf in matcher.cases()]
    return cases, matcher


def catalog() -> list[Case]:
    global _catalog, _matcher
    with _lock:
        if _catalog is None:
            _catalog, _matcher = _load()
        return _catalog


def signature(error: BaseException | str, tool: str = "", command: str = "") -> str:
    """The text a case is matched against: what ran, the error's type, its status and its words."""
    if isinstance(error, BaseException):
        status = next((getattr(error, a) for a in ("status_code", "status") if isinstance(getattr(error, a, None), int)), "")
        message = getattr(error, "message", None) or str(error)
        text = f"{type(error).__name__}: {status} {message}"
    else:
        text = str(error)
    head = " | ".join(x for x in (tool, command[:300]) if x)
    return f"{head} | {text}" if head else text


def diagnose(error: BaseException | str, tool: str = "", command: str = "", domains: tuple[str, ...] = ()) -> Diagnosis | None:
    """The case that fits best: the one whose pattern matches the longest stretch (more specific wins);
    on a tie the one listed first. None when no case knows this error."""
    cases = catalog()
    found = _matcher.diagnose(signature(error, tool, command), list(domains))
    if found is None:
        return None
    index, matched, wait = found
    return Diagnosis(case=cases[index], matched=matched, retry_after=wait)


def note_for_agent(diag: Diagnosis) -> str:
    """What the agent reads next to the error: the cause, the fix, and what the harness already did."""
    if diag.automatic:
        tail = (f" Harness sudah mengulang {diag.tries} kali dan masih gagal: jangan ulangi hal yang sama, cari jalan lain atau laporkan."
                if diag.tries else
                " Harness tidak mengulangnya sendiri (perintah shell, atau aksi yang bisa terjadi dua kali): ulangi sekali hanya bila aman.")
    else:
        tail = {
            "ask": " Ini hanya bisa diselesaikan pengguna: jelaskan singkat dan tanyakan, jangan diulang terus.",
            "stop": " Tidak bisa diperbaiki di giliran ini: laporkan apa adanya, jangan diulang.",
            "hint": " Perbaiki dengan langkah itu, lalu coba lagi sekali.",
        }[diag.case.action]
    return f"[pulih:{diag.case.id}] {diag.case.fix}{tail}"


def _remember(diag: Diagnosis, tool: str, outcome: str) -> None:
    with _lock:
        _counts[diag.case.id] = _counts.get(diag.case.id, 0) + 1
        _journal.append({"at": time.time(), "case": diag.case.id, "tool": tool, "action": diag.case.action, "outcome": outcome})


def journal() -> list[dict[str, Any]]:
    with _lock:
        return list(_journal)


def stats() -> dict[str, Any]:
    cases = catalog()
    by_domain: dict[str, int] = {}
    for case in cases:
        by_domain[case.domain] = by_domain.get(case.domain, 0) + 1
    with _lock:
        seen = dict(sorted(_counts.items(), key=lambda kv: -kv[1])[:30])
    return {"cases": len(cases), "domains": by_domain, "automatic": sum(c.action in AUTOMATIC for c in cases),
            "seen": seen, "recent": journal()[-20:]}


# ── automatic actions ──────────────────────────────────────────────────────────

def _may_rerun(diag: Diagnosis, tool: str, read_only: bool) -> bool:
    """Whether the harness may run this call again by itself. Never a shell command: it may have changed
    something before failing. A tool that changes things only when the failure says nothing happened
    (``safe``) or when the fix is the missing folder it needed."""
    if tool in SHELL_TOOLS or not diag.automatic:
        return False
    return read_only or diag.case.safe or diag.case.action == "mkdir"


def _missing_parent(arguments: dict[str, Any], workspace: str) -> Path | None:
    """The parent folder a write needs, when it lies inside the chat's workspace and does not exist yet."""
    if not workspace:
        return None
    root = Path(workspace).resolve()
    for key in ("path", "file_path", "destination", "dest", "target", "output", "output_path"):
        value = arguments.get(key)
        if not isinstance(value, str) or not value:
            continue
        parent = (Path(value) if Path(value).is_absolute() else root / value).resolve().parent
        if parent.exists() or not parent.is_relative_to(root):
            continue   # already there, or outside the workspace: not ours to create
        return parent
    return None


async def _apply(diag: Diagnosis, arguments: dict[str, Any], workspace: str, attempt: int) -> bool:
    """Do the case's action before the next attempt. False when it cannot be done here."""
    action = diag.case.action
    pause = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
    if action == "retry":
        await asyncio.sleep(pause)
        return True
    if action == "wait":
        await asyncio.sleep(diag.retry_after or pause)
        return True
    if action == "mkdir":
        parent = _missing_parent(arguments, workspace)
        if parent is None:
            return False
        parent.mkdir(parents=True, exist_ok=True)
        return True
    if action == "worker":
        from brain.utils import rust_worker

        rust_worker.stop()   # the next call starts a fresh worker (rebuilt when stale)
        return True
    return False


async def recover_tool_call(tool: str, arguments: dict[str, Any], failure: str, run: Callable[[], Awaitable[dict[str, Any]]],
                            *, read_only: bool, workspace: str = "") -> tuple[dict[str, Any] | None, Diagnosis | None]:
    """After a failed tool call: diagnose it; when the fix is automatic and safe, apply it and run the call
    again (at most MAX_AUTO_TRIES times). Returns (the new result when it worked, the diagnosis)."""
    command = str(arguments.get("command") or "")
    diag = await asyncio.to_thread(diagnose, failure, tool, command)   # 600+ patterns: off the event loop
    if diag is None:
        return None, None
    if not _may_rerun(diag, tool, read_only):
        _remember(diag, tool, "advised")
        return None, diag
    for attempt in range(MAX_AUTO_TRIES):
        if not await _apply(diag, arguments, workspace, attempt):
            break
        result = await run()
        diag.tries = attempt + 1
        again = tool_failed(result)
        if again is None:
            _remember(diag, tool, f"recovered after {attempt + 1}")
            logger.info(f"[recovery] {tool}: {diag.case.id} recovered ({diag.case.action})")
            result["recovered"] = f"[pulih:{diag.case.id}] Gagal sekali, lalu pulih otomatis ({diag.case.action})."
            return result, diag
        next_diag = await asyncio.to_thread(diagnose, again, tool, command)
        if next_diag is not None and next_diag.case.id != diag.case.id:
            next_diag.tries = diag.tries if next_diag.automatic else 0
            diag = next_diag   # a different problem now: explain that one instead
            break
        if next_diag is None:
            break
    _remember(diag, tool, "failed")
    return None, diag


@dataclass
class _Selftest:
    ok: int = 0
    wrong: list[tuple[str, str]] = field(default_factory=list)


def selftest() -> _Selftest:
    """Every case's example is recognised as that case (used by the tests and /api/recovery)."""
    out = _Selftest()
    for case in catalog():
        got = diagnose(case.example)
        if got is not None and got.case.id == case.id:
            out.ok += 1
        else:
            out.wrong.append((case.id, got.case.id if got else "-"))
    return out
