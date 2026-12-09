"""/ws/live carries the pages' /events streams over a WebSocket (the phone link holds streamed HTTP back)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from web import live_socket
from web.live_socket import Frames, target


def _app(guard: bool = False) -> tuple[FastAPI, list[dict[str, Any]]]:
    app = FastAPI()
    seen: list[dict[str, Any]] = []
    app.include_router(live_socket.router)

    @app.get("/api/things/events")
    async def events(n: int = 3) -> StreamingResponse:
        async def generate() -> AsyncIterator[str]:
            yield ": ok\n\n"
            for i in range(n):
                yield f"data: {json.dumps({'i': i})}\n\n"
            yield 'event: doc\ndata: {"stamp": 1}\n\n'
        return StreamingResponse(generate(), media_type="text/event-stream")

    @app.get("/api/missing/events")
    async def missing() -> None:
        raise HTTPException(404, "Grup tidak ditemukan")

    @app.get("/api/secret")
    async def secret() -> dict[str, str]:
        return {"key": "x"}

    if guard:
        @app.middleware("http")
        async def pin(request: Any, call_next: Any) -> Any:
            seen.append({"path": request.url.path, "cookie": request.headers.get("cookie", ""),
                         "client": request.client.host if request.client else ""})
            if "pin=ok" not in request.headers.get("cookie", ""):
                return JSONResponse({"detail": "Masukkan PIN akses dulu."}, status_code=401)
            return await call_next(request)

    return app, seen


def test_frames_cut_events_across_chunks() -> None:
    frames = Frames()
    assert frames.feed(": ok\n\ndata: {\"a\"") == []
    assert frames.feed(": 1}\n\nevent: render\ndata: [1]\ndata: [2]\n\n") == [
        {"event": "message", "data": '{"a": 1}'}, {"event": "render", "data": "[1]\n[2]"}]
    assert frames.feed("retry: 2000\n\n: ping\r\n\r\n") == []


@pytest.mark.parametrize("raw", ["/api/secret", "https://evil.test/api/x/events", "/api/../x/events", "/static/x/events",
                                 "//evil.test/api/x/events", ""])
def test_only_event_streams_of_this_app(raw: str) -> None:
    assert target(raw) is None


def test_target_keeps_the_query() -> None:
    assert target("/api/studio/sessions/s1/events?project=a%20b") == ("/api/studio/sessions/s1/events", "project=a%20b")


def test_events_arrive_as_messages() -> None:
    app, _ = _app()
    with TestClient(app).websocket_connect("/ws/live?path=/api/things/events%3Fn%3D2") as ws:
        got = [json.loads(ws.receive_text()) for _ in range(3)]
    assert got == [{"event": "message", "data": '{"i": 0}'}, {"event": "message", "data": '{"i": 1}'},
                   {"event": "doc", "data": '{"stamp": 1}'}]


def test_other_paths_are_refused() -> None:
    app, _ = _app()
    with TestClient(app).websocket_connect("/ws/live?path=/api/secret") as ws, pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    assert closed.value.code == live_socket.CLOSE_REFUSED


def test_an_error_closes_with_its_reason() -> None:
    app, _ = _app()
    with TestClient(app).websocket_connect("/ws/live?path=/api/missing/events") as ws, pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    assert closed.value.code == live_socket.CLOSE_GONE
    assert closed.value.reason == "Grup tidak ditemukan"


def test_the_middleware_still_guards_the_stream() -> None:
    app, seen = _app(guard=True)
    client = TestClient(app)
    with client.websocket_connect("/ws/live?path=/api/things/events") as ws, pytest.raises(WebSocketDisconnect) as closed:
        ws.receive_text()
    assert closed.value.code == live_socket.CLOSE_REFUSED and "PIN" in closed.value.reason
    with client.websocket_connect("/ws/live?path=/api/things/events", headers={"cookie": "pin=ok"}) as ws:
        assert json.loads(ws.receive_text())["data"] == '{"i": 0}'
    assert seen[-1]["path"] == "/api/things/events" and seen[-1]["cookie"] == "pin=ok" and seen[-1]["client"]


async def test_group_answers_reach_the_socket(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bug on the phone: a member's answer must reach a page that listens over /ws/live."""
    from brain.agent.group_chat import GroupChat, GroupStore
    from brain.utils import workspace_context
    from tests.test_group_chat import PEOPLE, FakeOrchestrator
    from web import group_api

    monkeypatch.setattr(workspace_context, "SESSIONS_ROOT", tmp_path / "sessions")
    chat = GroupChat(FakeOrchestrator({"Rani": ["jual kopi bubuk, Bos"]}), GroupStore(tmp_path / "groups"))  # type: ignore[arg-type]
    group = chat.create({"name": "Toko", "members": PEOPLE})
    app = FastAPI()
    app.state.group_chat = chat
    app.include_router(group_api.router)
    app.include_router(live_socket.router)

    def listen() -> list[dict[str, Any]]:
        with TestClient(app) as client, client.websocket_connect("/ws/live?path=/api/groups/events") as ws:
            client.post(f"/api/groups/{group.id}/messages", json={"text": "jual apa bos"})
            got = []
            while not any(e.get("type") == "message" and e["message"]["sender"] != "user" for e in got):
                got.append(json.loads(json.loads(ws.receive_text())["data"]))
            return got

    events = await asyncio.wait_for(asyncio.to_thread(listen), timeout=20)
    answer = next(e["message"] for e in events if e.get("type") == "message" and e["message"]["sender"] != "user")
    assert answer["text"] == "jual kopi bubuk, Bos"
