"""A small Chrome DevTools Protocol client: list a browser's targets and talk to one of them.

Each action opens its own connection and closes it after, so nothing is held between the assistant's turns
except the Chrome process itself. Cross-site iframes run as their own targets (``type == "iframe"``) and are
reached the same way.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import urllib.request
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any

import websockets

CALL_SECONDS = 30.0


class CdpError(RuntimeError):
    """Chrome refused a command or did not answer in time."""


@dataclass(frozen=True)
class Target:
    id: str
    type: str
    url: str
    title: str
    ws: str
    parent: str = ""


def _get(port: int, path: str, timeout: float = 5.0) -> Any:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


async def targets(port: int, timeout: float = 5.0) -> list[Target]:
    rows = await asyncio.to_thread(_get, port, "/json/list", timeout)
    return [Target(r.get("id", ""), r.get("type", ""), r.get("url", ""), r.get("title", ""), r.get("webSocketDebuggerUrl", ""),
                   r.get("parentId", "")) for r in rows if r.get("webSocketDebuggerUrl")]


async def new_page(port: int, url: str = "about:blank") -> Target:
    request = urllib.request.Request(f"http://127.0.0.1:{port}/json/new?{url}", method="PUT")

    def put() -> Any:
        with urllib.request.urlopen(request, timeout=5) as response:
            return json.loads(response.read().decode("utf-8"))

    r = await asyncio.to_thread(put)
    return Target(r["id"], r.get("type", "page"), r.get("url", ""), r.get("title", ""), r["webSocketDebuggerUrl"])


class Connection:
    """One open DevTools connection to a target. Events are kept so a caller can wait for one."""

    def __init__(self, socket: Any) -> None:
        self._socket = socket
        self._next = 0
        self.events: list[dict[str, Any]] = []

    async def call(self, method: str, timeout: float = CALL_SECONDS, **params: Any) -> dict[str, Any]:
        self._next += 1
        ident = self._next
        await self._socket.send(json.dumps({"id": ident, "method": method, "params": params}))
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            left = deadline - loop.time()
            if left <= 0:
                raise CdpError(f"Chrome tidak menjawab {method} dalam {timeout:.0f} detik.")
            message = json.loads(await asyncio.wait_for(self._socket.recv(), left))
            if message.get("id") == ident:
                if "error" in message:
                    raise CdpError(f"{method}: {message['error'].get('message', message['error'])}")
                result: dict[str, Any] = message.get("result", {})
                return result
            if "method" in message:
                self.events.append(message)

    async def wait_event(self, method: str, timeout: float) -> dict[str, Any] | None:
        """The first ``method`` event (one already received counts), or None after ``timeout`` seconds."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            for event in self.events:
                if event.get("method") == method:
                    self.events.remove(event)
                    return event
            left = deadline - loop.time()
            if left <= 0:
                return None
            with contextlib.suppress(TimeoutError):
                message = json.loads(await asyncio.wait_for(self._socket.recv(), left))
                if "method" in message:
                    self.events.append(message)

    async def evaluate(self, expression: str, timeout: float = CALL_SECONDS) -> Any:
        result = await self.call("Runtime.evaluate", timeout=timeout, expression=expression, returnByValue=True,
                                 awaitPromise=True)
        if "exceptionDetails" in result:
            detail = result["exceptionDetails"]
            thrown = detail.get("exception") or {}
            raise CdpError(str(thrown.get("description") or detail.get("text") or "skrip halaman gagal")[:300])
        remote = result.get("result")
        if not isinstance(remote, dict):
            raise CdpError("Chrome tidak mengembalikan hasil skrip.")
        return remote.get("value")


@contextlib.asynccontextmanager
async def connect(target: Target) -> AsyncIterator[Connection]:
    async with websockets.connect(target.ws, max_size=64 * 1024 * 1024, open_timeout=10) as socket:
        yield Connection(socket)
