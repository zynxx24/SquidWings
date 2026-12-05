"""The daily graphify and aislop update check. Offline: the network and the upgrade commands are replaced."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from brain.utils import release_fetch
from tools.code_intel import tool_updates


@pytest.fixture(autouse=True)
def _no_fetched_programs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The user's own ~/.local/bin never takes part: a cloudflared fetched there is looked for here instead."""
    folder = tmp_path / "user-bin"
    monkeypatch.setattr(release_fetch, "user_bin", lambda: folder)
    return folder


@pytest.mark.parametrize(
    ("latest", "installed", "expected"),
    [
        ("0.19.2", "0.19.1", True),
        ("0.20.0", "0.19.9", True),
        ("0.19.1", "0.19.1", False),
        ("0.19.0", "0.19.1", False),
        (None, "0.19.1", False),        # unknown latest: do nothing
        ("1.0", None, False),           # not installed: do not install here
        ("1.0", "1.0.0", False),        # same release written differently
    ],
)
def test_is_newer_only_when_both_versions_are_known(latest, installed, expected):
    assert tool_updates.is_newer(latest, installed) is expected


def test_disabled_by_env(monkeypatch):
    monkeypatch.setenv("TOOLS_AUTO_UPDATE", "false")
    assert tool_updates.enabled() is False
    assert tool_updates.start_background(Path("/nonexistent/x.json")) is False


def test_check_is_skipped_within_a_day(tmp_path, monkeypatch):
    state = tmp_path / "tool_updates.json"
    state.write_text(json.dumps({"checked_at": 1_000.0, "results": []}), encoding="utf-8")
    called = []
    monkeypatch.setattr(tool_updates, "latest_pypi", lambda *_: called.append("pypi") or "9.9")
    out = tool_updates.run_check(state, now=1_000.0 + 3600)
    assert out["skipped"] is True and called == []


def test_upgrades_only_the_tool_that_is_behind(tmp_path, monkeypatch):
    state = tmp_path / "tool_updates.json"
    monkeypatch.setattr(tool_updates, "latest_pypi", lambda *_: "0.9.99")
    monkeypatch.setattr(tool_updates, "latest_npm", lambda *_: "0.19.1")
    versions = {"graphify": "0.9.91", "aislop": "0.19.1", "hyperframes": "0.19.1", "forma": "0.19.1"}
    monkeypatch.setattr(tool_updates, "installed_version", lambda cmd: versions[cmd])
    monkeypatch.setattr(tool_updates, "_ytdlp_version", lambda: "0.9.99")
    monkeypatch.setattr(tool_updates, "_motlab_version", lambda: "0.19.1")
    monkeypatch.setattr(tool_updates.shutil, "which", lambda name: f"/usr/bin/{name}")
    ran = []

    def fake_upgrade(argv):
        ran.append(argv)
        versions["graphify"] = "0.9.99"
        return True, ""

    monkeypatch.setattr(tool_updates, "_run_upgrade", fake_upgrade)
    out = tool_updates.run_check(state, force=True, now=5.0)
    actions = {r["tool"]: r["action"] for r in out["results"]}
    assert actions == {"graphify": "upgraded", "aislop": "none", "yt-dlp": "none", "hyperframes": "none", "motlab": "none",
                       "forma": "none", "agent-reach": "not installed", "cloudflared": "not installed"}
    assert ran == [["uv", "tool", "upgrade", "graphifyy"]]
    assert json.loads(state.read_text(encoding="utf-8"))["checked_at"] == 5.0


def test_missing_upgrader_is_reported_not_guessed(tmp_path, monkeypatch):
    monkeypatch.setattr(tool_updates, "installed_version", lambda cmd: "0.1.0")
    monkeypatch.setattr(tool_updates.shutil, "which", lambda name: None)
    result = tool_updates._update_one("aislop", "aislop", "0.2.0", ["npm", "install", "-g", "aislop@latest"])
    assert result["action"].startswith("newer version available")


def test_ytdlp_is_upgraded_inside_this_apps_python(tmp_path, monkeypatch):
    """A yt-dlp a few months old stops working on YouTube, so it is kept current where the app runs it."""
    import sys

    monkeypatch.setattr(tool_updates, "latest_pypi", lambda name: "2026.11.1" if name == "yt-dlp" else None)
    monkeypatch.setattr(tool_updates, "latest_npm", lambda *_: None)
    monkeypatch.setattr(tool_updates, "installed_version", lambda cmd: None)
    version = {"now": "2026.1.1"}
    monkeypatch.setattr(tool_updates, "_ytdlp_version", lambda: version["now"])
    ran = []

    def fake_upgrade(argv):
        ran.append(argv)
        version["now"] = "2026.11.1"
        return True, ""

    monkeypatch.setattr(tool_updates, "_run_upgrade", fake_upgrade)
    out = tool_updates.run_check(tmp_path / "state.json", force=True, now=1.0)
    ytdlp = next(r for r in out["results"] if r["tool"] == "yt-dlp")
    assert ytdlp["action"] == "upgraded" and ytdlp["installed_after"] == "2026.11.1"
    assert ran and ran[0][0] in (sys.executable, "uv") and ran[0][-1] == "yt-dlp[default]"


def test_motlab_version_comes_from_its_package_json(tmp_path, monkeypatch):
    """Engines before 0.4 answer --version with an error, so the version is read from the npm package."""
    package = tmp_path / "lib" / "node_modules" / "@motlab" / "cli"
    (package / "bin").mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({"name": "@motlab/cli", "version": "0.3.0"}), encoding="utf-8")
    script = package / "bin" / "motlab.js"
    script.write_text("", encoding="utf-8")
    link = tmp_path / "bin" / "motlab"
    link.parent.mkdir()
    link.symlink_to(script)
    monkeypatch.setattr(tool_updates.shutil, "which", lambda name: str(link) if name == "motlab" else None)
    assert tool_updates._motlab_version() == "0.3.0"
    assert tool_updates.is_newer("0.4.1", tool_updates._motlab_version())


def test_a_fetched_cloudflared_follows_its_releases(tmp_path, monkeypatch, _no_fetched_programs):
    """Only the copy this app fetched is replaced, with bytes checked against GitHub's SHA-256 (release_fetch)."""
    import hashlib

    _no_fetched_programs.mkdir()
    binary = _no_fetched_programs / "cloudflared"
    binary.write_bytes(b"old")
    payload = b"new cloudflared"
    release = release_fetch.Release("2026.12.0", "cloudflared-linux-amd64", "https://example.invalid/cf",
                                    hashlib.sha256(payload).hexdigest())
    monkeypatch.setattr(tool_updates, "installed_version", lambda cmd: "2026.7.2" if binary.read_bytes() == b"old"
                        else "2026.12.0")
    monkeypatch.setattr(release_fetch, "latest", lambda repo, asset, client=None: release)
    monkeypatch.setattr(release_fetch, "download", lambda rel, client=None: payload)
    result = tool_updates._update_cloudflared()
    assert result["action"] == "upgraded" and result["installed_after"] == "2026.12.0"
    assert binary.read_bytes() == payload
    assert tool_updates._update_cloudflared()["action"] == "none", "current: nothing fetched again"
