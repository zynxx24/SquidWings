"""A real shell per chat, shown in the web page, that the agent can type into.

The sandbox keeps ``execute_command`` from touching the system, so it can never run
``sudo``: there is no password inside it and no way to type one. Some work needs the
system (``apt install php-xml``, starting MySQL, ``php artisan serve`` on a port the user
opens in the browser). This module gives each chat one bash on this machine, in the chat's
folder, that both the user and the agent use:

* The user sees it in the Terminal panel and types into it, a sudo password included.
  The password is typed into the terminal, never into the chat, so the model never sees it
  (the shell turns echo off while it asks).
* The agent sends a command with ``terminal_run``. It appears in the panel as if typed, and
  the tool waits until the shell is back at its prompt, then returns the output.

The wrapping that stays when the sandbox is not used:

* Only a browser on this machine can open the panel; a tunnel or another computer cannot,
  unless ``WEB_TERMINAL_PUBLIC=true`` says otherwise.
* Commands that would wreck the machine (``rm -rf /``, ``mkfs``, ``dd`` onto a disk, a fork
  bomb, shutdown) are refused from the agent.
* Every agent command is written to the audit log.
* Secrets the server loaded (API keys, tokens, passwords in the environment) are not passed
  to the shell, so ``env`` cannot leak them into the chat.

A shell finishing a command is recognised by an invisible marker its prompt prints
(``ESC ] 777 ; sw-done ; <exit code> BEL``); xterm.js ignores it, the tool strips it.

The shell, its output buffer and the text rules live in the Rust core (rust/core/src/terminal.rs): one pty
for every system (ConPTY on Windows, so pywinpty is gone), read by a thread of its own. When a command asks
for a password, the saved sudo password is typed only when the program asking is the real sudo (Linux: a
root process named sudo in the terminal's foreground group), never into a look-alike prompt. Without a saved
password the user is asked where they are: the panel opens in the web page, and a chat that came from
Telegram gets a button that opens this chat's Terminal inside Telegram (brain/utils/telegram_webview.py).
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.utils import rust_core
from brain.utils.logger import get_logger
from brain.utils.platform_compat import IS_WINDOWS, kill_tree

logger = get_logger(__name__)

_MAX_TERMINALS = 8
_IDLE_SECONDS = 6 * 3600
_MAX_RESULT_CHARS = 900_000          # the whole output; only the model's own context window limits it
# Extra time a command gets once the shell asks for a password.
_PASSWORD_WAIT = 90.0
_DONE_RE = re.compile(rb"\x1b\]777;sw-done;(\d+)\x07")
# Once the owner was sent a button to the Terminal in Telegram: time to open it there and type.
_PASSWORD_WAIT_AWAY = 240.0
_SECRET_NAME_RE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|COOKIE|SESSION", re.IGNORECASE)


def _core() -> Any:
    return rust_core.core().terminal


_enabled = False


def enable(on: bool = True) -> None:
    """The web server turns this on; the CLI leaves it off (nobody could see the panel)."""
    global _enabled
    _enabled = on


def enabled() -> bool:
    return _enabled


def forbidden(command: str) -> str:
    """Why the agent may not run this, or "" when it may."""
    return str(_core().forbidden(command))


def clean(raw: bytes) -> str:
    """Terminal bytes as plain text: no colours, no cursor moves, no carriage-return redraws."""
    return str(_core().clean(raw))


def waiting_for_password(text: str) -> bool:
    """Whether the last line of terminal text is a password prompt."""
    return bool(_core().waiting_for_password(text))


def _shell_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not _SECRET_NAME_RE.search(k)}
    env.update(TERM="xterm-256color", COLORTERM="truecolor", SQUIDWINGS_TERMINAL="1")
    return env


@dataclass
class Terminal:
    key: str
    cwd: Path
    pid: int = 0
    at_prompt: bool = False
    agent_command: str = ""
    last_read: int = 0                  # where the agent's last look at the output ended
    last_used: float = field(default_factory=time.monotonic)
    _listeners: set[Callable[[bytes], None]] = field(default_factory=set)
    _done: asyncio.Future[int] | None = None
    _out: Any = None                    # rust_core terminal.Output: the kept output and the prompt's marker
    _shell: Any = None                  # rust_core terminal.Shell: the shell on its pty
    _rcfile: str = ""

    def __post_init__(self) -> None:
        self._out = _core().Output()

    @property
    def total(self) -> int:
        """Bytes ever read, so offsets survive the buffer trimming."""
        return int(self._out.total)

    @property
    def buffer(self) -> bytes:
        return bytes(self._out.screen())

    def start(self) -> None:
        self.cwd.mkdir(parents=True, exist_ok=True)
        core = _core()
        suffix, rc_text = (".ps1", core.RC_PS) if IS_WINDOWS else (".sh", core.RC)
        handle, self._rcfile = tempfile.mkstemp(prefix="squidwings-rc-", suffix=suffix)
        with os.fdopen(handle, "w", encoding="utf-8") as rc:
            rc.write(rc_text)
        if IS_WINDOWS:
            shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"
            argv = [shell, "-NoLogo", "-NoExit", "-ExecutionPolicy", "Bypass", "-File", self._rcfile]
        else:
            # The pty is the shell's controlling terminal in a session of its own (Rust does setsid), so
            # Ctrl+C, job control and sudo work.
            argv = ["bash", "--rcfile", self._rcfile, "-i"]
        try:
            self._shell = core.Shell(argv, str(self.cwd), list(_shell_env().items()), 30, 110)
        except OSError:
            with contextlib.suppress(OSError):
                os.unlink(self._rcfile)
            raise
        self.pid = int(self._shell.pid)
        loop = asyncio.get_running_loop()
        threading.Thread(target=self._pump, args=(loop, self._shell), name=f"terminal-{self.key}", daemon=True).start()

    def _pump(self, loop: asyncio.AbstractEventLoop, shell: Any) -> None:
        """Read the shell (a read waits, so a thread does it) and hand every read to the event loop."""
        while True:
            data = shell.read()
            try:
                if not data:
                    loop.call_soon_threadsafe(self._ended, shell)
                    return
                loop.call_soon_threadsafe(self._feed, data)
            except RuntimeError:     # the loop is gone: the server is shutting down
                return

    def _ended(self, shell: Any) -> None:
        if shell is self._shell:
            self.close()

    @property
    def alive(self) -> bool:
        return bool(self._shell is not None and self._shell.alive())

    def _feed(self, data: bytes) -> None:
        code = self._out.feed(data)
        if code is not None:
            self.at_prompt = True
            if self._done is not None and not self._done.done():
                self._done.set_result(code)
        for listener in list(self._listeners):
            try:
                listener(data)
            except Exception as exc:  # noqa: BLE001 - one broken browser tab must not stop the shell
                logger.debug(f"[terminal] listener failed: {exc}")
                self._listeners.discard(listener)

    def write(self, data: str) -> None:
        if self._shell is None:
            return
        if "\r" in data or "\n" in data:
            self.at_prompt = False
        self.last_used = time.monotonic()
        with contextlib.suppress(OSError):
            self._shell.write(data.encode("utf-8"))

    def resize(self, rows: int, cols: int) -> None:
        if self._shell is not None:
            with contextlib.suppress(OSError, OverflowError):
                self._shell.resize(max(5, min(rows, 1000)), max(20, min(cols, 1000)))

    def sudo_asking(self, tail: str) -> bool:
        """The program waiting for a password is the real sudo. Rust tells where it can (Linux); elsewhere only
        the prompt's words are there to go by."""
        known = self._shell.sudo_asking() if self._shell is not None else False
        return bool(known) if known is not None else "sudo" in tail.lower()

    def subscribe(self, listener: Callable[[bytes], None]) -> bytes:
        """Start sending output to ``listener``; returns what is on screen so far."""
        self._listeners.add(listener)
        return self.buffer

    def unsubscribe(self, listener: Callable[[bytes], None]) -> None:
        self._listeners.discard(listener)

    def output_since(self, offset: int) -> bytes:
        return bytes(self._out.since(offset))

    def interrupt(self) -> None:
        self.write("\x03")

    def close(self) -> None:
        shell, self._shell = self._shell, None
        if shell is not None:
            # Only while the shell is not collected yet: after that its number may belong to someone else.
            if self.pid > 0 and shell.alive():
                kill_tree(self.pid, hangup=True)
            shell.close()
            self.pid = 0
        if self._rcfile:
            with contextlib.suppress(OSError):
                os.unlink(self._rcfile)
            self._rcfile = ""
        if self._done is not None and not self._done.done():
            self._done.cancel()


