"""studio_render: the chat starts, follows and cancels a Studio export through the same job list the Studio page
watches. The engine is replaced by a stand-in here (a real export is checked by test_studio_rust_engine.py)."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any

import pytest

from addons.studio import renderer, studio_doc
from addons.studio.tools import studio_tools as st
from addons.studio.web import studio_api
from brain.utils.workspace_context import set_active_session

CHAT = "chat-studio-render"


@pytest.fixture()
def engine(monkeypatch: pytest.MonkeyPatch) -> threading.Event:
    """A render that ends when the test says so, or when it is cancelled."""
    finish = threading.Event()

    def export(workspace: Path, name: str, *, scale: float, quality: str, gpu: str, job: renderer.Job) -> Path:
        job.progress, job.message = 0.5, f"Merender {quality} {scale}"
        while not finish.wait(0.02):
            if job.cancel.is_set():
                raise renderer.RenderError("Render dibatalkan")
        out = studio_doc.folder(workspace, name) / "out" / f"{name}.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(b"mp4")
        return out

    monkeypatch.setattr(renderer, "export", export)
    set_active_session(CHAT)
    yield finish
    finish.set()
    for job_id in [j.id for j in studio_api.jobs_of(CHAT)]:
        studio_api._render_jobs.pop(job_id, None)


def render(**arguments: Any) -> Any:
    from tools.toolbox.catalog import CATALOG

    return CATALOG["studio_render"].func(**arguments)


def test_a_render_from_the_chat_is_the_one_the_page_shows_and_ends_shared(engine: threading.Event, tmp_path: Path) -> None:
    name = st.studio_create("Promo Kopi", workspace_path=str(tmp_path))["name"]
    folder = str(tmp_path)

    async def chat() -> None:
        started = await render(name=name, quality="small", scale=0.5, workspace_path=folder)
        assert started["ok"] is True and started["state"] in ("queued", "running"), started
        assert "studio_render action=status" in started["next"] and started["project"] == name
        assert [j.id for j in studio_api.jobs_of(CHAT, name)] == [started["id"]], "the Studio page lists it"
        twice = await render(name=name, workspace_path=folder)
        assert twice["id"] == started["id"], "a running render is not started again"
        engine.set()
        done = await render(name=name, action="status", wait=10, workspace_path=folder)
        assert done["state"] == "done" and done["ok"] is True and done["shared"] is True, done
        assert done["file"].endswith(f"{name}.mp4") and "mp4" in done["markdown"]

    asyncio.run(chat())


def test_a_render_can_be_cancelled_and_errors_are_honest(engine: threading.Event, tmp_path: Path) -> None:
    name = st.studio_create("Promo Teh", workspace_path=str(tmp_path))["name"]
    folder = str(tmp_path)

    async def chat() -> None:
        assert (await render(name=name, action="status", workspace_path=folder))["ok"] is False
        started = await render(name=name, workspace_path=folder)
        stopped = await render(action="cancel", job=started["id"], wait=5, workspace_path=folder)
        assert stopped["state"] == "cancelled" and "shared" not in stopped, stopped
        unknown = await render(name="tidak-ada", workspace_path=folder)
        assert unknown["ok"] is False
        wrong = await render(name=name, quality="ultra", workspace_path=folder)
        assert wrong["ok"] is False and "high, normal" in wrong["error"]

    asyncio.run(chat())


def test_the_tool_reaches_the_agent() -> None:
    from tools.toolbox.catalog import CATALOG, match

    assert not CATALOG["studio_render"].read_only and CATALOG["studio_render"].workspace
    assert "studio_render" in match("render video studio saya jadi mp4")
