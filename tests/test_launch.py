"""The launchers' preparation (scripts/launch.py) and stopping an older session (brain/utils/ports.py). Offline:
nothing is pulled, built or stopped for real."""

from __future__ import annotations

import importlib.util
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain.utils import ports

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("launch", ROOT / "scripts" / "launch.py")
launch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(launch)


@pytest.fixture
def busy():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    yield s.getsockname()[1]
    s.close()


def test_options_in_every_spelling():
    args = ["--tunnel", "-port", "9000", "--backend-port=9100", "--host", "localhost"]
    assert launch.option(args, "port", "8080") == "9000"
    assert launch.option(args, "backend-port", "8090") == "9100"
    assert launch.option(args, "host", "127.0.0.1") == "localhost"
    assert launch.option([], "port", "8080") == "8080"


def test_ports_each_start_needs():
    assert launch.needed_ports("gateway", []) == [("127.0.0.1", 8080), ("127.0.0.1", 8090)]
    assert launch.needed_ports("gateway", ["--port", "9000", "--backend-port", "9100"]) == [("127.0.0.1", 9000), ("127.0.0.1", 9100)]
    assert launch.needed_ports("gateway", ["--attach", "http://127.0.0.1:8090"]) == [("127.0.0.1", 8080)]
    assert launch.needed_ports("web", ["web", "-p", "8500"]) == [("127.0.0.1", 8500)]
    assert launch.needed_ports("web", ["web", "--port", "x"]) == []
    assert launch.needed_ports("chat", []) == []


def test_developer_checkout(monkeypatch):
    monkeypatch.setenv("SQUIDWINGS_DEV", "1")
    assert launch.is_dev()
    monkeypatch.delenv("SQUIDWINGS_DEV")
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="true\n"))
    assert launch.is_dev()
    monkeypatch.setattr(launch.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=""))
    assert not launch.is_dev()


def _quiet_builds(monkeypatch, calls):
    monkeypatch.setattr(launch, "stop_old", lambda places: calls.append(("stop", list(places))))
    monkeypatch.setattr(launch, "build_gateway", lambda: calls.append("gateway"))
    monkeypatch.setattr(launch, "build_worker", lambda: calls.append("worker"))


def test_developer_start_pulls_nothing(monkeypatch):
    calls: list = []
    _quiet_builds(monkeypatch, calls)
    monkeypatch.setattr(launch, "is_dev", lambda: True)
    monkeypatch.setattr(launch, "update", lambda: pytest.fail("a developer's checkout was pulled"))
    assert launch.prepare("gateway", []) == 0
    assert calls == [("stop", [("127.0.0.1", 8080), ("127.0.0.1", 8090)]), "gateway", "worker"]


def test_start_pulls_then_builds(monkeypatch):
    calls: list = []
    _quiet_builds(monkeypatch, calls)
    monkeypatch.delenv("SQUIDWINGS_LAUNCH_UPDATED", raising=False)
    monkeypatch.setattr(launch, "is_dev", lambda: False)
    monkeypatch.setattr(launch, "update", lambda: calls.append("update") or False)
    assert launch.prepare("web", ["web"]) == 0
    assert calls == [("stop", [("127.0.0.1", 8080)]), "update", "worker"]


def test_new_code_restarts_the_launcher_once(monkeypatch):
    calls: list = []
    _quiet_builds(monkeypatch, calls)
    monkeypatch.delenv("SQUIDWINGS_LAUNCH_UPDATED", raising=False)
    monkeypatch.setattr(launch, "is_dev", lambda: False)
    monkeypatch.setattr(launch, "update", lambda: True)
    assert launch.prepare("chat", ["chat"]) == launch.UPDATED
    assert "worker" not in calls                       # the restarted launcher builds the new code
    monkeypatch.setenv("SQUIDWINGS_LAUNCH_UPDATED", "1")
    monkeypatch.setattr(launch, "update", lambda: pytest.fail("pulled twice"))
    assert launch.prepare("chat", ["chat"]) == 0


