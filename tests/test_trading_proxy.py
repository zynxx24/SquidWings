"""The web app sends the trading page's API calls to the port-80 trading server (which holds the EA's data)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, Request

from addons.trading.web.proxy import TradingServerProxy

PAGE = '<script src="/static/trading/trading.js"></script>'


@pytest.fixture(autouse=True)
def forwarding_on(monkeypatch):
    monkeypatch.setenv("TRADING_PROXY", "on")             # the suite turns it off; these tests use a fake server


def make(up: bool = True, dies: bool = False) -> tuple[TradingServerProxy, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/trading":
            return httpx.Response(200 if up else 404, text=PAGE)
        if dies:
            raise httpx.ConnectError("refused", request=request)
        seen.append(request)
        return httpx.Response(200, json={"where": "port80", "body": request.content.decode()})

    local = FastAPI()

    @local.api_route("/api/{rest:path}", methods=["GET", "POST"])
    async def here(rest: str, request: Request) -> dict[str, str]:
        return {"where": "local"}

    return TradingServerProxy(local, base="http://port80", transport=httpx.MockTransport(upstream)), seen


def call(app: TradingServerProxy, method: str, path: str, client: str = "127.0.0.1", **kw: object) -> httpx.Response:
    async def go() -> httpx.Response:
        transport = httpx.ASGITransport(app=app, client=(client, 5000))
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as http:
            return await http.request(method, path, **kw)  # type: ignore[arg-type]
    return asyncio.run(go())


def test_the_trading_api_goes_to_the_trading_server_with_its_token_and_body():
    app, seen = make()
    resp = call(app, "POST", "/api/quant/candle/control?symbol=XAUUSD", json={"action": "save"},
                headers={"X-MT5-Token": "abc", "Cookie": "sw_access=secret"})
    assert resp.json()["where"] == "port80" and json.loads(resp.json()["body"]) == {"action": "save"}
    sent = seen[-1]
    assert sent.url.query == b"symbol=XAUUSD" and sent.headers["x-mt5-token"] == "abc"
    assert "cookie" not in sent.headers, "the web app's cookies stay with the web app"
    assert "x-forwarded-for" not in sent.headers, "this machine stays this machine"


def test_a_request_from_another_machine_stays_one_at_the_trading_server():
    app, seen = make()
    call(app, "GET", "/api/mt5/status", client="203.0.113.9")
    assert seen[-1].headers["x-forwarded-for"] == "203.0.113.9"
    call(app, "GET", "/api/mt5/status", headers={"Cf-Connecting-Ip": "198.51.100.7"})   # the tunnel, from loopback
    assert seen[-1].headers["cf-connecting-ip"] == "198.51.100.7"


def test_without_the_trading_server_and_outside_the_trading_api_the_web_app_answers():
    down, _ = make(up=False)
    assert call(down, "GET", "/api/mt5/status").json()["where"] == "local"
    up, seen = make()
    assert call(up, "GET", "/api/sessions").json()["where"] == "local"
    assert call(up, "GET", "/api/mt5/status", headers={"X-Squidwings-Proxied": "1"}).json()["where"] == "local"
    assert not seen


def test_odd_paths_are_refused_and_a_dead_server_is_reported():
    app, seen = make()
    assert call(app, "GET", "/api/quant//candle").status_code == 400 and not seen
    dead, _ = make(dies=True)
    resp = call(dead, "GET", "/api/mt5/status")
    assert resp.status_code == 502 and "port 80" in resp.json()["detail"]


def test_the_forwarding_runs_inside_the_web_apps_access_checks():
    source = (Path(__file__).resolve().parents[1] / "web" / "server.py").read_text(encoding="utf-8")
    assert source.index("app.add_middleware(TradingServerProxy)") < source.index("app.add_middleware(\n    WebSecurityMiddleware")


def test_the_switch_keeps_every_call_in_the_web_app(monkeypatch):
    app, seen = make()
    monkeypatch.setenv("TRADING_PROXY", "off")
    assert call(app, "GET", "/api/mt5/status").json()["where"] == "local" and not seen
