"""Add-ons whose code is a program, not Python: addon.json says how to build it and what to run.

```json
"native": {"crate": "addons/<name>/rust", "binary": "addons/<name>/bin/<name>"},
"tools": {"group": {"name": ..., "label": ..., "keywords": ...},
          "list": [{"name": ..., "description": ..., "keywords": ..., "network": true, "read_only": true,
                    "timeout_s": 30, "confirm": false, "always": false,
                    "params": [{"name": ..., "type": "str", "description": ..., "required": false, "default": ...}]}]},
"background": {"run": ["tick"], "every_s": 600},
"commands": {"update": ["command", "update"]}
```

The program is built with cargo into ``binary`` when the add-on is installed (in a temporary target folder,
so the checkout stays small), and rebuilt in the background when its sources change; the old program
answers meanwhile. A tool call runs ``<binary> tool <name>`` with the arguments as JSON on stdin and reads
one JSON object back. A command runs its arguments and prints the ``lines`` it answers. The background job
runs its arguments every ``every_s`` seconds while the machine is online.

A tool marked ``confirm`` can change something real (an order on a trading account). It is always run first with
``"confirmed": false``; when that answer carries ``ask`` (the question for the user) and ``action`` (exactly what
would be done), nothing was done yet, and the action waits for the user's own yes in their next message
(``brain/security/taint.py``). Called again after that yes, the tool runs with ``"confirmed": true`` and
``"approved"`` set to the action. The model cannot pass either: they are not declared parameters, and the harness
sets them. A tool marked ``always`` is offered every turn while its add-on is on, instead of waiting in the toolbox.

Every run gets ``SQUIDWINGS_ADDON_DATA`` (the add-on's folder in the user data folder) and
``SQUIDWINGS_UTC_OFFSET`` (seconds east of UTC) on top of the app's environment. This module moves to Rust
with the tool registry.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

from brain.config import edition
from brain.utils.logger import get_logger

logger = get_logger(__name__)

ROOT = Path(__file__).resolve().parents[1]
BUILD_TIMEOUT_S = 1200.0
# A tool answers within its own limit (the OSINT engine: 1.75 s); this only catches a hung program.
TOOL_TIMEOUT_S = 30.0
COMMAND_TIMEOUT_S = 300.0
_build_locks: dict[str, threading.Lock] = {}
_started: set[str] = set()
_started_lock = threading.Lock()


class NativeError(RuntimeError):
    """The program is missing, failed to build, or gave no answer. The message says what to do."""


def spec(name: str) -> dict[str, Any] | None:
    found = edition.manifest(name).get("native")
    return found if isinstance(found, dict) and found.get("crate") and found.get("binary") else None


def _paths(name: str) -> tuple[Path, Path]:
    native = spec(name) or {}
    binary = ROOT / str(native.get("binary", ""))
    if os.name == "nt":
        binary = binary.with_suffix(".exe")
    return ROOT / str(native.get("crate", "")), binary


def binary(name: str) -> Path:
    return _paths(name)[1]


def _sources(crate: Path) -> list[Path]:
    return [crate / "Cargo.toml", crate / "Cargo.lock", *sorted((crate / "src").rglob("*.rs"))]


def stale(name: str) -> bool:
    crate, program = _paths(name)
    try:
        built = program.stat().st_mtime
    except OSError:
        return True
    return any(path.stat().st_mtime > built for path in _sources(crate) if path.exists())


def build(name: str) -> str:
    """Compile the add-on's program (release) into its ``binary`` path. Raises NativeError when it cannot."""
    if spec(name) is None:
        raise NativeError(f"add-on '{name}' tidak punya program (native di addon.json)")
    cargo = shutil.which("cargo")
    if not cargo:
        raise NativeError(f"Rust (cargo) belum terpasang. Pasang dari https://rustup.rs, "
                          f"lalu jalankan: python main.py addon install {name}")
    crate, program = _paths(name)
    lock = _build_locks.setdefault(name, threading.Lock())
    with lock, tempfile.TemporaryDirectory(prefix=f"squidwings-{name}-build-") as scratch:
        if not stale(name):
            return f"{program.name} sudah terbaru: {program}"
        env = {**os.environ, "CARGO_TARGET_DIR": scratch}
        command = [cargo, "build", "--release", "--locked", "--quiet"]
        try:
            done = subprocess.run([*command, "--offline"], cwd=crate, capture_output=True, text=True,
                                  timeout=BUILD_TIMEOUT_S, check=False, env=env)
            if done.returncode:   # crates not downloaded yet
                done = subprocess.run(command, cwd=crate, capture_output=True, text=True,
                                      timeout=BUILD_TIMEOUT_S, check=False, env=env)
        except subprocess.TimeoutExpired as exc:
            raise NativeError(f"build {name} lebih dari {BUILD_TIMEOUT_S / 60:.0f} menit; coba lagi") from exc
        if done.returncode:
            raise NativeError(f"build {name} gagal:\n{(done.stderr or done.stdout)[-1500:]}")
        program.parent.mkdir(parents=True, exist_ok=True)
        fresh = program.with_name(program.name + ".new")
        shutil.copy2(Path(scratch) / "release" / program.name, fresh)
        os.replace(fresh, program)
    return f"{program.name} dibangun: {program}"