def test_update_reports_a_moved_checkout(monkeypatch):
    heads = iter(["aaa", "bbb"])
    ran: list = []
    monkeypatch.setattr(launch, "head", lambda: next(heads))
    monkeypatch.setattr(launch, "app", lambda *args, timeout: ran.append(args))
    assert launch.update() is True
    assert ran == [("update",), ("--no-update", "skills", "update")]


def test_another_program_on_the_port_is_left_alone(busy, monkeypatch):
    monkeypatch.setattr(ports, "stop", lambda *a, **k: pytest.fail("a foreign program was stopped"))
    launch.stop_old([("127.0.0.1", busy)])


def test_an_old_squidwings_is_stopped(busy, monkeypatch, capsys):
    stopped: list = []
    monkeypatch.setattr(ports, "holder", lambda host, port: ports.Holder(4242, "go/bin/squidwings -root /x", True, "squidwings-web.service"))
    monkeypatch.setattr(ports, "stop", lambda pid, port, host, **kw: stopped.append((pid, port, kw["unit"])) or True)
    monkeypatch.setattr(ports, "unit_of", lambda pid: "")
    launch.stop_old([("127.0.0.1", busy)])
    assert stopped == [(4242, busy, "squidwings-web.service")]
    assert "systemctl --user start squidwings-web.service" in capsys.readouterr().out


def test_systemd_unit_from_cgroup():
    service = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/squidwings-web.service\n"
    terminal = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/app-org.gnome.Terminal.slice/vte-spawn-1.scope\n"
    system = "0::/system.slice/nginx.service\n"
    assert ports.unit_from_cgroup(service) == "squidwings-web.service"
    assert ports.unit_from_cgroup(terminal) == ""
    assert ports.unit_from_cgroup(system) == ""


def test_the_gateway_counts_as_squidwings():
    assert ports._is_gateway("/home/x/agent/go/bin/squidwings -root /home/x/agent --tunnel")
    assert ports._is_gateway("C:\\SquidWings\\go\\bin\\squidwings.exe")
    assert not ports._is_gateway("/home/x/agent/rust/bin/squidwings worker")
    assert not ports._is_gateway("nginx -g daemon off;")


def test_a_service_is_stopped_through_systemctl(monkeypatch):
    ran: list = []
    monkeypatch.setattr(ports.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(ports, "unit_of", lambda pid: "")
    monkeypatch.setattr(ports.subprocess, "run", lambda argv, **k: ran.append(argv) or SimpleNamespace(returncode=0))
    monkeypatch.setattr(ports, "_wait_free", lambda host, port, wait_s: True)
    monkeypatch.setattr(ports.os, "kill", lambda *a: pytest.fail("a service's process was signalled directly"))
    assert ports.stop(4242, 8080, "127.0.0.1", unit="squidwings-web.service")
    assert ran == [["systemctl", "--user", "stop", "squidwings-web.service"]]


def test_own_service_is_not_stopped_through_systemctl(monkeypatch):
    signals: list = []
    monkeypatch.setattr(ports, "unit_of", lambda pid: "squidwings-web.service")
    monkeypatch.setattr(ports.subprocess, "run", lambda *a, **k: pytest.fail("stopped its own service"))
    monkeypatch.setattr(ports, "_signal", lambda pid, force: signals.append(force) or True)
    monkeypatch.setattr(ports, "_wait_free", lambda host, port, wait_s: True)
    assert ports.stop(4242, 8090, "127.0.0.1", unit="squidwings-web.service")
    assert signals == [False]


def test_a_process_that_ignores_the_polite_stop_is_killed(monkeypatch):
    signals: list = []
    waits = iter([False, True])
    monkeypatch.setattr(ports, "_signal", lambda pid, force: signals.append(force) or True)
    monkeypatch.setattr(ports, "_wait_free", lambda host, port, wait_s: next(waits))
    assert ports.stop(4242, 8080, "127.0.0.1")
    assert signals == [False, True]


@pytest.mark.skipif(not Path("/bin/bash").exists(), reason="needs bash")
def test_linux_launcher_parses():
    assert subprocess.run(["bash", "-n", str(ROOT / "linux.sh")], check=False).returncode == 0
