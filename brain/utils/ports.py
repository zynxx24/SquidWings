"""Busy ports: is a port free, who holds it, and which port to use instead.

The web server checks its port before it starts, so a second ``python main.py web`` does
not die with ``[Errno 98] address already in use`` after loading everything. The launchers (linux.sh,
windows.bat, through scripts/launch.py) use the same code to stop an older SquidWings session first:
the Go gateway, the Python server behind it, or a systemd user service that would start it again.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import signal
import socket
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

MAX_TRIES = 20


@dataclass(frozen=True)
class Holder:
    """The process listening on a port, as far as this user can see it."""

    pid: int | None
    command: str
    squidwings: bool       # it answers like this app's web server
    unit: str = ""         # the systemd user service running it (Linux): stop that, or systemd restarts it

    def describe(self) -> str:
        what = "SquidWings" if self.squidwings else (self.command.split(" ")[0].rsplit("/", 1)[-1] or "program lain")
        notes = [f"PID {self.pid}"] if self.pid else []
        if self.unit:
            notes.append(f"layanan {self.unit}")
        return f"{what} ({', '.join(notes)})" if notes else what


def port_free(host: str, port: int) -> bool:
    """True when a server could bind ``host:port`` now."""
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as probe:
        # The same option uvicorn uses, so a port in TIME_WAIT counts as free, as it does for uvicorn. Not on
        # Windows: there SO_REUSEADDR lets a socket bind a port another program is listening on, so a busy port
        # would look free (and Windows has no TIME_WAIT problem to work around).
        if os.name != "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as exc:
            if exc.errno in (errno.EADDRINUSE, errno.EACCES) or isinstance(exc, PermissionError):
                return False
            raise
    return True


def next_free_port(host: str, start: int, tries: int = MAX_TRIES) -> int | None:
    """The first free port after ``start``, or None when the next ``tries`` are all taken."""
    for port in range(start + 1, min(start + 1 + tries, 65536)):
        if port_free(host, port):
            return port
    return None


def _listening_inodes(port: int) -> set[str]:
    inodes: set[str] = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        with contextlib.suppress(OSError):
            for line in Path(table).read_text().splitlines()[1:]:
                parts = line.split()
                # local address is HEXIP:HEXPORT; state 0A is LISTEN
                if len(parts) > 9 and parts[3] == "0A" and int(parts[1].rsplit(":", 1)[1], 16) == port:
                    inodes.add(parts[9])
    return inodes


def _windows_pid_for(port: int) -> int | None:
    """The PID listening on ``port`` on Windows, from ``netstat -ano`` (LISTENING lines). None when unknown."""
    try:
        done = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    for line in done.stdout.splitlines():
        parts = line.split()
        # Proto  Local Address  Foreign Address  State  PID
        if (len(parts) >= 5 and parts[0].upper() == "TCP" and parts[3].upper() == "LISTENING" and parts[4].isdigit()
                and parts[1].rsplit(":", 1)[-1] == str(port)):
            return int(parts[4])
    return None


def _windows_command(pid: int) -> str:
    """The program name of ``pid`` on Windows (tasklist), or ''."""
    try:
        done = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                              timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return ""
    first = done.stdout.strip().splitlines()[0] if done.stdout.strip() else ""
    return first.split('","')[0].strip('"') if first.startswith('"') else ""


def _pid_for(port: int) -> int | None:
    """The PID listening on ``port`` (Linux: own processes only, from /proc; Windows: netstat). None when unknown."""
    if os.name == "nt":
        return _windows_pid_for(port)
    inodes = _listening_inodes(port)
    if not inodes:
        return None
    wanted = {f"socket:[{inode}]" for inode in inodes}
    for proc in Path("/proc").iterdir():
        if not proc.name.isdigit():
            continue
        with contextlib.suppress(OSError):
            for fd in (proc / "fd").iterdir():
                with contextlib.suppress(OSError):
                    if os.readlink(fd) in wanted:
                        return int(proc.name)
    return None


def _command(pid: int | None) -> str:
    if not pid:
        return ""
    if os.name == "nt":
        return _windows_command(pid)
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
    except OSError:
        return ""


def _answers_like_squidwings(host: str, port: int) -> bool:
    target = "127.0.0.1" if host in ("0.0.0.0", "", "::") else host
    url = f"http://{'[' + target + ']' if ':' in target else target}:{port}/"
    try:
        with urllib.request.urlopen(url, timeout=1.5) as resp:  # noqa: S310 - loopback, fixed scheme
            page = resp.read(20000).decode("utf-8", errors="replace")
    except Exception:
        return False
    return "SquidWings" in page and "/static/js/app.js" in page


def unit_from_cgroup(text: str) -> str:
    """The systemd user service in a /proc/<pid>/cgroup text, or "" (a terminal's processes sit in a .scope;
    the user manager itself is user@<uid>.service)."""
    for line in text.splitlines():
        path = line.rsplit(":", 1)[-1]
        if "/user@" not in path:
            continue
        last = path.rstrip("/").rsplit("/", 1)[-1]
        if last.endswith(".service") and not last.startswith("user@"):
            return last
    return ""


def unit_of(pid: int | str | None) -> str:
    """The systemd user service ``pid`` runs in (``"self"`` for this process); "" elsewhere and off Linux."""
    if not pid or os.name == "nt":
        return ""
    try:
        return unit_from_cgroup(Path(f"/proc/{pid}/cgroup").read_text())
    except OSError:
        return ""


def _is_gateway(command: str) -> bool:
    """The Go gateway (go/bin/squidwings -root ...); `squidwings worker` and `squidwings studio` listen on no port."""
    parts = command.split()
    return bool(parts) and parts[0].replace("\\", "/").rsplit("/", 1)[-1].lower().removesuffix(".exe") == "squidwings" and (
        len(parts) == 1 or parts[1].startswith("-"))


def holder(host: str, port: int) -> Holder:
    pid = _pid_for(port)
    command = _command(pid)
    ours = _answers_like_squidwings(host, port) or ("main.py" in command and " web" in command) or _is_gateway(command)
    return Holder(pid, command, ours, unit_of(pid))


def _wait_free(host: str, port: int, wait_s: float) -> bool:
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if port_free(host, port):
            return True
        time.sleep(0.2)
    return port_free(host, port)


def _signal(pid: int, force: bool) -> bool:
    """Ask ``pid`` (Windows: with its children) to stop; ``force`` kills it. False when it is not ours to stop."""
    if os.name == "nt":
        argv = ["taskkill", "/T", *(["/F"] if force else []), "/PID", str(pid)]
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(argv, capture_output=True, timeout=20, check=False)
        return True
    try:
        os.kill(pid, signal.SIGKILL if force else signal.SIGTERM)
    except ProcessLookupError:
        pass
    except PermissionError:
        return False
    return True


def stop(pid: int | None, port: int, host: str, wait_s: float = 15.0, *, unit: str = "") -> bool:
    """Stop what holds ``port`` and wait for the port to be free. True when it is.

    A systemd user service is stopped as a service (``systemctl --user stop``), or systemd starts it again
    within seconds, unless it is the service this process runs in. Otherwise the process is asked to stop
    (SIGTERM; Windows ``taskkill /T``) and killed when it is still there after ``wait_s``: a SquidWings
    gateway stops its own Python server on the polite signal.
    """
    if unit and unit != unit_of("self") and shutil.which("systemctl"):
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=100, check=False)
        if _wait_free(host, port, 10.0):
            return True
    if not pid:
        return port_free(host, port)
    if not _signal(pid, force=False):
        return False
    if _wait_free(host, port, wait_s):
        return True
    _signal(pid, force=True)
    return _wait_free(host, port, 3.0)
