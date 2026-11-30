"""Studio history page: every video project from every chat, newest first, each opened in its own chat."""

from __future__ import annotations

import os
from pathlib import Path

from addons.studio import library, studio_doc
from brain.utils import shared_files, workspace_context

HYPERFRAMES = '<div data-composition-id="main" data-width="1920" data-height="1080"><h1 id="judul">Halo</h1></div>'


def _touch(path: Path, when: float) -> None:
    os.utime(path, (when, when))


def _chats() -> tuple[Path, Path]:
    named = workspace_context.session_workspace("sess-aaa111aaa111")
    named = workspace_context.name_session_folder("sess-aaa111aaa111", "web", "Promo kopi") or named
    legacy = workspace_context.session_workspace("sess-bbb222bbb222")
    return named, legacy


def test_history_lists_videos_from_every_chat_newest_first() -> None:
    named, legacy = _chats()
    studio_doc.save(named, "promo", studio_doc.template(1080, 1920, 30, 12.0, "Promo"))
    out = studio_doc.folder(named, "promo") / "out"
    out.mkdir()
    (out / "promo-1.mp4").write_bytes(b"fake mp4")
    shared_files.add(named, "studio/promo/out/promo-1.mp4")
    video = legacy / "video" / "antre"
    video.mkdir(parents=True)
    (video / "index.html").write_text(HYPERFRAMES, encoding="utf-8")
    page = legacy / "situs"
    page.mkdir()
    (page / "index.html").write_text("<h1>Bukan video</h1>", encoding="utf-8")
    _touch(studio_doc.doc_path(named, "promo"), 1_000)
    _touch(video / "index.html", 2_000)

    items = library.projects({"sess-bbb222bbb222": "Antrean rumah sakit"})

    assert [(i["kind"], i["project"]) for i in items] == [("hyperframes", "video/antre"), ("studio", "promo")]
    code, studio = items
    assert code["session"] == "sess-bbb222bbb222" and code["chat"] == "Antrean rumah sakit" and code["render_url"] == ""
    assert studio["session"] == "sess-aaa111aaa111" and studio["chat"] == "Promo kopi"
    assert (studio["width"], studio["height"], studio["duration"]) == (1080, 1920, 12.0)
    assert studio["render_url"].endswith("/files/studio/promo/out/promo-1.mp4")


def test_a_folder_its_id_no_longer_leads_to_is_left_out() -> None:
    _chats()
    orphan = workspace_context.SESSIONS_ROOT / "[web] Chat yang dihapus"
    orphan.mkdir(parents=True)
    (orphan / workspace_context.ID_FILE).write_text("sess-ccc333ccc333", encoding="utf-8")
    studio_doc.save(orphan, "lama", studio_doc.template())

    assert all(i["project"] != "lama" for i in library.projects())
    # Listing never makes a folder for the forgotten id.
    assert not (workspace_context.SESSIONS_ROOT / "sess-ccc333ccc333").exists()


def test_the_history_endpoint_and_page() -> None:
    from fastapi.testclient import TestClient

    from web.server import app

    named, _ = _chats()
    studio_doc.save(named, "intro", studio_doc.template())
    client = TestClient(app, client=("127.0.0.1", 50000))
    listed = client.get("/api/studio-library").json()["projects"]
    assert [(i["session"], i["project"], i["chat"]) for i in listed] == [("sess-aaa111aaa111", "intro", "Promo kopi")]
    page = client.get("/studio?embed=1").text
    assert 'id="library"' in page and 'id="open-library"' in page
