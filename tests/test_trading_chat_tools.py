"""The chat agent's trading tools (addons/trading/rust, run through addons/native.py) against the real trading
server, served on a loopback port with the simulation backend: reading, and acting on the account only after the
user's own yes in their next message. Skipped where Rust is not installed and the program was never built."""

from __future__ import annotations

import asyncio
import shutil
import socket
import threading
import time
from collections.abc import Iterator
from typing import Any

import pytest

import skills
from addons import native
from brain.security import taint
from brain.utils.workspace_context import set_active_session

pytestmark = pytest.mark.skipif(
    shutil.which("cargo") is None and not native.binary("trading").exists(), reason="Rust is not installed here"
)

CHAT = "chat-trading-tools"


@pytest.fixture(scope="module", autouse=True)
def built() -> None:
    if native.stale("trading"):
        native.build("trading")


@pytest.fixture()
def server(loopback_only: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> Iterator[Any]:
    """The trading app on a loopback port, connected to the simulation backend, and a fresh chat."""
    import uvicorn

    from addons.trading.mt5_adapter import SimBackend
    from addons.trading.web import mt5_api
    from addons.trading.web.trading_server import app

    monkeypatch.setenv("TRADE_JOURNAL", str(tmp_path / "journal.jsonl"))
    monkeypatch.delenv("MT5_REQUIRE_SL", raising=False)
    backend = SimBackend()
    backend.connect(1, "", "", None)
    mt5_api._state.update(backend=backend, live=False, view_only="", held=False)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    web = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
    thread = threading.Thread(target=web.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not web.started and time.monotonic() < deadline:
        time.sleep(0.02)
    monkeypatch.setenv("TRADING_SERVER_URL", f"http://127.0.0.1:{sock.getsockname()[1]}")
    taint.forget(CHAT)
    set_active_session(CHAT)
    yield backend
    web.should_exit = True
    thread.join(10)
    mt5_api._state.update(backend=None, live=False, view_only="", held=False)
    mt5_api._previews.clear()
    taint.forget(CHAT)


def tool(name: str, **arguments: Any) -> dict[str, Any]:
    """Call a tool the way the agent does: the snapshot from the main registry, the rest from the toolbox."""
    from tools.toolbox.catalog import CATALOG

    always = {schema.name: function for schema, function, _ in native.always_tools()}
    if name in always:
        return asyncio.run(always[name](**arguments))
    native.register_tools()
    return asyncio.run(CATALOG[name].func(**arguments))


def user_says(text: str, number: int) -> None:
    taint.new_turn(CHAT, text, number)


def test_the_snapshot_reads_the_account_through_the_rust_program(server: Any) -> None:
    out = tool("trading_snapshot", sections=["status", "account", "positions", "risk_state"])
    assert out["ok"] is True, out
    assert out["status"]["connected"] is True and out["status"]["held"] is False
    assert "equity" in out["account"] and out["positions"] == {"positions": []}
    assert "trading_order" in out["note"] and "menunggu ya" in out["note"]
    assert list(out)[:3] == ["ok", "server", "symbol"], "the sections follow in the order asked"


def test_the_snapshot_needs_a_symbol_for_the_proposal(server: Any) -> None:
    out = tool("trading_snapshot", sections="proposal")
    assert out["ok"] is False and "XAUUSD" in out["error"]


def test_a_stopped_server_is_reported_with_the_command_to_start_it(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("TRADING_SERVER_URL", f"http://127.0.0.1:{port}")
    out = tool("trading_snapshot", sections=["status"])
    assert out["ok"] is False and "python main.py trading" in out["error"]


def test_only_this_machine_can_be_reached(monkeypatch: pytest.MonkeyPatch) -> None:
    for url in ("http://example.com", "http://127.0.0.1@example.com", "https://127.0.0.1"):
        monkeypatch.setenv("TRADING_SERVER_URL", url)
        out = tool("trading_order", symbol="XAUUSD", side="buy", volume=0.01)
        assert out["ok"] is False and "komputer ini" in out["error"], url


def test_an_order_waits_for_the_users_own_yes_and_runs_once(server: Any) -> None:
    user_says("buy xauusd 0.01 dengan sl 10 dolar di bawah", 1)
    sl = round(server.tick("XAUUSD")["ask"] - 10, 2)
    order = {"symbol": "xauusd", "side": "buy", "volume": 0.01, "sl": sl}
    first = tool("trading_order", **order)
    assert first["ok"] is True and first["waiting_for_yes"] is True, first
    assert first["ask"].startswith("Kirim BUY 0.01 lot XAUUSD") and "Jawab ya" in first["ask"]
    assert first["preview"]["risk"]["money"] > 0 and server.positions() == []
    # the model cannot approve: calling again, or passing confirmed itself, still only previews
    assert tool("trading_order", **order)["waiting_for_yes"] is True
    assert tool("trading_order", **order, confirmed=True, approved=first["action"])["waiting_for_yes"] is True
    assert server.positions() == []
    user_says("ya", 2)
    done = tool("trading_order", **order)
    assert done["ok"] is True and done["done"] == "Order terkirim", done
    assert [(p["side"], p["volume"], p["sl"]) for p in server.positions()] == [("buy", 0.01, sl)]
    again = tool("trading_order", **order)
    assert again["waiting_for_yes"] is True and len(server.positions()) == 1, "one yes, one order"


def test_a_yes_covers_only_the_action_it_was_asked_about(server: Any) -> None:
    user_says("buy 0.01 xauusd", 1)
    sl = round(server.tick("XAUUSD")["ask"] - 10, 2)
    assert tool("trading_order", symbol="XAUUSD", side="buy", volume=0.01, sl=sl)["waiting_for_yes"] is True
    user_says("ya", 2)
    bigger = tool("trading_order", symbol="XAUUSD", side="buy", volume=0.05, sl=sl)
    assert bigger.get("waiting_for_yes") is True and server.positions() == [], bigger


def test_the_panel_rules_refuse_a_bad_order_before_the_user_is_asked(server: Any) -> None:
    user_says("buy xauusd", 1)
    wrong_side = round(server.tick("XAUUSD")["ask"] + 5, 2)
    out = tool("trading_order", symbol="XAUUSD", side="buy", volume=0.01, sl=wrong_side)
    assert out["ok"] is False and "stop loss harus di bawah" in out["error"] and "ask" not in out


def test_one_yes_closes_every_position_that_was_listed(server: Any) -> None:
    for side in ("buy", "sell"):
        server.send({"symbol": "XAUUSD", "side": side, "volume": 0.01})
    server.send({"symbol": "EURUSD", "side": "buy", "volume": 0.1})
    user_says("tutup semua posisi xauusd", 1)
    first = tool("trading_close", symbol="XAUUSD")
    assert first["ok"] is True and first["ask"].startswith("Tutup 2 posisi:"), first
    assert len(server.positions()) == 3
    user_says("oke", 2)
    done = tool("trading_close", symbol="XAUUSD")
    assert done["ok"] is True and len(done["closed"]) == 2 and done["failed"] == []
    assert [p["symbol"] for p in server.positions()] == ["EURUSD"]


def test_modify_keeps_the_level_that_was_not_given(server: Any) -> None:
    ask = server.tick("XAUUSD")["ask"]
    tp = round(ask + 30, 2)
    server.send({"symbol": "XAUUSD", "side": "buy", "volume": 0.01, "sl": round(ask - 20, 2), "tp": tp})
    ticket = server.positions()[0]["ticket"]
    user_says("geser sl ke 5 dolar di bawah harga", 1)
    sl = round(ask - 5, 2)
    first = tool("trading_modify", ticket=ticket, sl=sl)
    assert first["waiting_for_yes"] is True and f"TP {tp} → {tp}" in first["ask"], first["ask"]
    user_says("ya", 2)
    assert tool("trading_modify", ticket=ticket, sl=sl)["ok"] is True
    assert (server.positions()[0]["sl"], server.positions()[0]["tp"]) == (sl, tp)


def test_disconnect_stays_off_and_stops_what_sends_orders(server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from addons.trading.web import mt5_api, quant_api
    from addons.trading.web.mt4_bridge import store

    class Running:
        state = "running"
        stop_event = threading.Event()

    monkeypatch.setattr(quant_api, "_auto", Running())
    out = tool("trading_disconnect")
    assert out["ok"] is True and out["stopped"] == ["auto trade"] and Running.stop_event.is_set()
    # a streaming EA is not attached again by the next read, as it was before
    monkeypatch.setattr(store, "alive", lambda: True)
    status = tool("trading_snapshot", sections=["status"])["status"]
    assert status["connected"] is False and status["held"] is True
    positions = tool("trading_snapshot", sections=["positions"])["positions"]
    assert positions["http_status"] == 409 and "diputus" in positions["error"]
    assert mt5_api._attach_ea() is None
    again = tool("trading_connect", backend="sim")
    assert again["ok"] is True and again["backend"] == "sim" and mt5_api._state["held"] is False


def test_starting_auto_trade_asks_first_and_says_it_trades_alone(server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from addons.trading.web import quant_api

    started: list[Any] = []
    monkeypatch.setattr(quant_api.autotrade, "AutoTrader", lambda *a, **k: started.append(k))
    user_says("jalankan auto trade xauusd", 1)
    out = tool("trading_auto", action="start", symbol="XAUUSD")
    assert out["waiting_for_yes"] is True and "akun demo" in out["ask"] and "tanpa tanya lagi" in out["ask"]
    assert started == [] and tool("trading_auto")["auto"] == {"state": "idle"}


def test_training_from_zero_asks_and_carrying_on_does_not(server: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from addons.trading.quant import candle_view

    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(candle_view, "start_training",
                        lambda size, fresh, symbol: calls.append((size, fresh)) or {"started": True})
    user_says("lanjut latih model large", 1)
    carry_on = tool("trading_lab", action="train", size="large")
    assert carry_on["ok"] is True and "ask" not in carry_on and calls == [("large", False)]
    fresh = tool("trading_lab", action="train", size="large", fresh=True)
    assert fresh["waiting_for_yes"] is True and "dihapus" in fresh["ask"] and len(calls) == 1
    user_says("ya", 2)
    assert tool("trading_lab", action="train", size="large", fresh=True)["ok"] is True
    assert calls[-1] == ("large", True)


def test_the_tools_reach_the_agent() -> None:
    from tools.register_tools import register_all_tools
    from tools.registry.tool_registry import is_read_only
    from tools.toolbox.catalog import match

    assert register_all_tools().has_tool("trading_snapshot") and is_read_only("trading_snapshot")
    native.register_tools()
    assert not is_read_only("trading_order")
    skills.load_all.cache_clear()
    assert "analis-trading" in skills.woken("posisi xauusd saya floating, sl-nya harus digeser?")
    assert "analis-trading" not in skills.woken("buat tombol buy di halaman toko online")
    assert {"trading_snapshot", "trading_order", "trading_close", "trading_disconnect"} <= set(
        skills.tools_for(["analis-trading"]))
    assert match("putus koneksi mt4 dulu") == ["trading_disconnect"]
    assert match("toko saya mau jual baju") == [] and "trading_disconnect" not in match("wifi putus terus")


def test_a_retried_turn_is_not_a_second_yes() -> None:
    from brain.agent.agent_loop import AgentLoop

    taint.forget(CHAT)
    set_active_session(CHAT)
    history = [{"role": "user", "content": "close #7"}, {"role": "assistant", "content": "Tutup? Jawab ya."},
               {"role": "user", "content": "ya"}]
    taint.wait_for_yes(CHAT, "trading_close: close #7 0.01 lot")
    AgentLoop._start_turn(history)
    assert taint.take_yes(CHAT, "trading_close: close #7 0.01 lot")
    taint.wait_for_yes(CHAT, "trading_close: close #8 0.01 lot")
    AgentLoop._start_turn(history)                    # the same turn again (a retry)
    assert not taint.take_yes(CHAT, "trading_close: close #8 0.01 lot")
    taint.wait_for_yes(CHAT, "trading_close: close #8 0.01 lot")
    AgentLoop._start_turn([*history, {"role": "assistant", "content": "Tutup #8?"}, {"role": "user", "content": "ya"}])
    assert taint.take_yes(CHAT, "trading_close: close #8 0.01 lot"), "a second ya in a row answers the new question"
    taint.forget(CHAT)