_terminals: dict[str, Terminal] = {}


def get(key: str) -> Terminal | None:
    term = _terminals.get(key)
    return term if term and term.alive else None


async def open_terminal(key: str, cwd: Path) -> Terminal:
    """This chat's shell, started on first use."""
    term = get(key)
    if term is not None:
        return term
    _terminals.pop(key, None)
    _prune()
    term = Terminal(key=key, cwd=cwd)
    term.start()
    _terminals[key] = term
    # Wait for the first prompt so the first command is not typed into a half-started shell.
    deadline = time.monotonic() + 5
    while not term.at_prompt and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    return term


def close(key: str) -> bool:
    term = _terminals.pop(key, None)
    if term is None:
        return False
    term.close()
    return True


def close_all() -> None:
    for key in list(_terminals):
        close(key)


def _prune() -> None:
    now = time.monotonic()
    for key, term in list(_terminals.items()):
        if not term.alive or now - term.last_used > _IDLE_SECONDS:
            close(key)
    while len(_terminals) >= _MAX_TERMINALS:
        oldest = min(_terminals.values(), key=lambda t: t.last_used)
        close(oldest.key)


async def run(term: Terminal, command: str, timeout: float) -> dict[str, object]:
    """Type a command into the shell and wait for the prompt to come back.

    A command still running at the timeout (a dev server, a password nobody typed yet)
    is left running; the result says so, and ``command=""`` later reads what came since.
    """
    if term.agent_command and not term.at_prompt:
        return {"ok": False, "busy": True, "running": term.agent_command,
                "output": _tail(clean(term.output_since(max(0, term.total - 4000)))),
                "note": "The terminal is still running that command. Wait with terminal_run(command=''), "
                        "or stop it with interrupt=true if the user agrees."}
    if not term.at_prompt:
        return {"ok": False, "busy": True,
                "note": "Something the user started is running in the terminal. Ask them to finish or stop it (Ctrl+C)."}
    loop = asyncio.get_running_loop()
    term._done = loop.create_future()
    start = term.total
    term.agent_command = command
    term.write(command + "\r")
    return await _wait(term, start, command, timeout)