def _rebuild_in_background(name: str) -> None:
    lock = _build_locks.setdefault(name, threading.Lock())
    if lock.locked():
        return

    def work() -> None:
        try:
            logger.info(f"[addon] {build(name)}")
        except NativeError as exc:
            logger.warning(f"[addon] {exc}")

    threading.Thread(target=work, name=f"build-{name}", daemon=True).start()


def ready(name: str) -> Path:
    """The program to run now. A missing one is built first; a stale one keeps answering while the new
    one builds in the background, so a call never waits for the compiler."""
    program = binary(name)
    if not program.exists():
        build(name)
    elif stale(name):
        _rebuild_in_background(name)
    return program


def data_dir(name: str) -> Path:
    from brain.config.paths import user_data_root

    return user_data_root() / "addons" / name


def _env(name: str) -> dict[str, str]:
    return {**os.environ, "SQUIDWINGS_ADDON_DATA": str(data_dir(name)),
            "SQUIDWINGS_UTC_OFFSET": str(time.localtime().tm_gmtoff)}


def run(name: str, args: list[str], stdin: str = "", timeout: float = TOOL_TIMEOUT_S) -> dict[str, Any]:
    """One run of the add-on's program; its JSON answer. Raises NativeError when there is none."""
    program = ready(name)
    try:
        done = subprocess.run([str(program), *args], input=stdin, capture_output=True, text=True,
                              encoding="utf-8", timeout=timeout, check=False, env=_env(name))
    except subprocess.TimeoutExpired as exc:
        raise NativeError(f"{program.name} tidak menjawab dalam {timeout:.0f} detik") from exc
    except OSError as exc:
        raise NativeError(f"{program.name} tidak bisa dijalankan: {exc}") from exc
    try:
        answer = json.loads(done.stdout)
    except ValueError as exc:
        raise NativeError(f"{program.name} berhenti tanpa jawaban (kode {done.returncode}): "
                          f"{done.stderr.strip()[-500:]}") from exc
    if not isinstance(answer, dict):
        raise NativeError(f"jawaban {program.name} bukan objek JSON")
    return answer


# ── tools ────────────────────────────────────────────────────────────


YES_NEXT = ("Nothing was done yet. Show the user this preview and ask exactly the question in 'ask', then stop and "
            "wait. Only the user's next message can approve it; if they say yes, call {tool} again with exactly the "
            "same arguments.")


def _with_yes(addon: str, tool_name: str, arguments: dict[str, Any], timeout: float, session: str) -> dict[str, Any]:
    """Run a ``confirm`` tool: its preview, and the real action only after the user's yes to that very action."""
    from brain.security import taint

    def once(confirmed: bool, approved: str = "") -> dict[str, Any]:
        sent = {**arguments, "confirmed": confirmed, "approved": approved}
        return run(addon, ["tool", tool_name], json.dumps(sent), timeout)

    preview = once(False)
    action = preview.get("action")
    if not (preview.get("ok") and preview.get("ask") and isinstance(action, str) and action.strip()):
        return preview                        # done already (a status, a stop) or refused with the reason
    key = f"{tool_name}: {action}"
    if taint.take_yes(session, key):
        logger.info(f"[addon] {tool_name}: the user approved {action!r}")
        return once(True, action)
    taint.wait_for_yes(session, key)
    return {**preview, "waiting_for_yes": True, "next": YES_NEXT.format(tool=tool_name)}


def _tool(addon: str, entry: dict[str, Any]) -> Any:
    """An async tool function with the declared parameters, so the catalog sees the real signature."""
    from brain.utils.workspace_context import get_active_session

    tool_name = str(entry["name"])
    timeout = float(entry.get("timeout_s") or TOOL_TIMEOUT_S)
    confirm = bool(entry.get("confirm"))

    async def call(**arguments: Any) -> dict[str, Any]:
        # Only the declared parameters reach the program: "confirmed" and "approved" come from the harness alone.
        declared = {str(p["name"]) for p in entry.get("params") or []}
        arguments = {k: v for k, v in arguments.items() if k in declared}
        try:
            if confirm:
                return await asyncio.to_thread(_with_yes, addon, tool_name, arguments, timeout, get_active_session())
            return await asyncio.to_thread(run, addon, ["tool", tool_name], json.dumps(arguments), timeout)
        except NativeError as exc:
            return {"ok": False, "error": str(exc)}

    params = [inspect.Parameter(str(p["name"]), inspect.Parameter.KEYWORD_ONLY,
                                default=p.get("default") if not p.get("required", True) else inspect.Parameter.empty)
              for p in entry.get("params") or []]
    call.__signature__ = inspect.Signature(params)  # type: ignore[attr-defined]
    call.__name__ = tool_name
    return call


