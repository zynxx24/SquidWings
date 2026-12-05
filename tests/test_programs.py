"""Programs installed without sudo: the checked GitHub download, the toolkit routes, and the agent's
``sudo apt install`` answered without a password."""

from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from brain.utils import release_fetch, toolkit


def test_the_cloudflared_build_follows_the_system() -> None:
    assert release_fetch.cloudflared_asset("linux", "x86_64") == "cloudflared-linux-amd64"
    assert release_fetch.cloudflared_asset("linux", "aarch64") == "cloudflared-linux-arm64"
    assert release_fetch.cloudflared_asset("darwin", "arm64") == "cloudflared-darwin-arm64.tgz"
    assert release_fetch.cloudflared_asset("win32", "AMD64") == "cloudflared-windows-amd64.exe"
    assert release_fetch.cloudflared_asset("win32", "ARM64") == "", "Cloudflare builds no Windows arm64"
    assert release_fetch.cloudflared_asset("linux", "mips") == ""


def _github(assets: list[dict[str, Any]], payload: bytes) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "api.github.com":
            return httpx.Response(200, json={"tag_name": "2026.12.0", "assets": assets})
        return httpx.Response(200, content=payload)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_only_a_build_matching_githubs_sha256_is_kept(tmp_path: Path) -> None:
    payload = b"\x7fELF cloudflared"
    good = {"name": "cloudflared-linux-amd64", "browser_download_url": "https://github.com/x/cf",
            "digest": "sha256:" + hashlib.sha256(payload).hexdigest()}
    with _github([good], payload) as client:
        release = release_fetch.latest("cloudflare/cloudflared", "cloudflared-linux-amd64", client)
        assert release.tag == "2026.12.0" and release_fetch.download(release, client) == payload
    with _github([good], b"tampered") as client, pytest.raises(release_fetch.FetchError, match="SHA-256"):
        release_fetch.download(release, client)
    unlisted = {**good, "digest": None}
    with _github([unlisted], payload) as client, pytest.raises(release_fetch.FetchError, match="SHA-256"):
        release_fetch.latest("cloudflare/cloudflared", "cloudflared-linux-amd64", client)
    with _github([], payload) as client, pytest.raises(release_fetch.FetchError, match="tidak punya"):
        release_fetch.latest("cloudflare/cloudflared", "cloudflared-linux-amd64", client)


def test_the_program_is_placed_whole_and_runnable(tmp_path: Path) -> None:
    target = release_fetch.place(b"first", "cloudflared", tmp_path)
    assert target.read_bytes() == b"first" and target.stat().st_mode & 0o111
    release_fetch.place(b"second", "cloudflared", tmp_path)
    assert target.read_bytes() == b"second" and sorted(p.name for p in tmp_path.iterdir()) == ["cloudflared"]


def test_the_macos_archive_gives_only_the_program(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in (("../../evil", b"x"), ("pkg/cloudflared", b"binary")):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    assert release_fetch.unpack_tgz(buffer.getvalue(), "cloudflared") == b"binary"
    with pytest.raises(release_fetch.FetchError):
        release_fetch.unpack_tgz(buffer.getvalue(), "missing")


@pytest.mark.parametrize(("command", "keys"), [
    ("sudo apt-get update && sudo apt-get install -y tesseract-ocr", ["tesseract"]),
    ("which tesseract || sudo apt-get update && sudo apt-get install -y tesseract-ocr", ["tesseract"]),
    ("sudo apt install cloudflared jq", ["cloudflared", "jq"]),
    ("sudo pacman -S --noconfirm jq", ["jq"]),
    ("sudo snap install cloudflared", ["cloudflared"]),
    ("sudo apt install php-xml", []),
    ("sudo apt install -y nginx jq", []),
    ("sudo apt install ./x.deb", []),
    ("sudo systemctl start mysql", []),
    ("sudo rm -rf /x; sudo apt install jq", []),
])
def test_system_installs_of_known_programs_are_recognised(command: str, keys: list[str]) -> None:
    assert toolkit.from_system_install(command) == keys


def test_cloudflared_installs_from_the_checked_download(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    placed = tmp_path / "cloudflared"
    monkeypatch.setattr(release_fetch, "install_cloudflared", lambda: (placed, "2026.12.0"))
    program = toolkit.BY_KEY["cloudflared"]
    monkeypatch.setitem(toolkit.BY_KEY, "cloudflared", toolkit.Program(
        program.key, program.label, program.purpose, lambda: toolkit.Found("2026.12.0", str(placed)),
        program.installs, program.manual))
    result = toolkit.install("cloudflared")
    assert result["ok"] and result["version"] == "2026.12.0" and "GitHub" in result["command"]
    assert "SHA-256" in toolkit.install_hint("cloudflared")


async def test_the_agents_sudo_apt_install_needs_no_password(monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.utils import host_sudo, web_terminal
    from tools.command_prompt import run_command_tool

    installed: list[str] = []
    monkeypatch.setattr(toolkit, "can_install", lambda key: True)
    monkeypatch.setattr(toolkit, "install", lambda key: installed.append(key) or {"ok": True, "key": key, "version": "5.5"})
    program = toolkit.BY_KEY["tesseract"]
    monkeypatch.setitem(toolkit.BY_KEY, "tesseract", toolkit.Program(program.key, program.label, program.purpose,
                                                                    lambda: None, program.installs, program.manual))
    monkeypatch.setattr(host_sudo, "ready", lambda: pytest.fail("no sudo for a program the toolkit installs"))
    web_terminal.enable(False)
    result = await run_command_tool.execute_command("which tesseract || sudo apt-get update && sudo apt-get install -y tesseract-ocr")
    assert result["success"] and installed == ["tesseract"] and "without sudo" in result["note"]
    refused = await run_command_tool.execute_command("sudo cloudflared service install")
    assert refused["blocked"] and "preview_url" in refused["error"]


async def test_program_install_takes_apt_names_and_reports_what_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    from tools.toolbox import program_tools

    monkeypatch.setattr(toolkit, "install", lambda key: {"ok": True, "key": key, "version": "1.7"})
    program = toolkit.BY_KEY["jq"]
    monkeypatch.setitem(toolkit.BY_KEY, "jq", toolkit.Program(program.key, program.label, program.purpose,
                                                              lambda: None, program.installs, program.manual))
    assert (await program_tools.program_install("jq"))["results"] == [{"ok": True, "key": "jq", "version": "1.7"}]
    monkeypatch.setitem(toolkit.BY_KEY, "tesseract", toolkit.Program("tesseract", "T", "", lambda: toolkit.Found("5.3", "PATH"),
                                                                     (), ""))
    done = await program_tools.program_install("tesseract-ocr")
    assert done["ok"] and done["results"][0]["note"] == "sudah terpasang"
    assert (await program_tools.program_install("nginx"))["ok"] is False


def test_forma_installs_from_npm_runs_in_the_sandbox_and_stays_current():
    """The forma skill needs its engine: program_install fetches it from npm, the sandbox sees it, and the
    daily tool check upgrades it the way it upgrades aislop."""
    import inspect

    from brain.security import sandbox
    from tools.code_intel import tool_updates

    forma = toolkit.BY_KEY["forma"]
    assert forma.installs == (("npm", ("npm", "install", "-g", "forma-3d@latest")),) and forma.optional
    assert "forma" in sandbox._USER_TOOLS
    assert tool_updates.FORMA_PACKAGE == "forma-3d"
    assert 'latest_npm(FORMA_PACKAGE)' in inspect.getsource(tool_updates.run_check)
