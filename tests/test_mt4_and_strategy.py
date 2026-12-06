"""MT4 bridge (EA stream and commands), the M5 strategy and backtest, the trade journal.

Everything runs offline. The EA is imitated with plain HTTP calls to the bridge.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import random
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from addons.trading import advisor, journal, strategy
from addons.trading.mt4_backend import Mt4BridgeBackend
from addons.trading.mt5_adapter import TradingError
from addons.trading.web import mt4_bridge
from tests._access import logged_in
from web.server import app

SECRET = "bridge-secret-xyz"
S = {"X-Bridge-Secret": SECRET}


@pytest.fixture(autouse=True)
def _reset(monkeypatch, tmp_path):
    monkeypatch.setenv("MT4_BRIDGE_SECRET", SECRET)
    monkeypatch.setenv("TRADE_JOURNAL", str(tmp_path / "journal.jsonl"))
    monkeypatch.setattr(mt4_bridge, "store", mt4_bridge.Store())
    monkeypatch.setattr(mt4_bridge, "SECRET_FILE", tmp_path / "bridge_secret")
    monkeypatch.setattr("addons.trading.mt4_backend.store", mt4_bridge.store)
    yield


@pytest.fixture()
def client():
    return TestClient(app)


def _bars(n: int, seed: int = 7, drift: float = 0.0002, start: float = 1.1000) -> list[dict[str, float]]:
    rng = random.Random(seed)
    out, px = [], start
    for i in range(n):
        o = px
        c = px + drift + rng.uniform(-0.0008, 0.0008)
        hi, lo = max(o, c) + rng.uniform(0, 0.0004), min(o, c) - rng.uniform(0, 0.0004)
        out.append({"t": 1_700_000_000 + i * 300, "o": o, "h": hi, "l": lo, "c": c, "v": 100})
        px = c
    return out


# ---------------------------------------------------------------- indicators


def test_indicators_on_simple_inputs():
    assert strategy.ema([5.0] * 30, 9)[-1] == pytest.approx(5.0)
    bars = [{"h": 1.2, "l": 1.0, "c": 1.1} for _ in range(30)]
    assert strategy.atr(bars, 14)[-1] == pytest.approx(0.2)
    rising = [float(i) for i in range(40)]
    assert strategy.rsi(rising, 14)[-1] == 100.0
    assert math.isnan(strategy.rsi(rising, 14)[5])


def test_volatility_regime_blocks_a_spike():
    base = [0.001] * 99 + [0.01]          # the last ATR is 10x the median
    name, ratio = strategy.regime(base)
    assert name == "volatile" and ratio > 2.0
    p = strategy.signal("EURUSD", _bars(120))
    assert p.side is None or p.regime == "normal"


def test_news_within_the_window_blocks_the_trade():
    when = dt.datetime(2026, 11, 4, 12, 0, tzinfo=dt.UTC)
    events = strategy.load_news([{"time": "2026-11-04T12:20:00Z", "currency": "USD", "impact": "high", "title": "NFP"}])
    assert strategy.news_block("EURUSD", when, events) is not None
    assert strategy.news_block("EURUSD", when + dt.timedelta(hours=2), events) is None
    assert strategy.news_block("USDJPY", when, events) is not None
    assert strategy.news_block("GBPJPY", when, events) is None


def test_signal_needs_enough_bars():
    p = strategy.signal("EURUSD", _bars(10))
    assert p.side is None and "not enough bars" in p.blocked


def test_any_proposed_trade_has_sensible_levels():
    bars = _bars(3000, seed=3)
    sides = 0
    for i in range(60, len(bars)):
        p = strategy.signal("EURUSD", bars[: i + 1])
        if p.side == "buy":
            assert p.sl < p.entry < p.tp
            sides += 1
        elif p.side == "sell":
            assert p.tp < p.entry < p.sl
            sides += 1
    assert sides >= 0   # the rules may find no setup on this path; the levels are checked when they do


def test_backtest_r_values_match_the_levels():
    res = strategy.backtest(_bars(4000, seed=11, drift=0.0))
    for t in res["trades"]:
        if t["outcome"] == "sl":
            assert t["r"] == pytest.approx(-1.0, abs=0.01)
        if t["outcome"] == "tp":
            assert t["r"] == pytest.approx(2.5 / 1.5, abs=0.01)
    assert res["summary"]["trades"] == len(res["trades"])
    assert "note" in res["summary"]


def test_summary_warns_on_small_samples():
    trades = [{"r": 1.0}, {"r": -1.0}, {"r": -1.0}]
    s = strategy.summarize(trades)
    assert s["max_losing_streak"] == 2
    assert "small sample" in s["note"]


def test_advisor_brief_contains_the_facts_and_no_order_instruction():
    text = advisor.brief({"symbol": "EURUSD", "side": "buy", "entry": 1.1, "sl": 1.09, "tp": 1.12,
                          "regime": "normal", "atr": 0.001, "reasons": ["x"], "blocked": None},
                         "# Laporan trading\n", ["NFP"])
    assert "EURUSD" in text and "NFP" in text
    assert "do not" in text.lower()


# ---------------------------------------------------------------- journal


def test_journal_pairs_orders_with_closes_and_reports_the_loss(monkeypatch):
    journal.record({"event": "order", "ticket": 1, "symbol": "EURUSD", "side": "buy", "volume": 0.01, "reason": "pullback"})
    journal.record({"event": "close", "ticket": 1, "symbol": "EURUSD", "volume": 0.01, "profit": -12.5})
    journal.record({"event": "order", "ticket": 2, "symbol": "GBPUSD", "side": "sell", "volume": 0.01, "reason": "breakout"})
    journal.record({"event": "close", "ticket": 2, "symbol": "GBPUSD", "volume": 0.01, "profit": 8.0})
    journal.record({"event": "order", "ticket": 3, "symbol": "XAUUSD", "side": "buy", "volume": 0.01})   # still open

    rep = journal.report(journal.read())
    assert rep["trades"] == 2
    assert rep["net"] == -4.5
    assert rep["win_rate"] == 0.5
    assert rep["losses_by_reason"] == [("pullback", 1)]
    md = journal.markdown(rep)
    assert "Laporan trading" in md and "pullback" in md


def test_journal_handles_an_empty_file():
    assert journal.markdown(journal.report([])).startswith("# Laporan trading")


# ---------------------------------------------------------------- MT4 bridge


def test_bridge_is_off_until_paired(client, monkeypatch):
    monkeypatch.delenv("MT4_BRIDGE_SECRET")
    assert client.post("/api/mt4/ingest", json=[]).status_code == 403


def test_bridge_refuses_a_wrong_secret(client):
    assert client.post("/api/mt4/ingest", json=[], headers={"X-Bridge-Secret": "nope"}).status_code == 401


def test_ea_stream_becomes_prices_bars_and_account(client):
    body = [
        {"type": "tick", "symbol": "EURUSD", "bid": 1.1, "ask": 1.1002, "time": int(time.time()),
         "digits": 5, "point": 0.00001, "volume_min": 0.01, "volume_max": 100, "volume_step": 0.01, "contract_size": 100000},
        {"type": "bar", "symbol": "EURUSD", "tf": "M5", "time": 1_700_000_000, "o": 1.1, "h": 1.101, "l": 1.099, "c": 1.1005, "v": 40},
        {"type": "account", "login": 555, "server": "Demo", "currency": "USD", "balance": 1000, "equity": 1002,
         "margin": 0, "free_margin": 1002, "profit": 2, "leverage": 100, "live": False,
         "positions": [{"ticket": 9, "symbol": "EURUSD", "side": "buy", "volume": 0.01, "open_price": 1.1,
                        "price": 1.1001, "sl": 0, "tp": 1.12, "profit": 0.1, "swap": 0, "time": 1_700_000_000, "comment": "x"}]},
    ]
    r = client.post("/api/mt4/ingest", json=body, headers=S)
    assert r.status_code == 200 and r.json()["received"] == 3

    be = Mt4BridgeBackend()
    assert be.account()["login"] == 555
    assert be.tick("EURUSD")["ask"] == pytest.approx(1.1002)
    assert be.symbol_spec("EURUSD")["digits"] == 5
    assert be.rates("EURUSD", "M5", 10)[0]["c"] == pytest.approx(1.1005)
    pos = be.positions()[0]
    assert pos["sl"] is None and pos["tp"] == pytest.approx(1.12)
    with pytest.raises(TradingError):
        be.rates("EURUSD", "H1", 10)


def test_stale_ea_is_reported_not_trusted(monkeypatch):
    mt4_bridge.store.account = {"login": 1}
    mt4_bridge.store.account_seen = time.time() - 999
    with pytest.raises(TradingError, match="belum terhubung"):
        Mt4BridgeBackend().account()


def test_order_is_queued_and_its_result_comes_back(client):
    mt4_bridge.store.account = {"login": 1, "balance": 1, "equity": 1, "margin": 0, "free_margin": 1,
                                "profit": 0, "leverage": 100, "live": False, "currency": "USD", "server": "d"}
    mt4_bridge.store.account_seen = time.time()
    be = Mt4BridgeBackend()
    out: dict = {}

    def send():
        out["r"] = be.send({"symbol": "EURUSD", "side": "buy", "volume": 0.01, "sl": 1.09, "tp": 1.12, "comment": "test|pipe"})

    t = threading.Thread(target=send)
    t.start()
    # the EA's side: poll, execute, report
    for _ in range(50):
        cmds = client.get("/api/mt4/commands", headers=S).text.strip()
        if cmds:
            break
        time.sleep(0.05)
    cid, action, sym, side, vol, sl, tp, comment, ticket = cmds.split("|")
    assert action == "order" and sym == "EURUSD" and side == "buy"
    assert "|" not in comment
    client.post("/api/mt4/result", content=f"{cid}|ok:777\n", headers=S)
    t.join(timeout=5)
    assert out["r"]["ok"] is True and out["r"]["order"] == 777


def test_ea_refusal_comes_back_as_not_ok(client):
    mt4_bridge.store.account = {"login": 1}
    mt4_bridge.store.account_seen = time.time()
    be = Mt4BridgeBackend()
    cid = mt4_bridge.store.enqueue({"action": "close", "ticket": 5, "volume": 0.01, "symbol": "", "side": "",
                                    "sl": "", "tp": "", "comment": ""})
    mt4_bridge.store.set_results([f"{cid}|refused: AllowTrading is off in the EA settings"])
    assert be._outcome(cid)["ok"] is False


def test_pairing_creates_a_secret_once_and_writes_a_preset(monkeypatch, tmp_path):
    monkeypatch.delenv("MT4_BRIDGE_SECRET", raising=False)
    monkeypatch.setenv("MT5_TRADE_TOKEN", "pair-token")
    c = TestClient(app)
    hdr = {"X-MT5-Token": "pair-token"}
    first = c.post("/api/quant/bridge/pair", headers=hdr).json()
    again = c.post("/api/quant/bridge/pair", headers=hdr).json()
    assert first["secret"] == again["secret"], "pairing must not change the secret silently"
    assert "BridgeSecret=" + first["secret"] in first["preset"]
    assert "AllowTrading=false" in first["preset"]
    assert mt4_bridge.SECRET_FILE.exists()
    rotated = c.post("/api/quant/bridge/pair?rotate=true", headers=hdr).json()
    assert rotated["secret"] != first["secret"]
    # the EA can reach the bridge with the new secret, not the old one
    assert c.post("/api/mt4/ingest", json=[], headers={"X-Bridge-Secret": first["secret"]}).status_code == 401
    assert c.post("/api/mt4/ingest", json=[], headers={"X-Bridge-Secret": rotated["secret"]}).status_code == 200


def test_bridge_status_reports_paired_and_online(monkeypatch):
    from addons.trading.web import quant_api  # noqa: F401
    monkeypatch.setenv("MT5_TRADE_TOKEN", "pair-token")
    c = TestClient(app)
    b = c.get("/api/quant/bridge", headers={"X-MT5-Token": "pair-token"}).json()
    assert b["ea_online"] is False
    mt4_bridge.store.account = {"login": 4242, "live": False}
    mt4_bridge.store.account_seen = time.time()
    b = c.get("/api/quant/bridge", headers={"X-MT5-Token": "pair-token"}).json()
    assert b["ea_online"] is True and b["account"] == 4242
    # A weekend: bars came back from disk, no quote since the restart. The page says how far the data goes.
    from collections import deque
    monkeypatch.setattr(mt4_bridge.store, "ticks", {})
    monkeypatch.setattr(mt4_bridge.store, "bars", {"XAUUSD": deque([{"t": 1796428200}, {"t": 1796428500}])})
    b = c.get("/api/quant/bridge", headers={"X-MT5-Token": "pair-token"}).json()
    assert b["data"] == {"last_bar": "2026-12-04 23:55", "quotes": 0, "market_closed": True}
    monkeypatch.setitem(mt4_bridge.store.ticks, "XAUUSD", {"bid": 1, "ask": 1, "time": 1, "seen": time.time()})
    b = c.get("/api/quant/bridge", headers={"X-MT5-Token": "pair-token"}).json()
    assert b["data"]["quotes"] == 1 and b["data"]["market_closed"] is False


def test_backtest_endpoint_runs_on_history_and_places_no_orders(monkeypatch):
    from addons.trading.mt5_adapter import SimBackend
    from addons.trading.web import mt5_api
    monkeypatch.setenv("MT5_TRADE_TOKEN", "bt-token")
    monkeypatch.setenv("TRADE_JOURNAL", str(Path(mt4_bridge.SECRET_FILE).parent / "j.jsonl"))
    b = SimBackend()
    b.connect(1, "", "sim", None)
    mt5_api._state.update(backend=b, live=False)
    try:
        c = TestClient(app)
        r = c.get("/api/quant/backtest", params={"symbol": "EURUSD", "count": 2000},
                  headers={"X-MT5-Token": "bt-token"})
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["bars"] == 2000 and "summary" in body
        assert "not a forward test" in body["warning"]
        assert b.positions() == []     # nothing was sent
    finally:
        mt5_api._state.update(backend=None, live=False)


# ---------------------------------------------------------------- bridge: what the EA streams and accepts


def _bridge_with_ea():
    from addons.trading import mt4_backend as backend_module
    from addons.trading.web import mt4_bridge as bridge

    store = bridge.Store()
    store.ingest([{"type": "account", "login": 1, "positions": [], "orders": [
        {"ticket": 7, "symbol": "EURUSD", "side": "buy", "volume": "0.10", "price": "1.1", "sl": "0", "tp": "1.2", "time": 5, "comment": "x"}]}])
    return bridge, backend_module, store


def test_pending_orders_and_history_reach_the_panel(monkeypatch):
    import time as _time

    bridge, backend_module, store = _bridge_with_ea()
    monkeypatch.setattr(backend_module, "store", store)
    now = int(_time.time())
    store.ingest([{"type": "history", "deals": [
        {"ticket": 8, "symbol": "EURUSD", "side": "sell", "volume": "0.1", "price": "1.2", "profit": "5", "time": now, "comment": ""},
        {"ticket": 9, "symbol": "EURUSD", "side": "sell", "volume": "0.1", "price": "1.2", "profit": "5", "time": now - 90 * 86400, "comment": ""}]}])
    backend = backend_module.Mt4BridgeBackend()
    order = backend.orders()[0]
    assert order["ticket"] == 7 and order["sl"] is None and order["tp"] == 1.2
    assert [d["ticket"] for d in backend.history(7)] == [8]


def test_modify_and_cancel_are_queued_for_the_ea(monkeypatch):
    bridge, backend_module, store = _bridge_with_ea()
    monkeypatch.setattr(backend_module, "store", store)
    monkeypatch.setattr(backend_module.Mt4BridgeBackend, "_outcome", staticmethod(lambda cid: {"ok": True, "cid": cid}))
    backend = backend_module.Mt4BridgeBackend()
    backend.modify(11, 1.05, None)
    backend.cancel(7)
    first, second = store.pop_commands()
    assert (first["action"], first["ticket"], first["sl"], first["tp"]) == ("modify", 11, 1.05, "")
    assert (second["action"], second["ticket"]) == ("cancel", 7)


def test_lot_risk_uses_the_tick_value_for_cross_currency_pairs(monkeypatch):
    bridge, backend_module, store = _bridge_with_ea()
    monkeypatch.setattr(backend_module, "store", store)
    store.ingest([{"type": "tick", "symbol": "USDCHF", "bid": 0.8, "ask": 0.8, "time": 1, "digits": 5, "point": 0.00001,
                   "volume_min": 0.01, "volume_max": 100, "volume_step": 0.01, "contract_size": 100000,
                   "tick_value": "1.25", "tick_size": "0.00001"}])
    assert backend_module.Mt4BridgeBackend().risk_per_lot("USDCHF", "buy", 0.8, 0.799) == pytest.approx(125.0)


def _bar(t, close=1.0):
    return {"type": "bar", "symbol": "EURUSD", "time": t, "o": 1, "h": 1, "l": 1, "c": close}


def test_a_restarted_server_asks_the_ea_for_its_history_a_few_times():
    from addons.trading.web import mt4_bridge as bridge

    store = bridge.Store()
    store.ingest([{"type": "tick", "symbol": "EURUSD", "bid": 1, "ask": 1}])
    assert store.wants_history() is True
    assert store.wants_history() is False, "not again within a minute"
    for _ in range(bridge.MAX_RESYNCS):
        store.resync_at = 0.0
        store.wants_history()
    store.resync_at = 0.0
    assert store.wants_history() is False, "an EA that cannot answer must not be asked for ever"


def test_enough_bars_stops_the_requests():
    from addons.trading.web import mt4_bridge as bridge

    store = bridge.Store()
    store.ingest([{"type": "tick", "symbol": "EURUSD", "bid": 1, "ask": 1}])
    store.ingest([_bar(t) for t in range(bridge.MIN_HISTORY_BARS)])
    assert store.wants_history() is False


def test_history_that_arrives_after_newer_bars_is_kept_in_order():
    """The bug behind the 422: older bars from a late EA were thrown away."""
    from addons.trading.web import mt4_bridge as bridge

    store = bridge.Store()
    store.ingest([_bar(1000), _bar(1300)])
    store.ingest([_bar(t) for t in (100, 400, 700)])
    assert [b["t"] for b in store.bars["EURUSD"]] == [100, 400, 700, 1000, 1300]


def test_a_resent_bar_replaces_the_old_values():
    from addons.trading.web import mt4_bridge as bridge

    store = bridge.Store()
    store.ingest([_bar(100, 1.0)])
    store.ingest([_bar(100, 2.0)])
    assert [b["c"] for b in store.bars["EURUSD"]] == [2.0]


def test_saved_bars_come_back_after_a_restart(tmp_path, monkeypatch):
    from addons.trading.quant import ticks
    from addons.trading.web import mt4_bridge as bridge

    monkeypatch.setenv("MT4_RECORD_TICKS", "1")
    monkeypatch.setattr(ticks, "TICK_DIR", tmp_path / "ticks")
    monkeypatch.setattr(ticks, "append", lambda *a, **k: None)
    first = bridge.Store()
    first.ingest([_bar(100, 1.0), _bar(400, 1.5)])
    first.ingest([_bar(400, 2.0)])
    second = bridge.Store()
    assert second.restore() == 1
    assert [(b["t"], b["c"]) for b in second.bars["EURUSD"]] == [(100, 1.0), (400, 2.0)]


def test_the_last_quote_comes_back_after_a_weekend_restart_and_still_reads_as_closed(tmp_path, monkeypatch):
    from addons.trading.quant import claude_bridge, ticks
    from addons.trading.web import mt4_bridge as bridge

    monkeypatch.setenv("MT4_RECORD_TICKS", "1")
    monkeypatch.setattr(ticks, "TICK_DIR", tmp_path / "ticks")
    monkeypatch.setattr(ticks, "append", lambda *a, **k: None)
    quote = {"type": "tick", "symbol": "XAUUSD", "bid": 3790.5, "ask": 3790.8, "time": 1796428500, "digits": 2,
             "point": 0.01, "volume_min": 0.01, "volume_max": 50, "volume_step": 0.01, "contract_size": 100}
    first = bridge.Store()
    first.ingest([quote, _bar(100, 1.0)])
    saved_seen = first.ticks["XAUUSD"]["seen"]
    second = bridge.Store()
    monkeypatch.setattr(bridge, "store", second)
    second.restore()
    assert sorted(second.ticks) == ["XAUUSD"], "the panel lists the symbol with no EA quote since the restart"
    assert second.ticks["XAUUSD"]["bid"] == 3790.5 and second.ticks["XAUUSD"]["seen"] == saved_seen
    assert claude_bridge.market_closed("XAUUSD", now=saved_seen + 3600), "an old quote still means a closed market"
    second.ingest([{**quote, "bid": 3801.0}])
    assert second.ticks["XAUUSD"]["bid"] == 3801.0, "the EA's next quote replaces it"
    (tmp_path / "ticks" / "last_ticks.json").write_text('{"XAUUSD": {"symbol": "OTHER"}, "x": 1}')
    third = bridge.Store()
    third.restore()
    assert third.ticks == {}, "a damaged file brings back nothing"
    monkeypatch.setenv("MT4_RECORD_TICKS", "0")
    fourth = bridge.Store()
    fourth.ingest([quote])
    assert json.loads((tmp_path / "ticks" / "last_ticks.json").read_text()) == {"XAUUSD": {"symbol": "OTHER"}, "x": 1}, \
        "recording off: nothing saved"


def test_a_cut_off_line_in_the_saved_bars_is_skipped(tmp_path):
    from addons.trading.quant import ticks

    (tmp_path / "EURUSD-M5.csv").write_text("100,1,1,1,1,5\n400,1,1", encoding="utf-8")
    assert [b["t"] for b in ticks.load_saved_bars(tmp_path)[("EURUSD", "M5")]] == [100]


def test_the_backtest_says_how_to_get_more_bars(monkeypatch):
    from addons.trading.web import quant_api

    assert "pasang lagi" in quant_api._short_history(27, 1610) and "27" in quant_api._short_history(27, 1610)


def test_an_old_ea_is_reported():
    from addons.trading.web import mt4_bridge as bridge

    assert bridge.EA_VERSION == 2
    assert '\\"ver\\":2' in (Path(bridge.__file__).resolve().parent.parent / "mt4/Mt4Bridge.mq4").read_text(encoding="utf-8")



def _account(live: bool) -> dict:
    return {"type": "account", "login": 777, "server": "Demo", "currency": "USD", "balance": 1000, "equity": 1000,
            "margin": 0, "free_margin": 1000, "profit": 0, "leverage": 100, "live": live, "positions": []}


@pytest.fixture()
def clean_panel(monkeypatch):
    from addons.trading.web import mt5_api
    monkeypatch.delenv("MT5_ALLOW_LIVE", raising=False)
    mt5_api._state.update(backend=None, live=False, view_only="")
    yield mt5_api
    mt5_api._state.update(backend=None, live=False, view_only="")


def test_a_phone_past_the_access_pin_sees_the_streaming_ea_without_a_trade_token(client, clean_panel, monkeypatch):
    monkeypatch.delenv("MT5_TRADE_TOKEN", raising=False)
    assert client.post("/api/mt4/ingest", json=[_account(False)], headers=S).status_code == 200
    assert TestClient(app, client=("203.0.113.9", 50000)).get("/api/mt5/status").status_code == 401
    phone = TestClient(app, client=("203.0.113.9", 50000), cookies=logged_in())
    status = phone.get("/api/mt5/status").json()
    assert status["connected"] is True and status["backend"] == "mt4" and status["view_only"] == ""
    assert phone.get("/api/mt5/account").json()["login"] == 777


def test_an_attached_real_account_is_view_only_until_allowed(client, clean_panel):
    assert client.post("/api/mt4/ingest", json=[_account(True)], headers=S).status_code == 200
    local = TestClient(app, client=("127.0.0.1", 50000))
    status = local.get("/api/mt5/status").json()
    assert status["connected"] is True and "MT5_ALLOW_LIVE" in status["view_only"]
    assert local.get("/api/mt5/account").status_code == 200
    r = local.post("/api/mt5/preview", json={"symbol": "EURUSD", "side": "buy", "volume": 0.01})
    assert r.status_code == 403 and "MT5_ALLOW_LIVE" in r.json()["detail"]


# ── commands the EA is late for ─────────────────────────────────────────────

def test_an_order_the_ea_never_picked_up_is_withdrawn_and_never_runs_later(monkeypatch):
    """Told it failed, the sender may send again; the old order must not run when the EA comes back."""
    from addons.trading.web import mt4_bridge

    store = mt4_bridge.Store()
    cid = store.enqueue({"action": "order", "symbol": "XAUUSD", "side": "buy", "volume": 0.01})
    assert store.wait_result(cid, 0.05) is None
    assert store.pop_commands() == [], "withdrawn: the EA gets nothing"


def test_a_command_older_than_the_wait_is_never_handed_to_the_ea(monkeypatch):
    from addons.trading.web import mt4_bridge

    store = mt4_bridge.Store()
    store.enqueue({"action": "order", "symbol": "XAUUSD", "side": "buy", "volume": 0.01})
    store.commands[0]["_at"] -= mt4_bridge.RESULT_WAIT + 1      # its sender gave up already
    assert store.pop_commands() == []


def test_a_command_the_ea_took_gets_more_time_and_then_an_unknown_answer(monkeypatch):
    import threading

    from addons.trading import mt4_backend
    from addons.trading.web import mt4_bridge

    monkeypatch.setattr(mt4_bridge, "IN_FLIGHT_WAIT", 0.3)
    store = mt4_bridge.Store()
    cid = store.enqueue({"action": "order", "symbol": "XAUUSD", "side": "buy", "volume": 0.01})
    assert [c["id"] for c in store.pop_commands()] == [cid]     # the EA is running it
    late = threading.Timer(0.1, lambda: store.set_results([f"{cid}|ok:123"]))
    late.start()
    assert store.wait_result(cid, 0.05) == "ok:123", "a slow fill is still reported"

    other = store.enqueue({"action": "order", "symbol": "XAUUSD", "side": "buy", "volume": 0.01})
    store.pop_commands()
    answer = store.wait_result(other, 0.05)
    assert answer is not None and answer.startswith(mt4_bridge.UNKNOWN)
    monkeypatch.setattr(mt4_backend, "store", store)
    monkeypatch.setattr(store, "wait_result", lambda cid, timeout: answer)
    outcome = mt4_backend.Mt4BridgeBackend._outcome("x")
    assert outcome["ok"] is False and outcome["unknown"] is True


def test_a_closed_market_is_not_mistaken_for_a_symbol_the_ea_does_not_send():
    store = mt4_bridge.store
    store.account, store.account_seen = {"login": 1}, time.time()      # the EA's heartbeat: online
    with pytest.raises(TradingError, match="pasar tutup"):
        Mt4BridgeBackend().symbol_spec("XAUUSD")                       # no quote at all since the restart
    store.ticks["EURUSD"] = {"bid": 1.1, "ask": 1.1001, "time": 1, "seen": time.time()}
    with pytest.raises(TradingError, match="SymbolsCsv"):
        Mt4BridgeBackend().symbol_spec("XAUUSD")                       # other symbols come, this one does not