def _entries(always: bool) -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
    """(add-on, its tools' group, tool entry) for every native add-on that is on, the ``always`` ones or the rest."""
    found = []
    for name in edition.names():
        tools = edition.manifest(name).get("tools")
        if spec(name) is None or not isinstance(tools, dict) or not edition.addon_enabled(name):
            continue
        for entry in tools.get("list") or []:
            if bool(entry.get("always")) == always:
                found.append((name, tools.get("group") or {}, entry))
    return found


def _params(entry: dict[str, Any]) -> list[Any]:
    from tools.toolbox.catalog import param

    return [param(str(p["name"]), str(p.get("type", "str")), str(p.get("description", "")),
                  required=bool(p.get("required", True)), default=p.get("default"),
                  enum=[str(v) for v in p["enum"]] if p.get("enum") else None)
            for p in entry.get("params") or []]


def register_tools() -> list[str]:
    """Put the tools of every native add-on that is on into the toolbox catalog. Returns their names."""
    from tools.toolbox.catalog import CATALOG, GROUPS, group
    from tools.toolbox.catalog import spec as catalog_spec

    added: list[str] = []
    for name, family, entry in _entries(always=False):
        if family.get("name") not in GROUPS:
            group(str(family.get("name", name)), str(family.get("label", "")), str(family.get("keywords", "")))
        if entry.get("name") in CATALOG:
            continue
        catalog_spec(str(entry["name"]), str(entry.get("description", "")), str(family.get("name", name)),
                     _params(entry), keywords=str(entry.get("keywords", "")), network=bool(entry.get("network")),
                     read_only=bool(entry.get("read_only", True)))(_tool(name, entry))
        added.append(str(entry["name"]))
    return added


def always_tools() -> list[tuple[Any, Any, bool]]:
    """(schema, function, read only) of the ``always`` tools, for the main registry: offered every turn."""
    from tools.registry.tool_schema import ToolSchema

    return [(ToolSchema(name=str(entry["name"]), description=str(entry.get("description", "")), parameters=_params(entry)),
             _tool(name, entry), bool(entry.get("read_only", True)))
            for name, _family, entry in _entries(always=True)]


# ── commands and the background job ──────────────────────────────────


def commands(name: str) -> dict[str, list[str]]:
    found = edition.manifest(name).get("commands") if spec(name) else None
    if not isinstance(found, dict):
        return {}
    return {str(k): [str(a) for a in v] for k, v in found.items() if isinstance(v, list)}


def run_command(name: str, command: str) -> tuple[bool, list[str]]:
    """``python main.py addon <command> <name>``: the program's ``{"ok", "lines"}``. Never raises."""
    args = commands(name).get(command)
    if args is None:
        known = ", ".join(sorted(commands(name))) or "tidak ada"
        return False, [f"add-on '{name}' tidak punya perintah '{command}' (yang ada: {known})"]
    if not edition.addon_enabled(name):
        return False, [f"add-on '{name}' belum aktif: python main.py addon install {name}"]
    try:
        answer = run(name, args, timeout=COMMAND_TIMEOUT_S)
    except NativeError as exc:
        return False, [str(exc)]
    lines = answer.get("lines") or ([answer["error"]] if "error" in answer else [])
    return bool(answer.get("ok", "error" not in answer)), [str(line) for line in lines]


def start_background(name: str) -> bool:
    """Run the add-on's ``background`` arguments every ``every_s`` seconds while online, in a daemon thread
    started once per process. False when there is none, under tests, or when already started."""
    import sys

    job = edition.manifest(name).get("background") if spec(name) else None
    if not isinstance(job, dict) or not isinstance(job.get("run"), list):
        return False
    if "pytest" in sys.modules or os.getenv("PYTEST_CURRENT_TEST"):
        return False
    with _started_lock:
        if name in _started:
            return False
        _started.add(name)
    args = [str(a) for a in job["run"]]
    every = max(60.0, float(job.get("every_s", 600)))

    def worker() -> None:
        from brain.utils import online

        while True:
            try:
                if online.is_online():
                    answer = run(name, args, timeout=COMMAND_TIMEOUT_S)
                    for line in answer.get("lines") or []:
                        log = logger.info if answer.get("ok", True) else logger.warning
                        log(f"[{name}] {line}")
            except Exception as exc:  # noqa: BLE001 - a background job must never stop the app
                logger.warning(f"[{name}] tugas latar gagal: {type(exc).__name__}: {exc}")
            time.sleep(every)

    threading.Thread(target=worker, name=f"{name}-background", daemon=True).start()
    return True


__all__ = ["NativeError", "binary", "build", "commands", "data_dir", "ready", "register_tools", "run",
           "run_command", "spec", "stale", "start_background"]
