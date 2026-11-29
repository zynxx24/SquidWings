"""The one-tap login link sent to the owner's Telegram when a tunnel opens."""

from __future__ import annotations

import time

from fastapi.testclient import TestClient

from brain.security import access_gate, web_access

FAR = {"Host": "abc.trycloudflare.com", "X-Forwarded-For": "203.0.113.9"}


def _client() -> TestClient:
    from web.server import app

    return TestClient(app, follow_redirects=False)


def test_a_valid_link_logs_the_phone_in_without_the_pin() -> None:
    web_access.set_public_mode(True)
    try:
        access_gate.set_pin("246810")
        client = _client()
        assert client.get("/api/tunnel", headers=FAR).status_code == 401
        opened = client.get(f"/access/link/{access_gate.link_token()}", headers=FAR)
        assert opened.status_code == 303 and opened.headers["location"] == "/"
        assert access_gate.valid(opened.cookies.get(access_gate.COOKIE))
        client.cookies.set(access_gate.COOKIE, opened.cookies[access_gate.COOKIE])
        assert client.get("/api/tunnel", headers=FAR).status_code == 200
    finally:
        web_access.set_public_mode(False)


def test_forged_expired_and_cookie_tokens_are_refused() -> None:
    web_access.set_public_mode(True)
    try:
        access_gate.set_pin("246810")
        client = _client()
        expired = access_gate.link_token(ttl_s=-5)
        for token in ("9999999999.deadbeef", expired, access_gate.issue(), "nodot"):
            response = client.get(f"/access/link/{token}", headers=FAR)
            assert response.status_code in {401, 429}
            assert access_gate.COOKIE not in response.cookies
    finally:
        web_access.set_public_mode(False)


def test_a_new_pin_kills_links_already_sent() -> None:
    access_gate.set_pin("246810")
    token = access_gate.link_token()
    assert access_gate.link_valid(token)
    access_gate.set_pin("135790")
    assert not access_gate.link_valid(token)
    assert int(token.split(".")[0]) <= time.time() + access_gate.LINK_TTL_S


def test_sending_can_be_switched_off(monkeypatch) -> None:
    from web import server

    sent: list[object] = []
    monkeypatch.setenv("TELEGRAM_ACCESS_LINK", "0")
    monkeypatch.setattr("brain.agent.team_outputs.send_rich", lambda *a, **k: sent.append(a))
    server.send_access_link("https://abc.trycloudflare.com")
    assert sent == []


def test_the_message_carries_a_working_link(monkeypatch) -> None:
    from web import server

    access_gate.set_pin("246810")
    sent: list[dict] = []

    async def fake_send(parts, chat_id="", **kwargs):
        sent.append({"parts": parts, **kwargs})
        return 1

    monkeypatch.setenv("TELEGRAM_ACCESS_LINK", "1")
    monkeypatch.setattr("brain.agent.team_outputs.send_rich", fake_send)
    server.send_access_link("https://abc.trycloudflare.com/")
    url = sent[0]["buttons"][0]["url"]
    assert url.startswith("https://abc.trycloudflare.com/access/link/")
    assert access_gate.link_valid(url.rsplit("/", 1)[1])


def test_remote_pin_off_lets_everyone_in_without_a_pin(monkeypatch) -> None:
    from web.router_api import can_edit

    monkeypatch.setenv("REMOTE_PIN", "off")
    web_access.set_public_mode(True)
    try:
        access_gate.set_pin("246810")
        client = _client()
        assert client.get("/api/tunnel", headers=FAR).status_code == 200

        class Far:
            client = type("C", (), {"host": "203.0.113.9"})()
            headers = {"host": "abc.trycloudflare.com", "x-forwarded-for": "203.0.113.9"}

        assert can_edit(Far(), None)  # type: ignore[arg-type]
        monkeypatch.setenv("REMOTE_PIN", "on")
        assert client.get("/api/tunnel", headers=FAR).status_code == 401
    finally:
        web_access.set_public_mode(False)


def test_with_pins_off_telegram_gets_the_plain_address(monkeypatch) -> None:
    from web import server

    sent: list[dict] = []

    async def fake_send(parts, chat_id="", **kwargs):
        sent.append({"parts": parts, **kwargs})
        return 1

    monkeypatch.setenv("REMOTE_PIN", "off")
    monkeypatch.setenv("TELEGRAM_ACCESS_LINK", "1")
    monkeypatch.setattr("brain.agent.team_outputs.send_rich", fake_send)
    server.send_access_link("https://abc.trycloudflare.com")
    assert sent[0]["buttons"][0]["url"] == "https://abc.trycloudflare.com"
