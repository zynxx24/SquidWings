"""Big files to Telegram: a page next to a video still opens as an app, the app card no longer blocks the
file, a file over the bot's limit is zipped and otherwise gets a download link, and a local Bot API
server lifts the limits. Offline: Telegram and the public pages are replaced."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from brain.agent import team_orchestrator, team_outputs
from brain.agent.team_orchestrator import TeamOrchestrator, TeamRun, TeamStore
from brain.agent.team_outputs import FileTooLargeError
from brain.utils import app_links, shared_files
from tests.test_telegram_messages import FakeOrchestrator


def _big(path: Path, mb: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.truncate(mb * 1024 * 1024)
    return path


def test_a_page_next_to_big_files_opens_with_what_it_uses(tmp_path: Path) -> None:
    site = tmp_path / "chat"
    (site / "css").mkdir(parents=True)
    (site / "index.html").write_text('<link href="css/a.css" rel="stylesheet"><video src="media/demo.mp4"></video>'
                                     '<script type="module">import "./app.js"</script>', encoding="utf-8")
    (site / "css" / "a.css").write_text("body{background:url('../img/bg.png')}", encoding="utf-8")
    (site / "app.js").write_text("console.log(1)", encoding="utf-8")
    _big(site / "img" / "bg.png", 1)
    video = _big(site / "media" / "demo.mp4", 40)         # used by the page: kept, whatever its size
    _big(site / "backup.zip", 60)                         # not used: left behind (was a refusal at 30 MB)
    _big(site / "rekaman" / "mentah.mov", 30)
    token = app_links.publish(site / "index.html")
    for kept in ("index.html", "css/a.css", "app.js", "img/bg.png", "media/demo.mp4"):
        assert app_links.resolve(token, kept) is not None, kept
    assert app_links.resolve(token, "backup.zip") is None and app_links.resolve(token, "rekaman/mentah.mov") is None
    frozen = app_links.resolve(token, "media/demo.mp4")
    assert frozen is not None and os.stat(frozen).st_ino == os.stat(video).st_ino, "a big file is a hard link, no extra disk"


def test_a_download_link_downloads_under_its_name(tmp_path: Path) -> None:
    file = _big(tmp_path / "laporan.pdf", 1)
    token = app_links.publish_file(file)
    response = app_links.response(token, "laporan.pdf")
    assert 'attachment; filename="laporan.pdf"' in response.headers["content-disposition"]   # type: ignore[attr-defined]


class FakeTelegram:
    """httpx.AsyncClient for Telegram: records each upload."""

    sent: list[tuple[str, str, int]] = []

    def __init__(self, *_: Any, **__: Any) -> None:
        pass

    async def __aenter__(self) -> FakeTelegram:
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    async def post(self, url: str, data: Any = None, files: Any = None, json: Any = None) -> Any:
        name, handle = next(iter(files.values()))
        FakeTelegram.sent.append((url, name, len(handle.read())))

        class Response:
            status_code = 200

        return Response()


@pytest.fixture
def telegram(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, int]]:
    FakeTelegram.sent = []
    monkeypatch.setattr(team_outputs.httpx, "AsyncClient", FakeTelegram)
    monkeypatch.setattr(team_outputs.credentials, "get", lambda key: {"telegram_bot_token": "1:x", "telegram_chat_id": "42"}.get(key, ""))
    return FakeTelegram.sent


async def test_a_file_over_the_limit_is_zipped_or_refused(tmp_path: Path, telegram: list[tuple[str, str, int]],
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(team_outputs, "upload_limit", lambda: 1024 * 1024)
    page = tmp_path / "besar.html"
    page.write_text("<p>" + "baris yang berulang " * 200_000 + "</p>", encoding="utf-8")   # about 4 MB
    note = await team_outputs.send_file(page, "42")
    assert telegram[-1][1] == "besar.html.zip" and telegram[-1][2] < 1024 * 1024 and "dikompres" in note
    assert not (tmp_path / "besar.html.zip").exists(), "the temporary zip is removed"
    video = _big(tmp_path / "film.mp4", 2)
    with pytest.raises(FileTooLargeError):
        await team_outputs.send_file(video, "42")


def test_a_local_bot_api_server_lifts_the_limits(monkeypatch: pytest.MonkeyPatch) -> None:
    values = {"telegram_api_url": ""}
    monkeypatch.setattr(team_outputs.credentials, "get", lambda key: values.get(key, ""))
    assert team_outputs.upload_limit() == 50 * 2**20 and team_outputs.download_limit() == 20 * 2**20
    assert team_outputs._bot("1:x", "sendDocument") == "https://api.telegram.org/bot1:x/sendDocument"
    values["telegram_api_url"] = "http://127.0.0.1:8081/"
    assert team_outputs.upload_limit() == 2000 * 2**20 and team_outputs.download_limit() == 2000 * 2**20
    assert team_outputs._bot("1:x", "sendDocument") == "http://127.0.0.1:8081/bot1:x/sendDocument"


@pytest.fixture
def manager(tmp_path: Path) -> TeamOrchestrator:
    return TeamOrchestrator(FakeOrchestrator(), TeamStore(tmp_path / "teams"))  # type: ignore[arg-type]


def _shared(tmp_path: Path, name: str, mb: int = 0) -> tuple[Path, TeamRun]:
    workspace = tmp_path / "ws"
    path = _big(workspace / name, mb) if mb else workspace / name
    if not mb:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<h1>Hai</h1>", encoding="utf-8")
    shared_files.add(workspace, name)
    run = TeamRun(id="run1", team_id="t", task="x")
    return workspace, run


async def test_a_page_that_cannot_be_an_app_is_still_sent(manager: TeamOrchestrator, tmp_path: Path,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    workspace, run = _shared(tmp_path, "halaman.html")
    manager._workspaces[run.id] = workspace
    sent: list[str] = []

    async def no_app(path: Path, chat_id: str) -> None:
        raise ValueError("tidak ada alamat publik")

    async def fake_send(path: Path, chat_id: str = "", caption: str = "") -> str:
        sent.append(path.name)
        return path.name

    monkeypatch.setattr(manager, "_send_app", no_app)
    monkeypatch.setattr(team_orchestrator, "send_file", fake_send)
    note = await manager._send_run_files(run, "42", ["halaman.html"])
    assert sent == ["halaman.html"] and "1 file terkirim" in note


async def test_too_big_even_zipped_gets_a_download_card(manager: TeamOrchestrator, tmp_path: Path,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    workspace, run = _shared(tmp_path, "film.mp4", mb=1)
    manager._workspaces[run.id] = workspace
    cards: list[dict[str, Any]] = []

    async def too_big(path: Path, chat_id: str = "", caption: str = "") -> str:
        raise FileTooLargeError("terlalu besar")

    async def link(path: Path) -> str:
        return "https://contoh.test/a/token/film.mp4"

    async def fake_rich(parts: list[str], chat_id: str = "", **options: Any) -> int:
        cards.append({"text": parts[0], **options})
        return 1

    monkeypatch.setattr(team_orchestrator, "send_file", too_big)
    monkeypatch.setattr(manager.pages, "publish_download", link)
    monkeypatch.setattr(team_orchestrator, "send_rich", fake_rich)
    note = await manager._send_run_files(run, "42", ["film.mp4"])
    assert "1 file terkirim" in note
    assert cards and cards[0]["buttons"][0]["url"].endswith("/film.mp4") and "Unduh" in cards[0]["buttons"][0]["label"]


def test_sending_an_old_file_again_counts(tmp_path: Path) -> None:
    """Live bug: "kirim lagi undangan-makan.html" shared an old, unchanged file; the run saw no new file, so
    neither the document nor its app card (the web app button) reached Telegram."""
    import time

    workspace = tmp_path / "ws"
    workspace.mkdir()
    page = workspace / "undangan-makan.html"
    page.write_text("<h1>Undangan</h1>", encoding="utf-8")
    os.utime(page, (time.time() - 3600, time.time() - 3600))
    shared_files.add(workspace, "undangan-makan.html")            # an earlier run shared it
    before = set(shared_files.shared(workspace))
    started = time.time()
    assert TeamOrchestrator._new_shares(workspace, before, started) == [], "nothing shared yet in this run"
    time.sleep(0.01)
    shared_files.add(workspace, "undangan-makan.html")            # this run shares it again
    assert TeamOrchestrator._new_shares(workspace, before, started) == ["undangan-makan.html"]
    assert shared_files.shared(workspace) == ["undangan-makan.html"], "listed once"


def test_dead_local_links_leave_telegram_messages() -> None:
    from brain.agent.telegram_format import compose

    answer = ("File HTML undangan sudah dikirim.\n\n"
              "[Unduh File HTML Undangan](/api/session/team-f0c47198005d/files/undangan-makan.html)\n\n"
              "[Buka aplikasi](/a/Lij3MqnRoF6Kj8/undangan-makan.html)\n\nSumber: [contoh](https://contoh.test)")
    html = "".join(compose(answer).parts)
    assert "Buka aplikasi" not in html and "Unduh File HTML" not in html
    assert 'href="https://contoh.test"' in html and "sudah dikirim" in html
