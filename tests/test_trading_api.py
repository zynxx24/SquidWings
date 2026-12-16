"""The trading page's own endpoints: AI trading, the EA's bridge, the council's model, and the market view the seats read."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient

from addons.trading.quant import (
    ai_trading,
    council,
    evidence,
    llm_trader,
    market_view,
    memory,
    rust_trader,
)
from addons.trading.web import quant_api
from tests._access import logged_in
from tests.test_council import SERVER, WALL, Feed, m5_history
from web.server import app

HERE = ("127.0.0.1", 50000)
AWAY = ("203.0.113.9", 50000)


@pytest.fixture()
def client(monkeypatch, tmp_path):
    monkeypatch.setattr(ai_trading, "FOLDER", tmp_path / "ai")
    monkeypatch.setattr(council, "FOLDER", tmp_path / "council")
    monkeypatch.setattr(llm_trader, "CONFIG_PATH", tmp_path / "llm.json")
    monkeypatch.setattr(quant_api, "_backend", lambda: Feed())
    return TestClient(app, client=HERE)


def test_one_button_starts_and_stops_the_run(client):
    before = client.get("/api/quant/ai/status").json()
    assert before["config"]["running"] is False and before["needed"] == 10 and before["likeness"]["goal"] == 20
    out = client.post("/api/quant/ai/start", json={"symbol": "XAUUSD", "timeframes": ["H1"]}).json()
    assert out["config"]["running"] is True and out["symbol"] == "XAUUSD" and council.load_config()["enabled"] is True
    assert quant_api.stop_order_senders() == ["AI trading"], "disconnecting the account stops it"
    assert client.get("/api/quant/ai/status").json()["config"]["running"] is False and quant_api.stop_order_senders() == []
    client.post("/api/quant/ai/start", json={"symbol": "XAUUSD", "timeframes": ["H1"]})
    assert client.post("/api/quant/ai/stop").json()["config"]["running"] is False


def test_a_start_that_cannot_work_is_refused_with_its_reason(client, monkeypatch):
    assert client.post("/api/quant/ai/start", json={"symbol": "../x", "timeframes": ["H1"]}).status_code == 422
    assert client.post("/api/quant/ai/start", json={"symbol": "XAUUSD", "timeframes": ["M1"]}).status_code == 409
    assert client.post("/api/quant/ai/start", json={"symbol": "XAUUSD", "lots": 5}).status_code == 422, "the lot size is not a setting"

    class Deaf(Feed):
        def tick(self, symbol: str) -> dict[str, Any]:
            raise RuntimeError("belum ada harga")

    monkeypatch.setattr(quant_api, "_backend", lambda: Deaf())
    r = client.post("/api/quant/ai/start", json={"symbol": "XAUUSD", "timeframes": ["H1"]})
    assert r.status_code == 409 and "belum ada harga" in r.json()["detail"]


def test_from_another_machine_the_run_can_be_seen_but_not_changed_without_the_token(client, monkeypatch):
    monkeypatch.delenv("TRADING_REMOTE_NO_TOKEN", raising=False)
    monkeypatch.setenv("MT5_TRADE_TOKEN", "rahasia-panjang-sekali")
    far = TestClient(app, client=AWAY, cookies=logged_in())
    assert far.get("/api/quant/ai/status").status_code == 200
    for path, body in (("ai/start", {"symbol": "XAUUSD", "timeframes": ["H1"]}), ("ai/stop", None), ("llm", {"model": "x"}), ("bridge/pair", None)):
        assert far.post(f"/api/quant/{path}", json=body).status_code in (401, 403), path
    assert ai_trading.load_config()["running"] is False


def test_the_councils_model_is_saved_and_shown(client):
    assert client.post("/api/quant/llm", json={"model": "vk/fast"}).json()["model"] == "vk/fast"
    assert client.get("/api/quant/llm").json()["model"] == "vk/fast"
    assert client.post("/api/quant/llm", json={"model": "x", "forward_mode": "decide"}).status_code == 422


def test_numbers_a_browser_cannot_read_leave_as_null():
    assert quant_api.clean({"a": float("nan"), "b": [1.0, float("inf")], "c": ("x", None)}) == {"a": None, "b": [1.0, None], "c": ["x", None]}


def test_the_retired_panels_have_no_endpoints_left(client):
    for path in ("auto/status", "sim/status", "candle/lab", "brain", "analyst", "backtest", "propose", "ensemble", "council"):
        assert client.get(f"/api/quant/{path}").status_code == 404, path


# ── the market view ──────────────────────────────────────────────────────────
@pytest.fixture()
def market(monkeypatch, tmp_path):
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(market_view.market_news, "load_calendar_archive", lambda: {"events": []})
    history = m5_history(WALL + SERVER, days=60)
    monkeypatch.setattr(memory, "history_m5", lambda symbol, backend=None, folder=None: history)
    return market_view.Market("XAUUSD", "H1", tmp_path / "brain")


def test_without_a_rust_model_the_past_is_still_counted(market):
    view = market.analyse(Feed(), now=WALL + SERVER)
    assert view["ok"] and view["model_ok"] is False and "belum dilatih" in view["model_reason"] and view["best"] is None
    similar = view["similar"]
    assert similar["count"] == market_view.NEIGHBOURS and len(similar["plans"]) == 2
    for plan in similar["plans"]:
        assert plan["target"] + plan["stop"] + plan["neither"] == similar["count"]
    short = market_view.compact(view)
    assert short["model"] is False and short["plans_ranked"] == [] and short["similar_past"] == similar["plans"]


def test_the_counted_past_never_reaches_into_the_future(market):
    ds = market.dataset(Feed(), now=WALL + SERVER)
    rows = market_view._finished(ds)
    assert len(rows) and (ds.times[rows] + ds.hold * 3600 <= ds.times[-1]).all(), "only outcomes known when the newest bar closed"
    before = market_view.look_back(ds)
    late = np.setdiff1d(np.arange(len(ds.times)), rows)
    ds.result[late], ds.cls[late] = 99.0, memory.TP
    assert market_view.look_back(ds) == before


def test_the_seats_evidence_carries_the_model_under_its_own_name(market):
    view = market.analyse(Feed(), now=WALL + SERVER)
    bars = memory.resample(memory.history_m5("XAUUSD"), 3600, WALL + SERVER)
    context = evidence.build_context(view, symbol="XAUUSD", bid=2000.0, ask=2000.2, now=WALL, bars=bars, news=None,
                                     considerations=None, offset=SERVER)
    assert context["market"]["ok"] is True and "brain" not in context
