"""The launchers' preparation (scripts/launch.py), the tools check (scripts/toolchain.py), setup
(scripts/setup.py), the launchers themselves, and stopping an older session (brain/utils/ports.py).
Offline: nothing is pulled, built, installed or stopped for real."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

from brain.utils import ports, rust_core

ROOT = Path(__file__).resolve().parents[1]


def _script(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


launch = _script("launch")
toolchain = launch.toolchain
setup = _script("setup")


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


def _quiet_builds(monkeypatch, calls, core=True):
    monkeypatch.setattr(launch, "stop_old", lambda places: calls.append(("stop", list(places))))
    monkeypatch.setattr(launch, "build_core", lambda: calls.append("core") or core)
    monkeypatch.setattr(launch, "build_gateway", lambda: calls.append("gateway") or True)
    monkeypatch.setattr(launch, "build_worker", lambda: calls.append("worker") or True)


def test_developer_start_pulls_nothing(monkeypatch):
    calls: list = []
    _quiet_builds(monkeypatch, calls)
    monkeypatch.setattr(launch, "is_dev", lambda: True)
    monkeypatch.setattr(launch, "update", lambda: pytest.fail("a developer's checkout was pulled"))
    assert launch.prepare("gateway", []) == 0
    assert calls == [("stop", [("127.0.0.1", 8080), ("127.0.0.1", 8090)]), "core", "gateway", "worker"]


def test_start_pulls_then_builds(monkeypatch):
    calls: list = []
    _quiet_builds(monkeypatch, calls)
    monkeypatch.delenv("SQUIDWINGS_LAUNCH_UPDATED", raising=False)
    monkeypatch.setattr(launch, "is_dev", lambda: False)
    monkeypatch.setattr(launch, "update", lambda: calls.append("update") or False)
    assert launch.prepare("web", ["web"]) == 0
    assert calls == [("stop", [("127.0.0.1", 8080)]), "update", "core", "worker"]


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


# ── the Rust core is required: the start stops with what to install ──────────────────────────────────

def test_no_rust_core_stops_the_start(monkeypatch):
    calls: list = []
    _quiet_builds(monkeypatch, calls, core=False)
    monkeypatch.setattr(launch, "is_dev", lambda: True)
    assert launch.prepare("gateway", []) == launch.NO_CORE
    assert "gateway" not in calls and "worker" not in calls, "nothing else is built for an app that cannot run"


def test_missing_rust_is_explained_with_the_command_that_installs_it(monkeypatch, capsys):
    monkeypatch.setattr(rust_core, "stale", lambda: True)
    monkeypatch.setattr(rust_core, "build", lambda wait=True: pytest.fail("built without cargo"))
    monkeypatch.setattr(launch.shutil, "which", lambda name: None)
    monkeypatch.setattr(toolchain.shutil, "which", lambda name: None)
    monkeypatch.setattr(toolchain, "WINDOWS", False)
    monkeypatch.setattr(toolchain, "MAC", False)
    assert launch.build_core() is False
    out = capsys.readouterr().out
    assert "Rust wajib" in out and "https://sh.rustup.rs" in out and "terminal baru" in out


def test_a_failed_core_build_shows_what_cargo_said(monkeypatch, capsys):
    monkeypatch.setattr(rust_core, "stale", lambda: True)
    monkeypatch.setattr(rust_core, "build", lambda wait=True: False)
    monkeypatch.setattr(rust_core, "last_error", lambda: "Compiling squidwings-core\nerror: linker `cc` not found")
    monkeypatch.setattr(launch.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(toolchain, "missing_required", lambda found: [])
    assert launch.build_core() is False
    out = capsys.readouterr().out
    assert "linker `cc` not found" in out and "gagal dalam" in out


def test_a_long_build_says_it_is_still_going(monkeypatch, capsys):
    monkeypatch.setattr(launch, "TICK_S", 0.01)
    assert launch.timed("Membangun x", lambda: time.sleep(0.08) or True) is True
    out = capsys.readouterr().out
    assert out.startswith("Membangun x...") and "masih berjalan" in out and "selesai dalam" in out


def test_check_reports_tools_and_built_parts(monkeypatch, capsys):
    good = toolchain.Check("Rust (cargo)", "1.96.0", "1.92 atau lebih baru", True, True, "inti")
    bad = toolchain.Check("C linker", "", "cc", False, True, "linker", "sudo apt install build-essential")
    monkeypatch.setattr(launch, "parts", lambda: [("Inti Rust harness", "terbaru", True)])
    monkeypatch.setattr(launch, "is_dev", lambda: False)
    monkeypatch.setattr(toolchain, "checks", lambda: [good])
    assert launch.check() == 0
    monkeypatch.setattr(toolchain, "checks", lambda: [good, bad])
    assert launch.check() == 1
    out = capsys.readouterr().out
    assert "Inti Rust harness: terbaru" in out and "pasang: sudo apt install build-essential" in out


# ── scripts/toolchain.py ─────────────────────────────────────────────────────────────────────────────

def test_versions_are_read_and_compared():
    assert toolchain.version_of("rustc 1.96.0 (ac68faa20 2026-05-25)") == (1, 96, 0)
    assert toolchain.version_of("go version go1.27.4 linux/amd64") == (1, 27, 4)
    assert toolchain.version_of("git version 2.43.0") == (2, 43, 0)
    assert toolchain.version_of("tidak ada") == ()
    assert toolchain.at_least((1, 92), (1, 92, 0)) and toolchain.at_least((1, 96, 0), (1, 92))
    assert not toolchain.at_least((1, 91, 9), (1, 92)) and not toolchain.at_least((), (1,))


def test_minimum_versions_come_from_the_sources():
    assert toolchain.min_rust() == (1, 92)
    go_line = re.search(r"^go\s+(\S+)", (ROOT / "go" / "go.mod").read_text(), re.MULTILINE).group(1)
    assert toolchain.dotted(toolchain.min_go()) == go_line


@pytest.mark.skipif(shutil.which("cargo") is None, reason="needs cargo")
def test_the_declared_rust_version_covers_every_locked_crate():
    done = subprocess.run(["cargo", "metadata", "--format-version", "1", "--locked", "--offline"],
                          cwd=ROOT / "rust", capture_output=True, text=True, check=False)
    if done.returncode:
        pytest.skip("crates not downloaded here")
    packages = json.loads(done.stdout)["packages"]
    newest = max(toolchain.version_of(p["rust_version"]) for p in packages if p.get("rust_version"))
    assert toolchain.at_least(toolchain.min_rust(), newest), f"a crate needs Rust {toolchain.dotted(newest)}"


def test_install_commands_follow_the_system(monkeypatch):
    monkeypatch.setattr(toolchain, "WINDOWS", False)
    monkeypatch.setattr(toolchain, "MAC", False)
    monkeypatch.setattr(toolchain.shutil, "which", lambda name: f"/usr/bin/{name}")
    assert toolchain.package_manager('ID=linuxmint\nID_LIKE="ubuntu debian"\n') == "apt"
    assert toolchain.package_manager("ID=fedora\n") == "dnf"
    assert toolchain.package_manager('ID="arch"\n') == "pacman"
    assert toolchain.package_manager("ID=nixos\n") == ""
    assert toolchain.install_command("linker", "apt") == "sudo apt install build-essential"
    assert toolchain.install_command("go", "") == "https://go.dev/dl"
    assert "sh.rustup.rs" in toolchain.install_command("rust", "apt")
    assert toolchain.install_command("rust", "winget") == "winget install --id Rustlang.Rustup -e"
    monkeypatch.setattr(toolchain, "WINDOWS", True)
    assert toolchain.package_manager() == "winget"


def _answers(monkeypatch, **versions):
    monkeypatch.setattr(toolchain, "answer", lambda *argv: versions.get(Path(argv[0]).name, ""))


def test_rust_too_old_or_missing(monkeypatch):
    monkeypatch.setattr(toolchain, "WINDOWS", False)
    monkeypatch.setattr(toolchain, "MAC", False)
    monkeypatch.setattr(toolchain.shutil, "which", lambda name: f"/usr/bin/{name}")
    _answers(monkeypatch, rustc="rustc 1.96.0", cargo="cargo 1.96.0")
    assert toolchain.check_rust().ok
    _answers(monkeypatch, rustc="rustc 1.85.0", cargo="cargo 1.85.0")
    old = toolchain.check_rust()
    assert not old.ok and old.required and old.fix == "rustup update stable"
    _answers(monkeypatch)
    missing = toolchain.check_rust()
    assert not missing.ok and missing.found == "" and "sh.rustup.rs" in missing.fix


def test_go_is_optional_and_fetches_its_own_newer_version(monkeypatch):
    monkeypatch.setattr(toolchain, "min_go", lambda: (1, 27))
    _answers(monkeypatch, go="go version go1.24.2 linux/amd64")
    fetches = toolchain.check_go()
    assert fetches.ok and not fetches.required and "diunduh Go sendiri" in fetches.why
    _answers(monkeypatch, go="go version go1.19 linux/amd64")
    assert not toolchain.check_go().ok
    _answers(monkeypatch)
    assert not toolchain.check_go().ok and not toolchain.check_go().required


def test_too_little_room_to_build(monkeypatch):
    monkeypatch.setattr(toolchain, "free_gb", lambda folder: 0.4)
    room = toolchain.check_build_space()
    assert not room.ok and room.required and "0.4 GB" in room.found


# ── scripts/setup.py ─────────────────────────────────────────────────────────────────────────────────

def test_setup_check_only_reports(monkeypatch, capsys):
    bad = toolchain.Check("Rust (cargo)", "", "1.92", False, True, "inti", "rustup")
    monkeypatch.setattr(sys, "argv", ["setup.py", "--check"])
    monkeypatch.setattr(toolchain, "checks", lambda: [bad])
    monkeypatch.setitem(sys.modules, "toolchain", toolchain)
    monkeypatch.setattr(setup, "make_venv", lambda uv: pytest.fail("--check made a .venv"))
    assert setup.main() == 1
    assert "pasang: rustup" in capsys.readouterr().out


def test_a_half_made_venv_is_removed(monkeypatch, tmp_path, capsys):
    venv = tmp_path / ".venv"
    monkeypatch.setattr(setup, "VENV", venv)
    monkeypatch.setattr(setup, "run", lambda argv, env=None: venv.mkdir() or 1)
    assert setup.make_venv(None) is False
    assert not venv.exists(), "the next start would skip setup on a .venv without Python"
    assert "venv" in capsys.readouterr().out


def test_setup_without_rust_skips_the_build_and_says_what_is_missing(monkeypatch, capsys):
    bad = toolchain.Check("Rust (cargo)", "", "1.92", False, True, "inti", "rustup")
    monkeypatch.setattr(sys, "argv", ["setup.py", "--gpu", "off"])
    monkeypatch.setattr(toolchain, "checks", lambda: [bad])
    monkeypatch.setitem(sys.modules, "toolchain", toolchain)
    monkeypatch.setattr(setup, "make_venv", lambda uv: True)
    monkeypatch.setattr(setup, "install_packages", lambda uv: True)
    monkeypatch.setattr(setup, "build_parts", lambda: pytest.fail("built without Rust"))
    assert setup.main() == 1
    out = capsys.readouterr().out
    assert "Rust (cargo) (rustup)" in out and "setup" in out


# ── the launchers ────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.skipif(not Path("/bin/bash").exists(), reason="needs bash")
def test_linux_launcher_checks_tools_before_any_venv(tmp_path):
    for part in ("linux.sh", "scripts/toolchain.py", "rust/Cargo.toml", "go/go.mod"):
        (tmp_path / part).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / part, tmp_path / part)
    done = subprocess.run(["bash", str(tmp_path / "linux.sh"), "check"], capture_output=True, text=True,
                          timeout=120, check=False)
    assert "Alat untuk membangun dan menjalankan SquidWings" in done.stdout, done.stderr
    assert "Rust (cargo)" in done.stdout and not (tmp_path / ".venv").exists()


def test_windows_launcher_jumps_only_to_labels_it_has():
    text = (ROOT / "windows.bat").read_text(encoding="utf-8")
    labels = {m.lower() for m in re.findall(r"^:(\w+)", text, re.MULTILINE)}
    targets = {m.lower() for m in re.findall(r"(?:goto|call) :?(\w+)", text, re.IGNORECASE)} - {"eof"}
    assert targets <= labels, f"missing labels: {targets - labels}"
    assert "launch.py prepare" in text and "errorlevel 4" in text and "scripts\\toolchain.py" in text
