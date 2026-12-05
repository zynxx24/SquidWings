"""Web pages inside Telegram (Mini Apps): who gets buttons, the owner's proof, and the Terminal from the phone."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any
from urllib.parse import urlencode

import pytest

from brain.config import credentials
from brain.security import telegram_webapp
from brain.utils import telegram_webview, tunnel
from brain.utils.workspace_context import get_telegram_chat, telegram_chat

TOKEN = "4242:test-token"
OWNER = "5551234"
BASE = "https://quiet-river-owl.trycloudflare.com"


@pytest.fixture
def telegram(monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    values = {"telegram_bot_token": TOKEN, "telegram_chat_id": OWNER}
    monkeypatch.setattr(credentials, "get", lambda key: values.get(key, ""))
    monkeypatch.setattr(tunnel, "get_public_url", lambda: BASE)
    return values


def init_data(user_id: int, made: float | None = None, token: str = TOKEN) -> str:
    """Mini App data as Telegram signs it (core.telegram.org/bots/webapps)."""
    fields = {"auth_date": str(int(time.time() if made is None else made)), "query_id": "AAQ",
              "user": json.dumps({"id": user_id, "first_name": "Pemilik"}, separators=(",", ":"))}
    check = "\n".join(f"{k}={fields[k]}" for k in sorted(fields))
    secret = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    return urlencode({**fields, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()})


def test_links_to_this_machine_become_buttons_only_for_the_owner(telegram: dict[str, str]) -> None:
    text = (f"Sudah jalan: [Aplikasi PKL](https://demo-app.trycloudflare.com/login). Panel: {BASE}/ \n"
            "Sumber: https://laravel.com/docs and https://example.com")
    buttons = telegram_webview.link_buttons(text, OWNER)
    assert [(b["label"], b["url"], b["kind"]) for b in buttons] == [
        ("Aplikasi PKL", "https://demo-app.trycloudflare.com/login", "web"),
        ("Buka quiet-river-owl.trycloudflare.com", f"{BASE}/", "web"),
    ]
    assert telegram_webview.link_buttons(text, "999") == [], "a customer never gets a button into the owner's app"
    telegram["telegram_chat_id"] = "@kanal"
    assert telegram_webview.link_buttons(text, "@kanal") == [], "a channel is not the owner's private chat"


def test_the_terminal_link_names_the_chat(telegram: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> None:
    assert telegram_webview.terminal_url("team-f0c47198005d") == f"{BASE}/?session=team-f0c47198005d&panel=terminal"
    monkeypatch.setattr(tunnel, "get_public_url", lambda: None)
    assert telegram_webview.terminal_url("team-f0c47198005d") == ""


async def test_a_password_prompt_reaches_the_owner_in_telegram(telegram: dict[str, str],
                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.agent import team_outputs

    sent: list[tuple[list[str], str, Any]] = []

    async def fake_send(parts: list[str], chat_id: str = "", **kwargs: Any) -> int:
        sent.append((parts, chat_id, kwargs.get("buttons")))
        return 1

    monkeypatch.setattr(team_outputs, "send_rich", fake_send)
    assert await telegram_webview.ask_for_password("team-abc") is False, "a turn from the web is asked in the page"
    with telegram_chat(OWNER):
        assert get_telegram_chat() == OWNER
        assert await telegram_webview.ask_for_password("team-abc") is True
    assert get_telegram_chat() == ""
    parts, chat, buttons = sent[-1]
    assert chat == OWNER and "password" in parts[0].lower()
    assert buttons == [{"label": "Ketik password", "url": f"{BASE}/?session=team-abc&panel=terminal", "kind": "web"}]
    with telegram_chat("999"):
        assert await telegram_webview.ask_for_password("team-abc") is False, "only the owner's chat"


async def test_the_menu_button_opens_the_app_in_the_owners_chat_only(telegram: dict[str, str],
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.agent import team_outputs

    calls: list[tuple[str, dict[str, Any]]] = []

    async def fake_call(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        calls.append((method, payload))
        return {}

    monkeypatch.setattr(team_outputs, "telegram_call", fake_call)
    assert await telegram_webview.set_menu(BASE) is True
    assert calls == [("setChatMenuButton", {"chat_id": int(OWNER), "menu_button": {
        "type": "web_app", "text": "SquidWings", "web_app": {"url": BASE}}})]
    assert await telegram_webview.set_menu("http://127.0.0.1:8080") is False, "Telegram opens only https pages"


def test_a_new_link_is_announced_with_a_telegram_button_and_the_menu(telegram: dict[str, str],
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    from brain.agent import team_outputs
    from brain.security import access_gate

    sent: list[Any] = []
    menus: list[str] = []

    async def fake_send(parts: list[str], chat_id: str = "", **kwargs: Any) -> int:
        sent.append(kwargs.get("buttons"))
        return 1

    async def fake_menu(url: str) -> bool:
        menus.append(url)
        return True

    monkeypatch.setattr(team_outputs, "send_rich", fake_send)
    monkeypatch.setattr(telegram_webview, "set_menu", fake_menu)
    monkeypatch.setattr(access_gate, "required", lambda: False)
    monkeypatch.setenv("TELEGRAM_ACCESS_LINK", "1")
    assert tunnel.announce(BASE) is True
    assert sent == [[{"label": "Buka di Telegram", "url": BASE, "kind": "web"}, {"label": "Buka di browser", "url": BASE}]]
    assert menus == [BASE]


def test_only_the_owners_signed_data_opens_the_terminal(telegram: dict[str, str]) -> None:
    assert telegram_webapp.owner(init_data(int(OWNER))) == (True, "")
    assert telegram_webapp.owner(init_data(777))[0] is False, "another Telegram user"
    assert telegram_webapp.owner(init_data(int(OWNER), token="4242:other"))[0] is False, "not signed for this bot"
    assert telegram_webapp.owner(init_data(int(OWNER), made=time.time() - 2 * 86400))[0] is False, "too old"
    assert telegram_webapp.owner("")[0] is False
    cookie = telegram_webapp.issue()
    assert telegram_webapp.valid(cookie)
    assert not telegram_webapp.valid(cookie + "0") and not telegram_webapp.valid("1.abc") and not telegram_webapp.valid(None)
    assert not telegram_webapp.valid(cookie, now=time.time() + telegram_webapp.MAX_AGE_S + 1), "it expires"


def test_the_owners_telegram_opens_the_terminal_over_the_tunnel(telegram: dict[str, str],
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from brain.security import access_gate
    from web.server import app

    monkeypatch.setenv("WEB_TERMINAL_PUBLIC", "false")
    monkeypatch.setattr(access_gate, "required", lambda: False)
    with TestClient(app, base_url="https://testserver", client=("203.0.113.9", 5000)) as client:
        assert client.get("/api/terminal/status").json()["allowed"] is False
        refused = client.post("/api/telegram/webapp", json={"init_data": init_data(777)})
        assert refused.status_code == 403 and "pemilik" in refused.json()["detail"]
        assert client.get("/api/terminal/status").json()["allowed"] is False
        done = client.post("/api/telegram/webapp", json={"init_data": init_data(int(OWNER))})
        assert done.status_code == 200 and done.json()["owner"] is True
        cookie = done.headers["set-cookie"].lower()
        assert "httponly" in cookie and "secure" in cookie and "samesite=strict" in cookie
        assert client.get("/api/terminal/status").json()["allowed"] is True
