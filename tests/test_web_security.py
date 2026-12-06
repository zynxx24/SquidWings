"""The web edge: origin, host, token, and session-id checks."""

from __future__ import annotations

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from brain.memory.conversation_store import ConversationStore
from brain.security import web_access
from brain.security.web_access import WebSecurityMiddleware
from brain.utils.helpers import is_valid_session_id


def make_client(**options) -> TestClient:
    app = FastAPI()
    app.add_middleware(WebSecurityMiddleware, allowed_hosts=("testserver",), max_users=1000, requests_per_minute=10_000, **options)

    @app.get("/")
    async def index() -> dict[str, str]:
        return {"page": "app"}

    @app.post("/api/thing")
    async def thing() -> dict[str, bool]:
        return {"ok": True}

    @app.websocket("/ws/chat")
    async def chat(ws: WebSocket) -> None:
        await ws.accept()
        await ws.close()

    return TestClient(app, follow_redirects=False)




def test_static_files_are_revalidated_while_pages_and_answers_are_never_kept(tmp_path) -> None:
    from fastapi.responses import JSONResponse
    from fastapi.staticfiles import StaticFiles

    (tmp_path / "lab.js").write_text("let x = 1;")
    app = FastAPI()
    app.add_middleware(WebSecurityMiddleware, allowed_hosts=("testserver",), max_users=1000, requests_per_minute=10_000)
    app.mount("/static/trading", StaticFiles(directory=str(tmp_path)))

    @app.get("/api/models")
    async def models() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/kept")
    async def kept() -> JSONResponse:
        return JSONResponse({"ok": True}, headers={"Cache-Control": "max-age=60"})

    client = TestClient(app)
    first = client.get("/static/trading/lab.js")
    assert first.headers.get_list("cache-control") == ["no-cache"]
    again = client.get("/static/trading/lab.js", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b"", "an unchanged file costs a 304, not a download"
    assert client.get("/api/models").headers.get_list("cache-control") == ["no-store"]
    assert client.get("/api/kept").headers.get_list("cache-control") == ["max-age=60"], "a route's own rule is kept, once"


def test_foreign_origin_websocket_is_refused() -> None:
    client = make_client()
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/chat", headers={"Origin": "https://evil.example"}):
        pass


def test_same_origin_websocket_is_accepted() -> None:
    client = make_client()
    with client.websocket_connect("/ws/chat", headers={"Origin": "http://testserver"}):
        pass


def test_foreign_origin_post_is_refused() -> None:
    response = make_client().post("/api/thing", headers={"Origin": "https://evil.example"})
    assert response.status_code == 403


def test_dns_rebinding_host_is_refused() -> None:
    response = make_client().get("/", headers={"Host": "evil.example:8080"})
    assert response.status_code == 403


@pytest.mark.parametrize("host", ["127.0.0.1:8080", "localhost:8080", "[::1]:8080"])
def test_loopback_hosts_work(host: str) -> None:
    assert make_client().get("/", headers={"Host": host}).status_code == 200
















@pytest.mark.parametrize("bad", ["../../escaped", "a/b", "..", ".hidden", "", "a" * 200, None, 7, "x\ny"])
def test_unsafe_session_ids(bad: object) -> None:
    assert not is_valid_session_id(bad)


@pytest.mark.parametrize("good", ["sess-1b57b9157019", "test_turn", "run-abc-lead.1"])
def test_safe_session_ids(good: str) -> None:
    assert is_valid_session_id(good)


def test_store_never_writes_outside_its_folder(tmp_path) -> None:
    store_dir = tmp_path / "a" / "store"
    store_dir.mkdir(parents=True)
    store = ConversationStore(storage_dir=store_dir)
    store.add_message("../../escaped", "user", "hi")
    assert not (tmp_path / "escaped.json").exists()
    assert store.get_history("../../escaped")  # still usable in memory


def test_chat_stream_carries_progress_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: the event's own "type" used to overwrite "progress"."""
    from unittest.mock import MagicMock

    from brain.agent.orchestrator import AgentResponse
    from web import server

    async def process(**kwargs):
        kwargs["on_event"]({"type": "tool", "phase": "start", "name": "file_write"})
        kwargs["on_content_chunk"]("draft")
        kwargs["on_reset"]()
        kwargs["on_content_chunk"]("final")
        return AgentResponse(content="final", harness={"tier": "lite"})

    orchestrator = MagicMock()
    orchestrator.process = process
    orchestrator.classifier.classify_with_difficulty.return_value = (
        MagicMock(task_type=MagicMock(value="code"), confidence=0.9), "easy",
    )
    monkeypatch.setattr(server, "get_orchestrator", lambda: orchestrator)
    monkeypatch.setattr(server, "default_model_id", lambda: "m")

    with TestClient(server.app).websocket_connect("/ws/chat") as ws:
        ws.send_json({"message": "hi", "session_id": "sess-test"})
        seen = []
        while not seen or seen[-1]["type"] != "done":
            seen.append(ws.receive_json())

    progress = next(m for m in seen if m["type"] == "progress")
    assert progress["kind"] == "tool" and progress["name"] == "file_write"
    assert [m["type"] for m in seen].index("reset") < [m.get("content") for m in seen].index("final")
    assert seen[-1]["harness"] == {"tier": "lite"}


def test_chat_routes_by_what_was_typed_not_by_the_attached_document(monkeypatch: pytest.MonkeyPatch) -> None:
    """The orchestrator skips its own classification when the server hands it one, so the server must
    classify the typed request, not the document pasted in front of it."""
    from unittest.mock import MagicMock

    from brain.agent.orchestrator import AgentResponse
    from web import server

    async def process(**kwargs):
        return AgentResponse(content="ok")

    orchestrator = MagicMock()
    orchestrator.process = process
    orchestrator.classifier.classify_with_difficulty.return_value = (
        MagicMock(task_type=MagicMock(value="activity"), confidence=0.9), "easy",
    )
    monkeypatch.setattr(server, "get_orchestrator", lambda: orchestrator)
    monkeypatch.setattr(server, "default_model_id", lambda: "m")

    message = '<file name="kode.py">\ndef hitung():\n    return 1\n</file>\n\nringkas isinya'
    with TestClient(server.app).websocket_connect("/ws/chat") as ws:
        ws.send_json({"message": message, "session_id": "sess-test"})
        while ws.receive_json()["type"] != "done":
            pass

    classified = orchestrator.classifier.classify_with_difficulty.call_args.args[0]
    assert "ringkas isinya" in classified and "def hitung" not in classified


@pytest.mark.parametrize("bad", ["not json", "[1]", '{"message": 5}', '{"message": "x", "session_id": "../../x"}'])
def test_chat_rejects_malformed_requests_without_dropping_the_connection(
    monkeypatch: pytest.MonkeyPatch, bad: str
) -> None:
    from unittest.mock import MagicMock

    from web import server

    monkeypatch.setattr(server, "get_orchestrator", lambda: MagicMock())
    with TestClient(server.app).websocket_connect("/ws/chat") as ws:
        ws.send_text(bad)
        assert ws.receive_json()["type"] == "error"
        ws.send_text("still alive?")
        assert ws.receive_json()["type"] == "error"


def test_there_is_no_login() -> None:
    client = make_client()
    assert client.get("/", headers={"Accept": "text/html"}).status_code == 200
    assert client.post("/api/thing").status_code == 200


def test_public_mode_accepts_any_host_but_still_blocks_other_sites() -> None:
    from brain.security import access_gate

    web_access.set_public_mode(True)
    try:
        client = make_client()
        host = {"Host": "abc.trycloudflare.com", "X-Forwarded-For": "203.0.113.9"}
        access_gate.set_pin("246810")
        client.cookies.set(access_gate.COOKIE, access_gate.issue())
        assert client.get("/", headers=host).status_code == 200
        assert client.post("/api/thing", headers={**host, "Origin": "https://abc.trycloudflare.com"}).status_code == 200
        assert client.post("/api/thing", headers={**host, "Origin": "https://evil.example"}).status_code == 403
    finally:
        web_access.set_public_mode(False)


def test_public_mode_still_refuses_rebound_domains(monkeypatch) -> None:
    """With PINs off, a page on a domain the attacker rebinds to 127.0.0.1 must not reach the agent."""
    from brain.security import access_gate

    monkeypatch.setattr(access_gate, "required", lambda: False)     # the owner's REMOTE_PIN=off
    web_access.set_public_mode(True)
    try:
        client = make_client()
        rebound = {"Host": "rebind.attacker.example:8080", "Origin": "http://rebind.attacker.example:8080"}
        assert client.get("/", headers={"Host": rebound["Host"]}).status_code == 403
        assert client.post("/api/thing", headers=rebound).status_code == 403
        with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect("/ws/chat", headers=rebound):
            pass
        assert refused.value.code == 4403
        # what public mode is for keeps working: tunnels, Tailscale, LAN addresses, this machine
        for host in ("abc.trycloudflare.com", "laptop.tail92bb30.ts.net", "192.168.1.20:8080", "[fd00::5]:8080",
                     "localhost:8080"):
            assert client.get("/", headers={"Host": host}).status_code == 200, host
        assert client.get("/", headers={"Host": "[bad"}).status_code == 403
    finally:
        web_access.set_public_mode(False)


def test_remote_visitors_need_the_access_pin_and_this_machine_never_does() -> None:
    from brain.security import access_gate

    web_access.set_public_mode(True)
    try:
        far = {"Host": "abc.trycloudflare.com", "X-Forwarded-For": "203.0.113.9"}
        client = make_client()
        # no PIN yet: remote access is simply off
        assert client.get("/api/thing", headers=far).status_code == 401
        access_gate.set_pin("246810")
        page = client.get("/", headers={**far, "Accept": "text/html"})
        assert page.status_code == 303 and page.headers["location"].startswith("/access")
        assert client.post("/api/thing", headers={**far, "Origin": "https://abc.trycloudflare.com"}).status_code == 401
        with pytest.raises(WebSocketDisconnect) as refused, client.websocket_connect(
                "/ws/chat", headers={**far, "Origin": "https://abc.trycloudflare.com"}):
            pass
        assert refused.value.code == 4401
        # a forged or expired cookie is no better than none
        client.cookies.set(access_gate.COOKIE, "9999999999.deadbeef")
        assert client.get("/", headers=far).status_code == 401
        client.cookies.set(access_gate.COOKIE, access_gate.issue())
        assert client.get("/", headers=far).status_code == 200
        with client.websocket_connect("/ws/chat", headers={**far, "Origin": "https://abc.trycloudflare.com"}):
            pass
        # a new PIN logs every browser out
        access_gate.set_pin("135790")
        assert client.get("/", headers=far).status_code == 401
        # this machine: no cookie, no PIN
        assert make_client().get("/", headers={"Host": "localhost:8080"}).status_code == 200
    finally:
        web_access.set_public_mode(False)


def test_the_pin_is_stored_as_a_hash_and_checked_in_constant_time(tmp_path) -> None:
    from brain.security import access_gate

    access_gate.set_pin("864200")
    stored = access_gate._file().read_text()
    assert "864200" not in stored and access_gate.check_pin("864200") and not access_gate.check_pin("000000")
    with pytest.raises(ValueError):
        access_gate.set_pin("123")
    assert access_gate.ensure_pin() == ""
