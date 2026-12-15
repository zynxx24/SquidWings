"""
tests.test_tunnel — Unit tests for Cloudflare Tunnel utility.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock, patch

import pytest

from brain.utils.tunnel import (
    CloudflareTunnel,
    find_cloudflared_binary,
    get_current_tunnel,
    get_public_url,
)


def test_find_cloudflared_binary(tmp_path, monkeypatch):
    """The finder takes cloudflared from PATH (cloudflared.exe on Windows), whatever this machine has installed."""
    import os

    exe = tmp_path / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    exe.write_bytes(b"")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    bin_path = find_cloudflared_binary()
    assert bin_path is not None
    assert bin_path.exists() and bin_path.name == exe.name


def test_tunnel_initial_state():
    """Verify initial tunnel helper state."""
    assert get_public_url() is None
    tunnel = CloudflareTunnel(port=8888, host="127.0.0.1")
    assert tunnel.port == 8888
    assert tunnel.host == "127.0.0.1"
    assert tunnel.public_url is None
    assert tunnel.process is None


def test_tunnel_start_and_stop_mocked(tmp_path, monkeypatch):
    """Test start and stop lifecycle with mocked subprocess."""
    from brain.utils import tunnel as tunnel_module

    monkeypatch.setattr(tunnel_module, "find_cloudflared_binary", lambda: tmp_path / "cloudflared")
    tunnel = CloudflareTunnel(port=8888)
    tunnel._log_file = tmp_path / "tunnel.log"
    tunnel._log_file.write_text(
        "2026-10-22 INF https://test-sample-tunnel.trycloudflare.com\n",
        encoding="utf-8",
    )

    mock_proc = MagicMock()
    mock_proc.poll.return_value = None

    def mock_popen(*args, **kwargs):
        tunnel._log_file.write_text(
            "2026-10-22 INF https://test-sample-tunnel.trycloudflare.com\n",
            encoding="utf-8",
        )
        return mock_proc

    with patch("subprocess.Popen", side_effect=mock_popen):
        url = tunnel.start(timeout=1.0)
        assert url == "https://test-sample-tunnel.trycloudflare.com"
        assert get_current_tunnel() is tunnel
        assert get_public_url() == "https://test-sample-tunnel.trycloudflare.com"

        tunnel.stop()
        mock_proc.terminate.assert_called_once()
        assert get_current_tunnel() is None
        assert get_public_url() is None


class _FakeProcess:
    """A cloudflared that runs for ``polls`` checks, then stops."""

    def __init__(self, pid: int, polls: int) -> None:
        self.pid = pid
        self.polls = polls
        self.returncode = None

    def poll(self):
        self.polls -= 1
        return None if self.polls >= 0 else 1

    def terminate(self) -> None: ...
    def wait(self, timeout=None) -> int:
        return 0
    def kill(self) -> None: ...


def test_kept_link_is_announced_once_and_adopted_by_the_app(tmp_path, monkeypatch):
    """The keeper writes its address; a restarted app adopts it instead of opening a new tunnel."""
    import os

    from brain.utils import tunnel as tunnels

    monkeypatch.setattr(tunnels, "link_file", lambda port=8080: tmp_path / f"link-{port}.json")
    monkeypatch.setattr(tunnels, "_cloudflared_alive", tunnels._alive)   # the fake cloudflared is this process
    urls = iter(["https://satu.trycloudflare.com", "https://dua.trycloudflare.com"])
    pids = iter([os.getpid(), os.getpid()])

    def fake_start(self, timeout=20.0):
        self.public_url = next(urls)
        self.process = _FakeProcess(next(pids), polls=3)
        return self.public_url

    monkeypatch.setattr(tunnels.CloudflareTunnel, "start", fake_start)
    monkeypatch.setattr(tunnels, "ANNOUNCE_RETRY_S", 0.0)
    sent: list[str] = []
    answers = iter([False, True, True])     # Telegram down once: the address is sent again later

    def announce(url: str) -> bool:
        sent.append(url)
        return next(answers)

    seen: list[str | None] = []
    tunnels.keep(8080, announce, sleep=lambda _s: seen.append(tunnels.kept_link(8080, wait=0)), rounds=2)
    assert sent == ["https://satu.trycloudflare.com", "https://satu.trycloudflare.com", "https://dua.trycloudflare.com"]
    assert "https://satu.trycloudflare.com" in seen and "https://dua.trycloudflare.com" in seen
    assert tunnels.kept_link(8080, wait=0) is None          # the keeper stopped: nothing to adopt
    state = tunnels._read_state(8080)
    assert state["announced"] == "https://dua.trycloudflare.com" and state["keeper_pid"] is None


@pytest.mark.parametrize("port", [8080, 9123])
def test_an_app_tunnel_never_writes_the_keepers_log(tmp_path, monkeypatch, port):
    """Both wrote tunnel.log for the gateway port, and each cloudflared's address is read as the first one in its log.
    At boot the web app opened a tunnel of its own (the keeper was still waiting for the network); the keeper's started
    3 s later in the same file and took the app's address for its own. That address went to Telegram and died with the
    web app's next restart, while the keeper's cloudflared served an address nobody was given."""
    from brain.utils import tunnel as tunnels

    monkeypatch.setattr(tunnels, "find_cloudflared_binary", lambda: tmp_path / "cloudflared")
    tunnel = CloudflareTunnel(port=port)
    proc = MagicMock()
    proc.poll.return_value = None

    def popen(*args, **kwargs):
        tunnel._log_file.write_text("INF |  https://eigen.trycloudflare.com\n", encoding="utf-8")
        return proc

    with patch("subprocess.Popen", side_effect=popen):
        assert tunnel.start(timeout=1.0) == "https://eigen.trycloudflare.com"
    tunnel.stop()
    assert tunnel._log_file != tunnels._log_for(port)


def test_a_keeper_still_opening_its_link_is_adopted_not_doubled(tmp_path, monkeypatch):
    """The web app gave up waiting for a keeper with no address yet and opened a second tunnel beside it. Now it adopts
    the running keeper and shows its address once the keeper has one; only without a keeper does it open its own."""
    from brain.utils import tunnel as tunnels

    monkeypatch.setattr(tunnels, "link_file", lambda port=8080: tmp_path / f"link-{port}.json")
    monkeypatch.setattr(tunnels, "_ADOPTED_PORT", None)      # restored to None after the test
    monkeypatch.setattr(tunnels, "_cloudflared_alive", tunnels._alive)
    tunnels._write_state({"port": 8080, "keeper_pid": os.getpid(), "url": None, "cloudflared_pid": None})
    assert tunnels.adopt(8080, wait=0) is None and tunnels.adopted()
    assert tunnels.get_public_url() is None
    tunnels._write_state({"port": 8080, "keeper_pid": os.getpid(), "cloudflared_pid": os.getpid(),
                          "url": "https://tetap.trycloudflare.com"})
    assert tunnels.get_public_url() == "https://tetap.trycloudflare.com"
    assert not tunnels.keeper_running(9999)
    tunnels._write_state({"port": 8080, "keeper_pid": None, "url": None})          # no keeper: the app opens its own
    assert tunnels.adopt(8080, wait=0) is None and not tunnels.adopted()


def test_app_adopts_a_running_keeper(tmp_path, monkeypatch):
    import os

    from brain.utils import tunnel as tunnels

    monkeypatch.setattr(tunnels, "link_file", lambda port=8080: tmp_path / f"link-{port}.json")
    monkeypatch.setattr(tunnels, "_ADOPTED_PORT", None)      # restored to None after the test
    monkeypatch.setattr(tunnels, "_cloudflared_alive", tunnels._alive)
    tunnels._write_state({"port": 8080, "keeper_pid": os.getpid(), "cloudflared_pid": os.getpid(),
                          "url": "https://tetap.trycloudflare.com", "announced": "https://tetap.trycloudflare.com"})
    assert tunnels.adopt(9999, wait=0) is None               # another port: not ours
    assert tunnels.adopt(8080, wait=0) == "https://tetap.trycloudflare.com"
    assert tunnels.get_public_url() == "https://tetap.trycloudflare.com" and tunnels.link_active()
    tunnels._write_state({"port": 8080, "keeper_pid": 2 ** 22 + 12345, "url": "https://lama.trycloudflare.com"})
    assert tunnels.get_public_url() is None and not tunnels.link_active()   # a dead keeper's address is not used


def test_keeper_adopts_a_running_cloudflared_without_a_new_message(tmp_path, monkeypatch):
    """A cloudflared left running (handed over from the app) is kept: same address, nothing sent again."""
    import os

    from brain.utils import tunnel as tunnels

    monkeypatch.setattr(tunnels, "link_file", lambda port=8080: tmp_path / f"link-{port}.json")
    old = "https://lama.trycloudflare.com"
    tunnels._write_state({"port": 8080, "url": old, "cloudflared_pid": os.getpid(), "announced": old})
    alive = iter([True, True, False])
    monkeypatch.setattr(tunnels, "_cloudflared_alive", lambda pid: pid == os.getpid() and next(alive, False))
    started: list[int] = []
    monkeypatch.setattr(tunnels.CloudflareTunnel, "start", lambda self, timeout=20.0: started.append(1))
    seen: list[str | None] = []
    tunnels.keep(8080, lambda url: (_ for _ in ()).throw(AssertionError("sent again")),
                 sleep=lambda _s: seen.append(tunnels._read_state(8080).get("url")), rounds=1)
    assert seen[0] == old and started == [1]       # watched the old one, then opened a new one when it stopped


def test_a_second_port_keeps_its_own_link(tmp_path, monkeypatch):
    """The game's link (port 8095) must not replace the app's link, which the phone is using."""
    import brain.config.paths as paths
    from brain.utils import tunnel as tunnels

    monkeypatch.setattr(paths, "user_data_root", lambda: tmp_path)
    monkeypatch.setattr(tunnels, "_cloudflared_alive", tunnels._alive)
    for port, name in ((8080, "app"), (8095, "game")):
        tunnels._write_state({"port": port, "keeper_pid": os.getpid(), "cloudflared_pid": os.getpid(),
                              "url": f"https://{name}.trycloudflare.com"})
    assert tunnels.kept_link(8080, wait=0) == "https://app.trycloudflare.com"
    assert tunnels.kept_link(8095, wait=0) == "https://game.trycloudflare.com"
    assert (tmp_path / "tunnel" / "link.json").exists()      # the app's file keeps its name for running keepers


def test_a_removed_tunnel_is_recognised_in_the_log(tmp_path):
    from brain.utils.tunnel import link_gone

    gone = "ERR Register tunnel error from server side error=\"Unauthorized: Tunnel not found\"\n"
    ok = "INF Registered tunnel connection connIndex=0\n"
    log = tmp_path / "tunnel.log"
    for text, answer in ((ok, False), (ok + gone * 2, False), (gone * 9 + ok, False), (ok + gone * 3, True),
                         ("x" * 20_000 + "\n" + gone * 40, True)):
        log.write_text(text, encoding="utf-8")
        assert link_gone(log) is answer, text[-80:]
    assert not link_gone(tmp_path / "tidak-ada.log") and not link_gone(None)


def test_the_keeper_replaces_a_link_cloudflare_removed(tmp_path, monkeypatch):
    """cloudflared runs on after Cloudflare deletes its quick tunnel, so the dead address stayed in Telegram's
    buttons for a day."""
    import subprocess
    import sys

    from brain.utils import tunnel as tunnels

    log = tmp_path / "tunnel.log"
    log.write_text('ERR error="Unauthorized: Tunnel not found"\n' * 5, encoding="utf-8")
    monkeypatch.setattr(tunnels, "link_file", lambda port=8080: tmp_path / f"link-{port}.json")
    monkeypatch.setattr(tunnels, "_log_for", lambda port: log)
    monkeypatch.setattr(tunnels, "ANNOUNCE_RETRY_S", 0.0)
    stuck = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    monkeypatch.setattr(tunnels, "_cloudflared_alive", lambda pid: pid == stuck.pid and stuck.poll() is None)
    old = "https://mati.trycloudflare.com"
    tunnels._write_state({"port": 8080, "url": old, "cloudflared_pid": stuck.pid, "announced": old})
    assert tunnels.kept_link(8080, wait=0) is None      # nobody is handed the dead address

    def fake_start(self, timeout=20.0):
        self._log_file.write_text("INF Registered tunnel connection\n", encoding="utf-8")   # start() truncates
        self.public_url = "https://baru.trycloudflare.com"
        self.process = _FakeProcess(os.getpid(), polls=2)
        return self.public_url

    monkeypatch.setattr(tunnels.CloudflareTunnel, "start", fake_start)
    sent: list[str] = []
    ticks: list[float] = []

    def tick(seconds: float) -> None:
        ticks.append(seconds)
        assert len(ticks) < 100, "the keeper still watches a removed link"

    try:
        tunnels.keep(8080, lambda url: sent.append(url) or True, sleep=tick, rounds=1)
        stuck.wait(timeout=10)
    finally:
        stuck.kill()
    assert sent == ["https://baru.trycloudflare.com"]


@pytest.mark.skipif(not os.path.exists("/proc/self/cmdline"), reason="needs /proc")
def test_a_reused_pid_is_not_taken_for_cloudflared():
    """After cloudflared stops its number can go to another process; that one is not the link."""
    from brain.utils import tunnel as tunnels

    assert tunnels._alive(os.getpid()) and not tunnels._cloudflared_alive(os.getpid())
    assert not tunnels._cloudflared_alive(None)
