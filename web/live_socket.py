"""Live pages over a WebSocket: the ``/events`` streams of Grup AI, Tim agent and Studio, carried on ``/ws/live``.

Cloudflare's quick tunnel (the phone link) holds back a streamed HTTP answer until it ends, so a page that listens with
EventSource on the phone hears nothing while an answer is being written; WebSockets pass through at once. The socket
runs the same ``GET .../events`` inside this server, through the whole app with its middleware (host check, rate limit,
access PIN), and sends every event it yields as one message: ``{"event": "message", "data": "<the data line(s)>"}``.

Only paths under ``/api/`` that end in ``/events`` are carried, so the socket cannot be used to fetch anything else.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import MutableMapping
from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()

ALLOWED = re.compile(r"^/api/[A-Za-z0-9_./-]+/events$")
# Headers of the socket request that also make sense on the inner GET (the rest belong to the upgrade).
_PASSED = {"host", "cookie", "origin", "user-agent", "accept-language", "x-forwarded-for", "x-forwarded-proto",
           "x-real-ip", "cf-connecting-ip", "x-router-pin", "x-access-pin"}
CLOSE_REFUSED = 4403
CLOSE_GONE = 4404


def target(raw: str) -> tuple[str, str] | None:
    """The (path, query) a socket asks for, or None when it is not an events stream of this app."""
    parts = urlsplit(raw or "")
    if parts.scheme or parts.netloc or ".." in parts.path or not ALLOWED.match(parts.path):
        return None
    return parts.path, parts.query


class Frames:
    """Server-Sent Events text, cut into events as the bytes come in."""

    def __init__(self) -> None:
        self._buffer = ""

    def feed(self, chunk: str) -> list[dict[str, str]]:
        self._buffer += chunk.replace("\r\n", "\n").replace("\r", "\n")
        events: list[dict[str, str]] = []
        while "\n\n" in self._buffer:
            block, self._buffer = self._buffer.split("\n\n", 1)
            name, data = "message", []
            for line in block.split("\n"):
                if not line or line.startswith(":"):
                    continue
                field, _, value = line.partition(":")
                value = value[1:] if value.startswith(" ") else value
                if field == "event":
                    name = value or "message"
                elif field == "data":
                    data.append(value)
            if data:
                events.append({"event": name, "data": "\n".join(data)})
        return events


@router.websocket("/ws/live")
async def live(websocket: WebSocket) -> None:
    await websocket.accept()
    wanted = target(websocket.query_params.get("path", ""))
    if wanted is None:
        await websocket.close(code=CLOSE_REFUSED, reason="Bukan aliran event halaman ini.")
        return
    path, query = wanted
    gone = asyncio.Event()
    started: dict[str, Any] = {}
    frames = Frames()
    outbox: asyncio.Queue[dict[str, str] | None] = asyncio.Queue()

    scope: dict[str, Any] = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": "GET",
        "scheme": "https" if websocket.url.scheme == "wss" else "http",
        "path": path, "raw_path": path.encode(), "root_path": "", "query_string": query.encode(),
        "headers": [(k, v) for k, v in websocket.scope.get("headers", []) if k.decode("latin-1").lower() in _PASSED]
        + [(b"accept", b"text/event-stream")],
        "client": websocket.scope.get("client"), "server": websocket.scope.get("server"),
        "state": dict(websocket.scope.get("state") or {}),
    }
    if "app" in websocket.scope:
        scope["app"] = websocket.scope["app"]
    asked = False

    async def receive() -> MutableMapping[str, Any]:
        nonlocal asked
        if not asked:
            asked = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await gone.wait()
        return {"type": "http.disconnect"}

    async def send(message: MutableMapping[str, Any]) -> None:
        if message["type"] == "http.response.start":
            started["status"] = message["status"]
            started["type"] = next((v.decode("latin-1") for k, v in message.get("headers", []) if k.lower() == b"content-type"), "")
            started["body"] = b""
            return
        if message["type"] != "http.response.body":
            return
        body = message.get("body", b"")
        if started.get("status") != 200 or not started.get("type", "").startswith("text/event-stream"):
            started["body"] = (started.get("body", b"") + body)[:2000]
            return
        for event in frames.feed(body.decode("utf-8", "replace")):
            await outbox.put(event)

    async def run() -> None:
        try:
            await websocket.app(scope, receive, send)
        finally:
            await outbox.put(None)

    async def forward() -> None:
        while (event := await outbox.get()) is not None:
            await websocket.send_text(json.dumps(event, ensure_ascii=False))

    async def listen() -> None:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            while True:
                await websocket.receive_text()     # the page sends nothing; this only notices it leave

    inner = asyncio.create_task(run())
    sender = asyncio.create_task(forward())
    watcher = asyncio.create_task(listen())
    try:
        await asyncio.wait({sender, watcher}, return_when=asyncio.FIRST_COMPLETED)
    finally:
        gone.set()
        for task in (watcher, sender):
            task.cancel()
        with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
            await asyncio.wait_for(inner, timeout=2)
        if not inner.done():
            inner.cancel()
    if started.get("status", 200) != 200 or (started and not started.get("type", "").startswith("text/event-stream")):
        reason = _reason(started.get("body", b""), started.get("status", 0))
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):
            await websocket.close(code=CLOSE_GONE if started.get("status") == 404 else CLOSE_REFUSED, reason=reason)
        return
    with contextlib.suppress(RuntimeError, WebSocketDisconnect):
        await websocket.close()


def _reason(body: bytes, status: int) -> str:
    """The error the inner GET gave, short enough for a close frame (123 bytes)."""
    try:
        detail = str(json.loads(body).get("detail") or "")
    except (ValueError, AttributeError):
        detail = ""
    return (detail or f"HTTP {status}").encode()[:120].decode("utf-8", "ignore")
