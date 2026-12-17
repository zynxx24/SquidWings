"""AI trading: the joined decision, the test trades, the 10/3 gate, the hearings, the pruning and the real orders.

No network and no model: the seats are fakes, the terminal is a fake, and the Rust engine is the real binary where one is built.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from addons.trading.quant import (
    ai_orders,
    ai_trading,
    council,
    memory,
    rust_trader,
    trade_court,
    trade_teacher,
)
from brain.utils import rust_worker

WALL = 1_797_300_000.0          # Tuesday 2026-12-15 02:00 UTC
SERVER = 7200.0
H1 = 3600
needs_rust = pytest.mark.skipif(not rust_worker.binary_path().exists(), reason="the Rust program is not built here")


class Terminal:
    """A terminal on the server clock that fills every order."""

    name = "fake"

    def __init__(self, wall: float = WALL) -> None:
        self.wall = wall
        self.bid, self.ask = 2000.0, 2000.2
        self.live = False
        self.equity = 10_000.0
        self.open: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.answer: dict[str, Any] | None = None

    def tick(self, symbol: str) -> dict[str, Any]:
        return {"bid": self.bid, "ask": self.ask, "time": self.wall - 1 + SERVER, "seen": self.wall - 1}

    def symbol_spec(self, symbol: str) -> dict[str, Any]:
        return {"digits": 2, "volume_min": 0.01, "volume_max": 100.0, "volume_step": 0.01, "contract_size": 100.0}

    def account(self) -> dict[str, Any]:
        return {"equity": self.equity, "live": self.live}

    def risk_per_lot(self, symbol: str, side: str, entry: float, sl: float) -> float:
        return 100.0 * abs(entry - sl)

    def positions(self) -> list[dict[str, Any]]:
        return list(self.open)

    def send(self, order: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(order)
        if self.answer is not None:
            return self.answer
        ticket = 100 + len(self.sent)
        self.open.append({"ticket": ticket, "symbol": order["symbol"], "side": order["side"], "volume": order["volume"],
                          "profit": 1.5, "swap": 0.0, "comment": order["comment"]})
        return {"ok": True, "order": ticket}

    def close(self, ticket: int, volume: float) -> dict[str, Any]:
        self.open = [p for p in self.open if p["ticket"] != ticket]
        return {"ok": True}


def rust(side: str = "buy", p: float = 0.6, stop: float = 1.5, target: float = 2.0, ev: float = 0.2) -> dict[str, Any]:
    return {"ok": True, "atr": 2.0, "best": {"name": side, "side": side, "stop_atr": stop, "target_atr": target, "p_win": p, "ev_atr": ev}}


def held(decision: str = "buy", **more: Any) -> dict[str, Any]:
    votes = [{"seat": k, "side": "buy", "confidence": 0.7} for k in council.LENS_KEYS]
    return {"id": "round1", "decision": decision, "why": "suara bersih", "atr": 2.0, "votes": votes, "rules_used": {}, **more}


def trade(r: float | None, n: int = 0, **more: Any) -> dict[str, Any]:
    status = "open" if r is None else "tp" if r > 0 else "sl"
    return {"id": f"t{n}", "symbol": "XAUUSD", "timeframe": "H1", "side": "buy", "sources": ["rust"], "entry": 2000.2, "sl": 1997.2,
            "tp": 2004.2, "atr": 2.0, "spread": 0.2, "digits": 2, "stop_atr": 1.5, "target_atr": 2.0, "opened": WALL, "opened_bar": WALL + SERVER,
            "hold_until": WALL + 8 * H1, "until_bar": WALL + SERVER + 8 * H1, "bar_offset": SERVER, "status": status, "r": r, **more}


def bars(closes: list[float], start: float = WALL + SERVER) -> list[dict[str, float]]:
    out, before = [], closes[0]
    for i, c in enumerate(closes):
        out.append({"t": start + 300 * i, "o": before, "h": max(before, c), "l": min(before, c), "c": c, "v": 1.0})
        before = c
    return out


# ── the joined decision ──────────────────────────────────────────────────────
def decide(view: Any, round_: Any, **more: Any) -> dict[str, Any]:
    return ai_trading.decide(view, round_, atr=2.0, spread=0.2, **more)


def test_rust_opens_alone_unless_the_council_takes_the_other_side():
    alone = decide(rust("buy"), held("none"))
    assert (alone["side"], alone["sources"], alone["stop_atr"], alone["target_atr"]) == ("buy", ["rust"], 1.5, 2.0)
    assert decide(rust("buy"), None)["sources"] == ["rust"], "a round that failed did not choose the other side"
    both = decide(rust("sell", stop=1.0, target=3.0), held("sell"))
    assert both["sources"] == ["rust", "dewan"] and both["target_atr"] == 3.0, "the Rust model's own plan is the one traded"


def test_a_chance_at_or_below_break_even_is_no_side():
    needed = 1 / (1 + 2.0 / 1.5)
    assert decide(rust("buy", p=needed - 0.01), held("none"))["side"] is None
    assert decide(rust("buy", p=needed + 0.01), held("none"))["side"] == "buy"
    assert decide(rust("buy", p=0.9, ev=-0.01), held("none"))["side"] is None, "it expects to lose"
    assert decide({"ok": False, "reason": "belum dilatih"}, held("none"))["side"] is None


def test_the_council_opens_by_itself_with_the_reference_exits():
    own = decide({"ok": False}, held("sell"))
    assert (own["side"], own["sources"], (own["stop_atr"], own["target_atr"])) == ("sell", ["dewan"], memory.REFERENCE)


def test_when_they_contradict_the_council_decides_unless_rust_earned_more():
    assert decide(rust("buy"), held("sell"))["side"] == "sell"
    assert decide(rust("buy"), held("sell"), weights={"rust": 1.4, "dewan": 0.9})["side"] is None
    assert decide(rust("buy"), held("sell"), weights={"rust": 0.8, "dewan": 1.2})["side"] == "sell"


def test_a_spread_as_wide_as_the_stop_keeps_it_out():
    call = ai_trading.decide(rust("buy"), held("buy"), atr=2.0, spread=1.0)
    assert call["side"] is None and "spread" in call["why"]


# ── the record ───────────────────────────────────────────────────────────────
def test_the_gate_needs_ten_ended_trades_and_at_most_three_lost_of_the_last_ten():
    wins = [trade(1.33, i) for i in range(9)]
    assert not ai_trading.gate(wins)["passed"] and "9 dari 10" in ai_trading.gate(wins)["why"]
    assert not ai_trading.gate([*wins, trade(None, 10)])["passed"], "an open trade proves nothing"
    assert ai_trading.gate([*wins[:7], *[trade(-1.0, i) for i in range(3)]])["passed"]
    assert not ai_trading.gate([*wins[:6], *[trade(-1.0, i) for i in range(4)]])["passed"]
    assert ai_trading.gate([*[trade(-1.0, i) for i in range(4)], *wins, trade(1.0, 11)])["passed"], "only the last ten count"


def test_a_source_weighs_what_its_own_trades_earned():
    trades = [trade(1.3, 1, sources=["rust"]), trade(-1.0, 2, sources=["dewan"]), trade(1.3, 3, sources=["rust", "dewan"])]
    found = ai_trading.source_records(trades)
    assert found["rust"]["weight"] > 1.0 and found["rust"]["wins"] == 2
    assert found["dewan"]["losses"] == 1 and found["rust"]["weight"] > found["dewan"]["weight"]
    assert ai_trading.source_records([])["rust"]["weight"] == 1.0


# ── the run, bar by bar ──────────────────────────────────────────────────────
@pytest.fixture()
def run(monkeypatch, tmp_path):
    """A started run on a fake terminal. ``say`` sets what the council and the Rust model answer."""
    world: dict[str, Any] = {"held": held("none"), "view": rust("buy"), "bars": bars([2000.0]), "asked": 0}
    monkeypatch.setattr(council, "FOLDER", tmp_path / "council")
    monkeypatch.setattr(ai_trading, "FOLDER", tmp_path / "ai")
    monkeypatch.setattr(memory, "history_m5", lambda symbol, backend=None, folder=None: world["bars"])

    def round_(*a: Any, **k: Any) -> dict[str, Any]:
        world["asked"] += 1
        return world["held"]

    monkeypatch.setattr(council, "round_when_ready", round_)
    monkeypatch.setattr(rust_trader, "analyse", lambda *a, **k: world["view"])
    monkeypatch.setattr(ai_trading, "_hear_in_background", lambda *a, **k: world.setdefault("hearings", []).append(a[2]["id"]))
    world["terminal"] = Terminal(WALL + 60)
    ai_trading.start("XAUUSD", ["H1"])

    def look(at: float) -> str:
        world["terminal"].wall = at
        return ai_trading.step(world["terminal"], lambda n: None, lambda s: None, now=at)

    world["look"] = look
    return world


def book() -> dict[str, Any]:
    return ai_trading.load_book("XAUUSD", "H1")


def test_start_switches_the_council_on_and_stop_switches_it_off(run):
    cfg = council.load_config()
    assert (cfg["enabled"], cfg["symbol"], cfg["timeframe"]) == (True, "XAUUSD", "H1")
    ai_trading.stop()
    assert not council.load_config()["enabled"] and not ai_trading.load_config()["running"]
    assert run["look"](WALL + 60) == "berhenti" and run["asked"] == 0, "no model is asked after Stop"


def test_a_bar_opens_one_test_trade_at_the_ask_and_no_real_order(run):
    assert "dibuka di 2000.2" in run["look"](WALL + 60)
    [t] = book()["trades"]
    assert (t["side"], t["entry"], t["sl"], t["tp"], t["status"]) == ("buy", 2000.2, 1997.2, 2004.2, "open")
    assert t["opened_bar"] - t["opened"] == SERVER and t["sources"] == ["rust"]
    assert "hanya trade uji" in t["order"] and not run["terminal"].sent
    assert run["look"](WALL + 90) == "mengikuti trade uji yang terbuka" and len(book()["trades"]) == 1


def test_a_sell_opens_at_the_bid(run):
    run["view"] = rust("sell")
    run["look"](WALL + 60)
    [t] = book()["trades"]
    assert (t["entry"], t["sl"], t["tp"]) == (2000.0, 2003.0, 1996.0)


def test_a_bar_is_decided_once_and_a_late_or_fresh_one_is_not_decided(run):
    run["view"] = {"ok": False, "reason": "belum dilatih"}
    assert run["look"](WALL + 5) == "menunggu bar tutup"
    assert "tanpa trade" in run["look"](WALL + 60)
    assert run["look"](WALL + 90) == "menunggu bar berikutnya tutup" and run["asked"] == 1
    assert run["look"](WALL + H1 + 1200) == "menunggu bar berikutnya tutup" and run["asked"] == 1, "20 minutes late"


def test_it_waits_for_the_council_and_the_rust_model(run):
    run["held"] = {"sitting": True}
    assert run["look"](WALL + 60) == "dewan sedang bersidang"
    run["held"], run["view"] = held("none"), {"ok": False, "reason": "fitur candle belum siap", "pending": True}
    assert "menunggu model Rust" in run["look"](WALL + 70) and not book()["trades"]
    run["view"] = rust("buy")
    assert "dibuka" in run["look"](WALL + 80)


def test_a_council_that_could_not_sit_is_said_and_rust_goes_on_alone(run):
    run["held"] = {"error": "Anggaran panggilan hari ini habis"}
    assert "dewan gagal bersidang: Anggaran" in run["look"](WALL + 60)
    [t] = book()["trades"]
    assert t["sources"] == ["rust"] and t["council_round"] is None and t["votes"] == {}


def test_a_closed_market_opens_nothing(run):
    run["terminal"].tick = lambda symbol: {"bid": 2000.0, "ask": 2000.2, "time": WALL - 3600 + SERVER, "seen": WALL - 3600}
    assert "pasar tutup" in ai_trading.step(run["terminal"], lambda n: None, lambda s: None, now=WALL + 60)
    assert not book()["trades"]


def test_another_symbol_waits_for_the_open_trade(run):
    run["look"](WALL + 60)
    with pytest.raises(ai_trading.AiTradingError, match="masih|Masih"):
        ai_trading.start("EURUSD", ["H1"])
    with pytest.raises(ai_trading.AiTradingError, match="Timeframe"):
        ai_trading.start("XAUUSD", ["M1"])
    with pytest.raises(ai_trading.AiTradingError, match="simbol"):
        ai_trading.start("../x", ["H1"])


def test_a_broken_book_is_kept_aside_not_written_over(run):
    path = ai_trading._book_path("XAUUSD", "H1", None)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('{"trades": [', encoding="utf-8")
    assert book()["trades"] == []
    assert [p for p in path.parent.glob("book-XAUUSD-H1.rusak-*.json")]


# ── following with the Rust engine ───────────────────────────────────────────
@needs_rust
def test_the_rust_engine_ends_a_test_trade_at_its_target_and_the_seats_are_called(run):
    run["look"](WALL + 60)
    run["bars"] = bars([2000.0, 2000.5, 2001.0])
    run["look"](WALL + 900)
    [t] = book()["trades"]
    assert t["status"] == "open" and t["r_now"] == pytest.approx((2001.0 - 2000.2) / 3.0, abs=1e-3)
    run["bars"] = bars([2000.0, 2000.5, 2001.0, 2004.5, 2004.0])
    said = run["look"](WALL + 1500)
    [t] = book()["trades"]
    assert (t["status"], t["exit"], t["r"]) == ("tp", 2004.2, 1.333) and t["closed"] == WALL + 1200, said
    assert run["hearings"] == [t["id"]]


@needs_rust
def test_a_candle_that_is_still_forming_is_not_followed_yet(run):
    run["look"](WALL + 60)
    run["bars"] = bars([2000.0, 2000.5, 1990.0])
    run["look"](WALL + 700)
    assert book()["trades"][0]["status"] == "open"
    run["look"](WALL + 901)
    assert (book()["trades"][0]["status"], book()["trades"][0]["r"]) == ("sl", -1.0)


@needs_rust
def test_after_stop_the_open_trade_is_still_seen_through(run):
    run["look"](WALL + 60)
    ai_trading.stop()
    run["bars"] = bars([2000.0, 2000.5, 1990.0])
    assert "kena SL" in run["look"](WALL + 901)
    assert "hearings" not in run, "Stop asks no model"


# ── real orders ──────────────────────────────────────────────────────────────
def proven(losses: int = 3) -> None:
    rows = [trade(-1.0 if i < losses else 1.33, i, court={"seats": []}) for i in range(10)]
    ai_trading._save_book("XAUUSD", "H1", {**book(), "trades": rows}, None)


def test_past_the_gate_the_order_carries_the_test_trades_stop_and_target(run):
    proven()
    run["look"](WALL + 60)
    [order] = run["terminal"].sent
    assert (order["side"], order["volume"], order["sl"], order["tp"]) == ("buy", 0.01, 1997.2, 2004.2)
    live = book()["orders"]["live"]
    assert live["ticket"] == 101 and live["trade"] == book()["trades"][-1]["id"]


def test_a_fourth_loss_keeps_orders_back(run):
    proven(losses=4)
    run["look"](WALL + 60)
    assert not run["terminal"].sent and "4 rugi" in book()["trades"][-1]["order"]


@pytest.mark.parametrize("allow_env", ["0", "1"])
def test_a_real_money_account_needs_both_switches(run, monkeypatch, allow_env):
    monkeypatch.setenv("MT5_ALLOW_LIVE", allow_env)
    proven()
    run["terminal"].live = True
    run["look"](WALL + 60)
    assert not run["terminal"].sent and "uang riil" in book()["trades"][-1]["order"]


def test_the_day_stops_after_its_loss_and_errors_stop_the_orders():
    terminal, state = Terminal(), ai_orders.new_state()
    assert ai_orders.may_send(state, terminal, WALL) == ""
    terminal.equity = 9_790.0
    assert "rugi hari ini" in ai_orders.may_send(state, terminal, WALL + 60)
    assert ai_orders.may_send(state, terminal, WALL + 86400) == "", "a new day begins at its own equity"
    terminal.answer = {"ok": False, "comment": "no money"}
    for _ in range(ai_orders.MAX_ERRORS):
        assert "gagal: no money" in ai_orders.open_for(state, terminal, trade(None), WALL + 86400)
    assert "order gagal berturut-turut" in ai_orders.open_for(state, terminal, trade(None), WALL + 86400)
    assert len(terminal.sent) == ai_orders.MAX_ERRORS


def test_a_position_is_closed_at_the_end_of_the_hold_and_one_closed_by_the_terminal_is_noticed():
    terminal, state = Terminal(), ai_orders.new_state()
    ai_orders.open_for(state, terminal, trade(None), WALL)
    assert ai_orders.manage(state, terminal, WALL + 60) == "" and state["live"]["profit"] == 1.5
    assert "batas waktu" in ai_orders.manage(state, terminal, WALL + 8 * H1) and not terminal.open and state["live"] is None
    ai_orders.open_for(state, terminal, trade(None), WALL + 9 * H1)
    terminal.open = []
    assert "SL, TP" in ai_orders.manage(state, terminal, WALL + 9 * H1 + 60)
    assert len(state["closed"]) == 2


def test_an_order_without_an_answer_is_looked_for_before_another_is_sent():
    terminal, state = Terminal(), ai_orders.new_state()
    terminal.answer = {"ok": False, "unknown": True, "comment": "timeout"}
    ai_orders.open_for(state, terminal, trade(None), WALL)
    assert ai_orders.may_send(state, terminal, WALL + 5) == "posisi sebelumnya masih terbuka"
    terminal.open = [{"ticket": 7, "symbol": "XAUUSD", "side": "buy", "volume": 0.01, "profit": 0.0, "comment": "ai trading H1"}]
    assert "tiket 7" in ai_orders.manage(state, terminal, WALL + 10) and state["live"]["ticket"] == 7 and state["errors"] == 0


# ── the hearing and the rules ────────────────────────────────────────────────
class Seat:
    def __init__(self, text: str | None, log: list[tuple[str, str]]) -> None:
        self.text, self.log, self.calls, self.last_error = text, log, 0, "TimeoutError: lama"
        self.timeout_s = 150.0

    def ask_text(self, prompt: str, system: str) -> str | None:
        self.calls += 1
        self.log.append((system, prompt))
        return self.text

    def close(self) -> None:
        return None


LESSON = '{"right": false, "cause": "tren", "effect": "harga terus turun", "why": "tren turun", "lesson": "Tunggu bila tren harian dan 24 bar berlawanan."}'


def hear(world: dict[str, Any], text: str | None, t: dict[str, Any]) -> tuple[str, list[tuple[str, str]]]:
    log: list[tuple[str, str]] = []
    ai_trading._save_book("XAUUSD", "H1", {**book(), "trades": [t]}, None)
    said = ai_trading.hear("XAUUSD", "H1", t, bars([2000.0, 1999.0, 1996.0]), lambda n: Seat(text, log), now=WALL + 900)
    return said, log


def test_twelve_seats_read_an_ended_trade_and_each_lesson_reaches_its_seat(run):
    council._keep_facts("XAUUSD", "H1", "round1", {"tren": {"daily": {"trend": "turun"}}}, None)
    done = trade(-1.0, 1, council_round="round1", votes={"tren": "buy"}, exit_bar=WALL + SERVER + 900)
    said, log = hear(run, LESSON, done)
    assert said == "sidang hasil selesai" and len(log) == 12
    court = book()["trades"][0]["court"]
    assert court["calls"] == 12 and all(s["lesson"] and s["kept"] for s in court["seats"])
    tren = next(p for s, p in log if "Trend follower" in s)
    assert '"my_vote":"buy"' in tren and '"trend":"turun"' in tren and '"path_atr":[-0.1,-0.6,-2.1]' in tren
    lessons = council.load("XAUUSD", "H1")["lessons"]
    assert {k: len(v) for k, v in lessons.items()} == {k: 1 for k in council.LENS_KEYS}
    assert len({x["id"] for v in lessons.values() for x in v}) == 12
    assert council.calls_today(WALL + 900) == 12, "a hearing spends the day's calls like a round"


def test_a_trade_opened_without_a_round_keeps_the_facts_of_its_moment(run, monkeypatch):
    seen = {"pool": {"momentum": {"momentum": {"rsi": 25}}}, "common": {"symbol": "XAUUSD"}}
    monkeypatch.setattr(council, "_read_market", lambda *a, **k: seen)
    run["held"] = {"error": "Anggaran panggilan hari ini habis"}
    assert "dibuka" in run["look"](WALL + 60)
    opened = book()["trades"][0]
    assert opened["council_round"] is None and opened["facts_id"]
    assert trade_court.facts_at_open(opened, [])["momentum"] == {"symbol": "XAUUSD", "momentum": {"rsi": 25}}


def test_facts_nobody_kept_are_read_again_from_the_bars_before_the_trade():
    opened = WALL + SERVER
    past = bars([2000.0 + (i % 7) for i in range(6000)], start=opened - 6000 * 300)
    later = bars([2500.0] * 12, start=opened)
    t = trade(-1.0, 1, opened_bar=opened, bar_offset=SERVER, spread=0.3)
    facts = trade_court.facts_at_open(t, past + later)
    assert {"momentum", "level"} <= set(facts) and "2500" not in str(facts), "nothing after the opening is seen"
    assert trade_court.facts_at_open(t, later) == {}, "too short a past gives no facts, not an error"


def test_a_trade_heard_without_facts_does_not_count_as_alike():
    blind = {**alike("kebetulan", "kebetulan")}
    blind["court"] = {**blind["court"], "facts": False}
    assert trade_teacher.likeness([blind, alike("tren", "tren")])["of"] == 1


def test_a_hearing_without_a_model_or_a_budget_is_put_off_not_dropped(run):
    said, _ = hear(run, None, trade(-1.0, 1))
    kept = book()["trades"][0]
    assert "ditunda" in said and "court" not in kept and "150 detik" in kept["court_error"]
    assert ai_trading._next_hearing(book(), WALL + 1000) is None, "not asked again at once"
    assert ai_trading._next_hearing(book(), WALL + 900 + ai_trading.COURT_RETRY_S)["id"] == "t1"
    council.save_config({"max_calls_day": 12})
    said, log = hear(run, LESSON, trade(-1.0, 1))
    assert "Anggaran" in said and not log, "refused before any call"


def test_a_full_book_takes_no_new_lesson_and_a_lesson_is_not_learned_twice(run):
    for n in range(council.LESSONS_MAX + 2):
        hear(run, LESSON.replace("Tunggu", f"Tunggu {n}"), trade(-1.0, n))
    hear(run, LESSON.replace("Tunggu", "Tunggu 0"), trade(-1.0, 9))
    assert all(len(v) == council.LESSONS_MAX for v in council.load("XAUUSD", "H1")["lessons"].values())


def with_rule(n: int, right: bool, used: bool) -> dict[str, Any]:
    """An ended trade the trend seat read rightly or not, with or without the rule r1 in its prompt."""
    return trade(1.0 if right else -1.0, n, council_round="x", votes={"tren": "buy"}, rules_used={"tren": ["r1@5"]} if used else {})


def rule_book() -> None:
    state = council.load("XAUUSD", "H1")
    state["rules"]["tren"] = [{"id": "r1", "text": "Ikut tren", "at": 5.0}]
    council._save_rules("XAUUSD", state, None)


def test_a_rule_that_loses_to_the_seat_without_it_is_deleted(run):
    rule_book()
    trades = [with_rule(i, i < 3, True) for i in range(10)] + [with_rule(20 + i, i < 6, False) for i in range(10)]
    [gone] = trade_court.prune("XAUUSD", "H1", trades, now=WALL)
    assert (gone["id"], gone["rate"], gone["rate_without"]) == ("r1", 0.3, 0.6)
    state = council.load("XAUUSD", "H1")
    assert state["rules"]["tren"] == [] and state["rule_log"][-1]["op"] == "pruned"


def test_one_or_two_trades_never_delete_a_rule_and_a_winning_one_stays(run):
    rule_book()
    few = [with_rule(i, False, True) for i in range(9)] + [with_rule(20 + i, True, False) for i in range(10)]
    assert trade_court.prune("XAUUSD", "H1", few, now=WALL) == []
    good = [with_rule(i, i < 7, True) for i in range(10)] + [with_rule(20 + i, i < 6, False) for i in range(10)]
    assert trade_court.prune("XAUUSD", "H1", good, now=WALL) == []
    reworded = [with_rule(i, False, True) for i in range(10)] + [with_rule(20 + i, True, False) for i in range(10)]
    for t in reworded[:10]:
        t["rules_used"] = {"tren": ["r1@4"]}
    assert trade_court.prune("XAUUSD", "H1", reworded, now=WALL) == [], "the old wording's losses are not this one's"
    assert council.load("XAUUSD", "H1")["rules"]["tren"]


def test_a_seat_that_voted_against_a_losing_trade_was_right():
    assert trade_court._right(trade(-1.0, votes={"tren": "sell"}), "tren") is True
    assert trade_court._right(trade(1.0, votes={"tren": "sell"}), "tren") is False
    assert trade_court._right(trade(1.0, votes={"tren": "none"}), "tren") is None


# ── Claude's 5W1H beside the council ─────────────────────────────────────────
def analysis(cause: str = "tren", **lenses: str) -> str:
    keys = {seat: {"cause": lenses.get(seat, cause), "why": "lilin turun"} for seat in council.LENS_KEYS}
    said = {name: f"isi {name}" for name in (*trade_teacher.QUESTIONS, "cause_why", "effect", "lesson")}
    return json.dumps({**said, "cause": cause, "lenses": keys})


@pytest.fixture()
def claude(run, monkeypatch):
    """Claude switched on as a fake that gives the analysis in ``box`` and keeps its prompts in ``log``."""
    box: dict[str, Any] = {"answer": analysis(), "log": []}
    monkeypatch.setenv("TRADING_COUNCIL_CLAUDE", "on")
    monkeypatch.setattr(council, "make_claude", lambda: Seat(box["answer"], box["log"]))
    return {**run, "box": box}


def test_claude_reads_the_trade_by_5w1h_and_is_set_beside_the_council(claude):
    council._keep_facts("XAUUSD", "H1", "round1", {"tren": {"daily": {"trend": "turun"}, "my_weight": 1.2}}, None)
    done = trade(-1.0, 1, council_round="round1", votes={"tren": "buy", "balik": "sell"}, exit_bar=WALL + SERVER + 900, best_atr=0.2, worst_atr=-1.5)
    hear(claude, LESSON, done)
    [(system, prompt)] = claude["box"]["log"]
    assert all(q in system for q in trade_teacher.QUESTIONS) and "kebetulan" in system
    assert '"trend":"turun"' in prompt and '"seats_for":["tren"]' in prompt and '"seats_against":["balik"]' in prompt
    assert "my_weight" not in prompt and "langsung melawan sampai SL" in prompt, "what is counted is not left to the model"
    assert "isi lesson" not in prompt and "harga terus turun" not in prompt, "it does not see what the seats said"
    court = book()["trades"][0]["court"]
    assert court["teacher"]["mengapa"] == "isi mengapa" and court["calls"] == 13
    assert court["compare"] == {"claude": "tren", "council": "tren", "same": True, "seats": {k: True for k in council.LENS_KEYS}}
    alike = ai_trading.status()["likeness"]
    assert (alike["same"], alike["of"], alike["goal"], alike["reached"]) == (1, 1, 20, False)
    assert ai_trading.status()["causes"] == [{"cause": "tren", "trades": 1, "wins": 0, "sum_r": -1.0}]


def test_the_seats_learn_from_claudes_earlier_readings_and_never_see_the_one_at_hand(claude):
    claude["box"]["answer"] = analysis("berita")
    hear(claude, LESSON, trade(-1.0, 1))
    first = book()["trades"][0]
    assert first["court"]["compare"]["same"] is False
    log: list[tuple[str, str]] = []
    ai_trading._save_book("XAUUSD", "H1", {**book(), "trades": [first, trade(1.3, 2)]}, None)
    ai_trading.hear("XAUUSD", "H1", trade(1.3, 2), bars([2000.0, 2004.0]), lambda n: Seat(LESSON, log), now=WALL + 1800)
    assert len(log) == 12
    assert all('"teacher_examples":[{"trade":"buy sl -1.00 R","you_said":"tren","teacher":"berita"' in prompt for _, prompt in log)
    ai_trading._save_book("XAUUSD", "H1", {**book(), "trades": [trade(1.3, 3)]}, None)
    log.clear()
    ai_trading.hear("XAUUSD", "H1", trade(1.3, 3), bars([2000.0, 2004.0]), lambda n: Seat(LESSON, log), now=WALL + 1900)
    assert all('"teacher_examples":[]' in prompt for _, prompt in log)


def test_when_only_claude_failed_only_claude_is_asked_again(claude):
    claude["box"]["answer"] = "maaf, tidak bisa"
    said, _ = hear(claude, LESSON, trade(-1.0, 1))
    kept = book()["trades"][0]
    assert "Claude belum menjawab" in said and len(kept["court"]["seats"]) == 12 and kept["court"]["compare"] is None
    assert ai_trading._next_hearing(book(), WALL + 1000) is None, "not asked again at once"
    again = ai_trading._next_hearing(book(), WALL + 900 + ai_trading.COURT_RETRY_S)
    assert again["id"] == "t1"
    claude["box"]["answer"] = analysis()
    said, log = hear(claude, LESSON, kept)
    assert said == "sidang hasil selesai" and not log, "the twelve are not asked twice"
    kept = book()["trades"][0]
    assert kept["court"]["compare"]["same"] is True and "court_error" not in kept
    given_up = {**kept["court"], "teacher": {"error": "x"}, "teacher_tries": trade_court.TEACHER_TRIES}
    assert not trade_court.teacher_waits(given_up), "a login that is gone does not hold up the line for ever"


def test_an_analysis_with_a_question_left_open_or_an_unknown_cause_is_not_taken():
    with pytest.raises(ValueError, match="kapan"):
        trade_teacher.parse(json.dumps({**json.loads(analysis()), "kapan": ""}))
    with pytest.raises(ValueError, match="sebab tidak dikenal"):
        trade_teacher.parse(analysis("bintang"))
    with pytest.raises(ValueError, match="tanpa JSON"):
        trade_teacher.parse("tidak tahu")
    assert trade_teacher.cause_of(" Luar_Lensa ", outside=True) == "luar lensa" and trade_teacher.cause_of("luar lensa") == ""


def test_the_councils_cause_is_the_one_most_of_its_weight_names():
    seats = [{"seat": "tren", "cause": "tren"}, {"seat": "balik", "cause": "level"}, {"seat": "level", "cause": "level"},
             {"seat": "berita", "cause": "luar lensa"}, {"seat": "makro", "error": "lama"}]
    assert trade_teacher.council_cause(seats, {}) == "level"
    assert trade_teacher.council_cause(seats, {"tren": 2.5}) == "tren"
    assert trade_teacher.council_cause(seats[:2], {}) == "", "a tie names nothing"
    assert trade_teacher.council_cause(seats[3:], {}) == "", "no seat's lens showed it"
    found = trade_teacher.compare({"cause": "level", "lenses": {"tren": {"cause": "tren"}, "berita": {"cause": "berita"}}}, seats, {})
    assert found == {"claude": "level", "council": "level", "same": True, "seats": {"tren": True, "berita": False}}
    assert trade_teacher.compare({"error": "x"}, seats, {}) is None


def alike(claude: str, ours: str) -> dict[str, Any]:
    return trade(1.0, court={"compare": {"claude": claude, "council": ours, "same": claude == ours, "seats": {"tren": claude == ours}}})


def test_the_goal_is_98_percent_of_the_newest_trades():
    same, other = alike("tren", "tren"), alike("berita", "tren")
    reached = lambda trades: trade_teacher.likeness(trades)["reached"]  # noqa: E731
    assert not reached([same] * 19) and reached([same] * 20)
    assert not reached([same] * 10 + [other] + [same] * 19), "19 of 20 is 95%"
    assert reached([other] * 5 + [same] * 20), "what they missed while learning does not count forever"
    assert reached([same] * 39 + [other] + [same] * 10), "49 of 50 is 98%"
    assert not reached([same] * 30 + [other] + [same] * 8 + [other] + [same] * 10), "48 of 50 is not"


def test_the_likeness_stands_beside_luck_and_needs_twenty_trades():
    same_word = trade_teacher.likeness([alike("tren", "tren")] * 19)
    assert same_word["same"] == 19 and not same_word["reached"] and same_word["luck"] == 1.0, "always the same word: no skill shown"
    mixed = trade_teacher.likeness([alike("tren", "tren"), alike("level", "level")] * 10 + [alike("berita", "tren")])
    assert not mixed["reached"] and mixed["same"] == 20 and mixed["recent"] == 19 and mixed["streak"] == 0 and mixed["luck"] < 0.5 < mixed["rate"]
    assert mixed["by_seat"]["tren"] == {"same": 20, "of": 21}
    assert trade_teacher.likeness([trade(1.0)]) | {"by_seat": 0} == {"same": 0, "of": 0, "goal": 20, "share": 0.98, "recent": 0, "reached": False, "streak": 0,
                                                                    "rate": None, "luck": None, "by_seat": 0}


@pytest.mark.parametrize(("over", "words"), [
    ({"r": -1.0, "best_atr": 1.2, "worst_atr": -1.5}, "sempat untung"), ({"r": -1.0, "best_atr": 0.3, "worst_atr": -1.5}, "langsung melawan"),
    ({"r": 1.3, "best_atr": 2.0, "worst_atr": -0.2}, "searah"), ({"r": 1.3, "best_atr": 2.0, "worst_atr": -1.1}, "berbalik ke TP"),
    ({"r": 0.2, "status": "time"}, "waktunya habis")])
def test_the_effect_is_counted_from_the_path(over, words):
    assert words in trade_teacher.effect_of({**trade(over["r"]), **over})


# ── the page ─────────────────────────────────────────────────────────────────
def test_the_status_is_json_and_holds_what_the_page_shows(run, tmp_path: Path):
    run["look"](WALL + 60)
    out = json.loads(json.dumps(ai_trading.status()))
    [frame] = out["frames"]
    assert frame["timeframe"] == "H1" and frame["open"]["side"] == "buy" and frame["gate"]["needed"] == 10 and len(out["council"]["seats"]) == 12
    assert out["config"]["running"] and "rules_used" not in frame["open"] and "dibuka di 2000.2" in frame["note"]
    empty = ai_trading.status(folder=tmp_path / "kosong")
    assert empty["trades"] == [] and empty["frames"] == [] and empty["timeframes"] == list(ai_trading.FRAMES)


# ── every timeframe at once ──────────────────────────────────────────────────
def test_one_start_runs_every_timeframe_with_its_own_trades(run):
    ai_trading.stop()
    assert ai_trading.start("XAUUSD")["timeframes"] == ["M15", "M30", "M45", "H1", "D1", "W1"]
    assert council.load_config()["timeframe"] == "H1"
    said = run["look"](WALL + 60)
    opened = {tf: ai_trading.load_book("XAUUSD", tf)["trades"] for tf in ai_trading.FRAMES}
    closing = [tf for tf in ai_trading.FRAMES if WALL + 60 + SERVER - memory.bar_start(WALL + 60 + SERVER, memory.TIMEFRAMES[tf]) <= memory.decide_within(tf)]
    assert {"M15", "H1"} <= set(closing) and [tf for tf, trades in opened.items() if trades] == closing, said
    [quarter], [hour] = opened["M15"], opened["H1"]
    assert quarter["hold_until"] - quarter["opened"] == 16 * 900 and hour["hold_until"] - hour["opened"] == 8 * 3600
    assert {f["timeframe"]: bool(f["open"]) for f in ai_trading.status()["frames"]} == {tf: tf in closing for tf in ai_trading.FRAMES}


def test_below_an_hour_the_council_is_asked_only_when_rust_sees_a_plan(run):
    ai_trading.stop()
    ai_trading.start("XAUUSD", ["M15"])
    assert not council.load_config()["enabled"], "its own loop would sit on every bar"
    run["view"] = {**rust("buy"), "best": {**rust("buy")["best"], "p_win": 0.1}}
    assert "dewan tidak ditanya" in run["look"](WALL + 60) and run["asked"] == 0
    assert ai_trading.load_book("XAUUSD", "M15")["last_bar"] > 0, "the bar is decided: not looked at again"
    run["view"] = rust("buy")
    assert "dibuka" in run["look"](WALL + 60 + 900) and run["asked"] == 1


def test_one_timeframe_that_fails_does_not_stop_the_others(run, monkeypatch):
    ai_trading.stop()
    ai_trading.start("XAUUSD", ["M15", "H1"])
    real = ai_trading._step_frame

    def broken(backend, cfg, timeframe, *a, **k):
        if timeframe == "M15":
            raise RuntimeError("berkas rusak")
        return real(backend, cfg, timeframe, *a, **k)

    monkeypatch.setattr(ai_trading, "_step_frame", broken)
    with pytest.raises(RuntimeError, match="berkas rusak"):
        run["look"](WALL + 60)
    assert len(book()["trades"]) == 1 and ai_trading.status()["frames"][0]["note"] == "gagal: berkas rusak"


def test_a_rule_is_judged_on_the_trades_of_every_timeframe(run):
    ai_trading.stop()
    ai_trading.start("XAUUSD", ["M15", "H1"])
    ai_trading._save_book("XAUUSD", "M15", {"trades": [trade(1.0, 1)], "last_bar": 0.0, "dropped": [], "orders": {}}, None)
    ai_trading._save_book("XAUUSD", "H1", {"trades": [trade(-1.0, 2)], "last_bar": 0.0, "dropped": [], "orders": {}}, None)
    assert {t["id"] for t in ai_trading._shared("XAUUSD", "H1", None)} == {"t1", "t2"}
    assert ai_trading.trade("t1")["r"] == 1.0 and ai_trading.status()["results"]["trades"] == 2
