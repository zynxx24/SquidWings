"""The Windows and macOS paths, checked on Linux with the platform switched by hand. Offline."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import types
from pathlib import Path

import pytest

from brain.security import sandbox
from brain.utils import platform_compat, web_terminal


def test_shell_on_windows_prefers_git_bash_then_powershell(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "IS_WINDOWS", True)
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: r"C:\Git\bin\bash.exe" if name == "bash" else None)
    assert sandbox.shell_argv("ls -la") == [r"C:\Git\bin\bash.exe", "-c", "ls -la"]
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: r"C:\pwsh.exe" if name == "pwsh" else None)
    assert sandbox.shell_argv("dir")[:2] == [r"C:\pwsh.exe", "-NoProfile"]
    monkeypatch.setattr(sandbox, "IS_WINDOWS", False)
    assert sandbox.shell_argv("ls") == ["sh", "-c", "ls"]


def test_windows_commands_keep_the_system_variables_but_not_secrets(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "IS_WINDOWS", True)
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret")
    env = sandbox._clean_env("C:/bin", "C:/Users/me")
    assert env["SYSTEMROOT"] == r"C:\Windows" and "OPENAI_API_KEY" not in env
    assert sandbox._limits(sandbox.load_policy()) is None, "no rlimits on Windows"


def test_kill_tree_uses_taskkill_on_windows(monkeypatch: pytest.MonkeyPatch):
    calls = []
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(platform_compat.subprocess, "run", lambda argv, **_: calls.append(argv))
    platform_compat.kill_tree(4321)
    assert calls == [["taskkill", "/T", "/F", "/PID", "4321"]]
    platform_compat.kill_tree(0)
    assert len(calls) == 1


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="Windows has no SIGUSR1")
def test_a_hung_process_writes_every_stack_when_asked():
    """The trading server's background trainer spun at full CPU for 25 minutes, and with ptrace and perf locked to root
    nothing could show where. ``kill -USR1 <pid>`` now writes every thread's stack to the process's log."""
    import signal
    import time

    root = str(Path(__file__).resolve().parents[1])
    code = (f"import sys, threading, time; sys.path.insert(0, {root!r}); from brain.utils import platform_compat; "
            "threading.Thread(target=time.sleep, args=(30,), name='busy-job', daemon=True).start(); "
            "print(platform_compat.dump_stacks_on_signal(), flush=True); time.sleep(30)")
    proc = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "True"
        proc.send_signal(signal.SIGUSR1)
        time.sleep(0.5)
        assert proc.poll() is None, "the signal must not stop the process"
    finally:
        proc.kill()
        _, err = proc.communicate(timeout=10)
    assert err.count("most recent call first") >= 2, err      # the main thread and the job's thread


def test_kill_tree_stops_a_real_process_group_here():
    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], **platform_compat.new_group_kwargs())
    platform_compat.kill_tree(proc.pid)
    assert proc.wait(timeout=10) != 0


def test_priority_and_stdin_helpers_never_raise(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", True)
    assert "preexec_fn" not in platform_compat.low_priority_kwargs()
    assert platform_compat.preexec_or_none(lambda: None) is None
    assert platform_compat.stdin_ready(0) is False
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)
    assert callable(platform_compat.low_priority_kwargs()["preexec_fn"])


class _FakeShell:
    """Stands in for the Rust core's ConPTY shell on Windows: echoes a command, then the prompt's marker."""

    spawned: list[list[str]] = []

    def __init__(self, argv: list[str], cwd: str, env: list[tuple[str, str]], rows: int = 30, cols: int = 110) -> None:
        type(self).spawned.append(argv)
        self.pid = 999
        self.size = (rows, cols)
        self.running = True
        self.lines = [b"PS> \x1b]777;sw-done;0\x07"]

    def read(self, limit: int = 65536) -> bytes:
        import time

        while self.running and not self.lines:
            time.sleep(0.01)
        return self.lines.pop(0) if self.lines else b""

    def write(self, data: bytes) -> None:
        text = data.decode()
        if text.endswith("\r"):
            self.lines.append(f"{text.strip()}\r\nhello\r\n\x1b]777;sw-done;0\x07".encode())

    def resize(self, rows: int, cols: int) -> None:
        self.size = (rows, cols)

    def alive(self) -> bool:
        return self.running

    def close(self) -> None:
        self.running = False

    def sudo_asking(self) -> bool | None:
        return None


async def test_the_terminal_runs_powershell_on_windows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    from brain.utils import rust_core

    real = rust_core.core().terminal
    fake = types.SimpleNamespace(Shell=_FakeShell, Output=real.Output, RC=real.RC, RC_PS=real.RC_PS, clean=real.clean,
                                 waiting_for_password=real.waiting_for_password, forbidden=real.forbidden)
    monkeypatch.setattr(web_terminal, "IS_WINDOWS", True)
    monkeypatch.setattr(web_terminal, "_core", lambda: fake)
    monkeypatch.setattr(web_terminal, "kill_tree", lambda pid, hangup=False: None)
    term = web_terminal.Terminal(key="w1", cwd=tmp_path / "chat")
    term.start()
    try:
        assert term.alive and term.pid == 999
        argv = _FakeShell.spawned[-1]
        assert "-NoExit" in argv and argv[-1].endswith(".ps1")
        assert "sw-done" in Path(argv[-1]).read_text(encoding="utf-8"), "PowerShell's prompt prints the marker"
        for _ in range(100):
            if term.at_prompt:
                break
            await asyncio.sleep(0.01)
        assert term.at_prompt, "the prompt's marker is recognised"
        result = await web_terminal.run(term, "echo hello", timeout=5)
        assert "hello" in str(result.get("output", "")), result
        term.resize(40, 120)
        assert term._shell.size == (40, 120)
        assert term.sudo_asking("[sudo] password for x:"), "without /proc the prompt's words decide"
    finally:
        rc = term._rcfile
        term.close()
    assert not term.alive and not Path(rc).exists()


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_a_process_that_ended_but_was_not_collected_is_not_alive():
    """A build lock left by a crashed child stayed 'held' while its parent never collected it (kill(pid, 0) still succeeds)."""
    import time

    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        for _ in range(100):                                # it exits at once; wait until /proc shows it as a zombie
            if platform_compat._zombie(proc.pid):
                break
            time.sleep(0.05)
        assert platform_compat._zombie(proc.pid)
        assert platform_compat.process_alive(proc.pid) is False
    finally:
        proc.wait()
    assert platform_compat.process_alive(proc.pid) is False       # collected: gone
    assert platform_compat.process_alive(__import__("os").getpid()) is True