async def wait_more(term: Terminal, timeout: float) -> dict[str, object]:
    """Keep waiting for the command the agent started earlier."""
    if not term.agent_command or term.at_prompt:
        done = term._done
        code = done.result() if done is not None and done.done() and not done.cancelled() else None
        tail = clean(_DONE_RE.sub(b"", term.output_since(term.last_read or max(0, term.total - 6000))))
        term.agent_command = ""
        term.last_read = term.total
        return {"ok": code in (None, 0), "finished": True, "exit_code": code, "output": _tail(tail.strip())}
    start = term.last_read or term.total
    return await _wait(term, start, term.agent_command, timeout)


async def _wait(term: Terminal, start: int, command: str, timeout: float) -> dict[str, object]:
    done = term._done
    code: int | None = None
    waited_for_password = False
    typed_saved = False
    asked_in_telegram = False
    deadline = time.monotonic() + timeout
    while done is not None and not done.done() and time.monotonic() < deadline:
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(asyncio.shield(done), timeout=0.5)
        if not waited_for_password and waiting_for_password(clean(term.output_since(start))):
            waited_for_password = True
            tail = clean(term.output_since(start)).rstrip("\n")[-200:]
            from brain.utils import host_sudo

            secret = host_sudo.password() if term.sudo_asking(tail) else ""
            if secret:
                # The saved sudo password (Kredensial), typed for the agent into the real sudo only; the shell
                # does not echo it and it never reaches the chat.
                term.write(secret + "\n")
                typed_saved = True
            else:
                # Once: the user needs time to notice the panel (or the Telegram button) and type.
                from brain.utils import telegram_webview

                away = await telegram_webview.ask_for_password(term.key)
                asked_in_telegram = asked_in_telegram or away
                deadline = max(deadline, time.monotonic() + (_PASSWORD_WAIT_AWAY if away else _PASSWORD_WAIT))
    if done is not None and done.done() and not done.cancelled():
        code = done.result()
    raw = term.output_since(start)
    term.last_read = term.total
    if code is not None and (markers := list(_DONE_RE.finditer(raw))):
        # What follows the marker is the next prompt; on a busy machine it is already in the buffer.
        raw = raw[:markers[-1].start()]
    text = clean(_DONE_RE.sub(b"", raw))
    first, _, rest = text.partition("\n")
    if command and command.strip()[:40] in first:
        text = rest   # the shell echoing the command back
    result: dict[str, object] = {"output": _tail(text.strip("\n")), "cwd": str(term.cwd)}
    if code is None:
        result.update(ok=True, finished=False, still_running=command)
        if waiting_for_password(text):
            result["waiting_for"] = "password"
            note = ("The terminal is asking for a password. Tell the user to type it in the Terminal panel "
                    "(never in the chat), then call terminal_run(command='') to read the rest.")
            if asked_in_telegram:
                note += (" The user was sent a Telegram button that opens this chat's Terminal inside "
                         "Telegram; tell them to tap it and type the password there.")
            result["note"] = note
        else:
            result["note"] = ("Still running (a server or a long job). It keeps running in the user's Terminal panel. "
                              "terminal_run(command='') reads new output; interrupt=true stops it.")
    else:
        term.agent_command = ""
        result.update(ok=code == 0, finished=True, exit_code=code)
        if waited_for_password and not typed_saved:
            result["password_typed_by_user"] = True
    return result


def _tail(text: str) -> str:
    if len(text) <= _MAX_RESULT_CHARS:
        return text
    return "[... earlier output cut ...]\n" + text[-_MAX_RESULT_CHARS:]


__all__ = ["Terminal", "clean", "close", "close_all", "enable", "enabled", "forbidden", "get", "open_terminal", "run",
           "wait_more", "waiting_for_password"]
