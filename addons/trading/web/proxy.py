"""Sends the trading page's API calls from the web app to the port-80 trading server while it runs.

The MT4 EA posts prices, the account and bars to the trading server on port 80 (MT4 reaches no other port), so that
process holds the EA's state. The web app behind the gateway, the address a phone opens through the tunnel, is
another process: its own bridge never hears from the EA, so a page opened there said "not connected" and stopped
before loading anything. While the trading server answers, ``/api/mt5/*`` and ``/api/quant/*`` go to it instead.

This middleware sits inside the web app's own checks (host, rate limit, access PIN in ``WebSecurityMiddleware``), so
they still run first. The headers that tell where a request came from go along, and a request from another machine
always carries one, so the trading server's own rule applies unchanged: orders and training controls from outside
this machine need the trading token. Without the trading server the web app answers itself, as before.
Cookies stay on their own side both ways: the browser's are not sent to the trading server, and the trading server's
are not sent back. It gives a call that came without a cookie a new session cookie; passed on, that replaced the
browser's session on every call, and each new one took one of the web app's ten sessions until a phone was refused.
``TRADING_PROXY=off`` keeps every call in the web app (the test suite sets it).
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import httpx

URL = "http://127.0.0.1"                       # `python main.py trading`; MT4 reaches port 80 only
PREFIXES = ("/api/mt5/", "/api/quant/")
PASSED = {b"content-type", b"accept", b"x-mt5-token", b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto",
          b"forwarded", b"x-real-ip", b"cf-connecting-ip", b"cf-ray"}
FORWARDED = {b"x-forwarded-for", b"forwarded", b"x-real-ip", b"cf-connecting-ip"}
MARK = b"x-squidwings-proxied"                 # never forwarded twice (a web app that listens on port 80 itself)
DROPPED = {"content-encoding", "content-length", "transfer-encoding", "connection", "keep-alive",
           "server", "date",                       # this server sends its own; a second copy is noise
           "set-cookie"}                           # the trading server's cookies are for itself (see the module note)
PROBE_TTL_S = 5.0
TIMEOUT = httpx.Timeout(180.0, connect=1.0)    # an analysis or a training start can take a while; a dead port cannot


async def server_running(base: str = URL, transport: httpx.AsyncBaseTransport | None = None) -> bool:
    """True when the standalone trading server (the one holding the EA's data) answers."""
    try:
        async with httpx.AsyncClient(timeout=0.8, transport=transport) as client:
            resp = await client.get(f"{base}/trading")
    except httpx.HTTPError:
        return False
    return resp.status_code == 200 and "/static/trading/trading.js" in resp.text


def _is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "::1", "localhost") or host.startswith("127.")


class TradingServerProxy:
    """ASGI middleware; ``transport`` is for tests."""

    def __init__(self, app: Any, base: str = URL, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.app, self.base, self.transport = app, base, transport
        self._up: tuple[float, bool] = (0.0, False)

    async def _running(self) -> bool:
        if os.getenv("TRADING_PROXY", "on").strip().lower() == "off":
            return False
        checked, up = self._up
        if time.monotonic() - checked > PROBE_TTL_S:
            up = await server_running(self.base, self.transport)
            self._up = (time.monotonic(), up)
        return up

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or not path.startswith(PREFIXES)
                or any(name == MARK for name, _ in scope.get("headers", [])) or not await self._running()):
            await self.app(scope, receive, send)
            return
        if "/../" in path or path.endswith("/..") or "//" in path:
            await _reply(send, 400, b'{"detail": "Alamat tidak sah."}')
            return
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        headers = [(name, value) for name, value in scope.get("headers", []) if name in PASSED]
        client = (scope.get("client") or ("", 0))[0]
        if not _is_loopback(client) and not any(name in FORWARDED for name, _ in headers):
            headers.append((b"x-forwarded-for", client.encode()))      # another machine stays another machine
        headers.append((MARK, b"1"))
        query = scope.get("query_string", b"").decode()
        target = f"{self.base}{path}{'?' + query if query else ''}"
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, transport=self.transport) as http:
                resp = await http.request(scope["method"], target, content=body,
                                          headers=[(k.decode(), v.decode()) for k, v in headers])
        except httpx.HTTPError as exc:
            self._up = (0.0, False)
            detail = f"Server trading (port 80) tidak menjawab: {type(exc).__name__}. Muat ulang halaman sebentar lagi."
            await _reply(send, 502, json.dumps({"detail": detail}).encode())
            return
        out = [(k.encode(), v.encode()) for k, v in resp.headers.items() if k.lower() not in DROPPED]
        await _reply(send, resp.status_code, resp.content, out)


async def _reply(send: Any, status: int, body: bytes, headers: list[tuple[bytes, bytes]] | None = None) -> None:
    headers = headers if headers is not None else [(b"content-type", b"application/json")]
    await send({"type": "http.response.start", "status": status,
                "headers": [*headers, (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})
