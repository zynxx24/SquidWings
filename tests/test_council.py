"""Dewan 12 analis: twelve LLM seats, each reading its own part of the evidence, vote on every closed bar.

The votes are weighted by how each seat's earlier votes ended, every round is followed as a virtual buy and sell, and real
orders wait for the 10/3 gate. No network: the seats are fake traders.
"""

from __future__ import annotations

import math
import threading
from typing import Any

import numpy as np
import pytest

from addons.trading.quant import analyst, autotrade, council, memory

WALL = 1_797_300_000.0          # Tuesday 2026-12-15 02:00 UTC
SERVER = 7200.0                 # MetaQuotes-Demo in winter: UTC+2
H1 = 3600


# ── fakes ──────────────────────────────────────────────────────────────────────
class Feed:
    """A terminal whose quotes carry the server time and, like the MT4 bridge, when they arrived."""

    name = "fake"

    def __init__(self, wall: float = WALL, quiet: float = 0.0) -> None:
        self.wall, self.quiet = wall, quiet

    def tick(self, symbol: str) -> dict[str, Any]:
        last = self.wall - 1 - self.quiet
        return {"bid": 2000.0, "ask": 2000.2, "time": last + SERVER, "seen": last}

    def symbol_spec(self, symbol: str) -> dict[str, Any]:
        return {"digits": 2}


def m5_history(end_server: float, days: int = 30, seed: int = 3) -> list[dict[str, float]]:
    """A random walk of M5 bars on the server clock, the last one forming at ``end_server``."""
    rng = np.random.default_rng(seed)
    last = end_server // 300 * 300
    count = days * 288
    out, price = [], 2000.0
    for i in range(count):
        step = float(rng.normal(0, 0.8))
        o, c = price, price + step
        out.append({"t": last - 300 * (count - 1 - i), "o": o, "h": max(o, c) + 0.3, "l": min(o, c) - 0.3, "c": c, "v": 1.0})
        price = c
    return out


def plan(side: str, stop: float = 1.5, target: float = 2.0) -> dict[str, Any]:
    return {"plan": 0 if side == "buy" else 1, "name": f"{side} SL{stop}/TP{target}", "side": side, "stop_atr": stop,
            "target_atr": target, "p_target": 0.5, "p_stop": 0.4, "ev_atr": 0.2, "edge_atr": 0.1}


class Mind:
    """A trained brain that sees a market and its past."""

    folder = None
    ready = True

    def __init__(self, ok: bool = True) -> None:
        self.ok = ok

    def analyse(self, backend: Any, *, now: float, **kw: Any) -> dict[str, Any]:
        if not self.ok:
            return {"ok": False, "reason": "belum dilatih"}
        buy, sell = plan("buy"), plan("sell")
        return {"ok": True, "atr": 2.0, "hold_bars": 8, "best": buy, "plans": [buy, sell], "best_buy": buy, "best_sell": sell,
                "exam": {"passed": True, "verdict": "lulus"}, "take": True, "threshold_atr": 0.1,
                "similar": {"plans": [{"name": "buy SL1.5/TP2", "avg_r": 0.3}], "count": 40},
                "conditions_now": {"session": {"avg_r": 0.2}}, "regime_now": {"name": "trend"}, "drivers": ["atr naik"]}

    def maybe_train(self, backend: Any) -> bool:
        return False


class Seat:
    """A fake model client. ``answers`` maps a seat key to its answer (default: buy at 0.8)."""

    def __init__(self, log: list[tuple[str, dict[str, Any]]], answers: dict[str, dict[str, Any] | None]) -> None:
        self.log, self.answers = log, answers
        self.calls, self.cost_usd, self.model, self.last_error, self.why_unavailable = 0, 0.001, "fake-model", "", ""
        self.timeout_s = council.SEAT_TIMEOUT_S

    def decide(self, facts: dict[str, Any], system: str | None = None) -> dict[str, Any] | None:
        self.calls += 1
        key = (system or "").split("Your seat: ")[1].split(".")[0]
        self.log.append((key, facts))
        answer = self.answers.get(key, {"side": "buy", "confidence": 0.8, "why": "naik"})
        if answer is None:
            self.last_error = "TimeoutError: no answer"
        return answer

    def close(self) -> None:
        return None


def seats(answers: dict[str, dict[str, Any] | None] | None = None) -> tuple[Any, list[tuple[str, dict[str, Any]]]]:
    log: list[tuple[str, dict[str, Any]]] = []
    lock = threading.Lock()

    def make(calls: int) -> Seat:
        with lock:
            return Seat(log, answers or {})

    return make, log


NEWS = {"mood": {"label": "condong naik", "score": 0.3}, "brief": "Emas naik setelah data inflasi.",
        "calendar": {"near_high": False, "next_high": {"title": "NFP", "in_min": 600}}}


@pytest.fixture()
def market(monkeypatch, tmp_path):
    """The terminal, its history and the council's folder; the candle model is off so its seat has nothing to read."""
    monkeypatch.setenv("CANDLE_LM_OFF", "1")
    history = m5_history(WALL + SERVER)
    monkeypatch.setattr(memory, "history_m5", lambda symbol, backend=None, folder=None: history)
    return {"feed": Feed(), "folder": tmp_path, "history": history}


def hold(market: dict[str, Any], answers: dict[str, dict[str, Any] | None] | None = None, **kw: Any) -> tuple[dict[str, Any], list]:
    make, log = seats(answers)
    held = council.round_for_bar(market["feed"], "XAUUSD", "H1", make, news=lambda: NEWS, now=market["feed"].wall,
                                 brain=kw.pop("brain", Mind()), folder=market["folder"], **kw)
    return held, log


# ── the vote ───────────────────────────────────────────────────────────────────
def votes(sides: list[tuple[str, str | None, float]]) -> list[dict[str, Any]]:
    return [{"seat": key, "side": side, "confidence": c} for key, side, c in sides]


def test_the_vote_needs_a_quorum_and_a_clear_net():
    ones = {k: 1.0 for k in council.SEAT_KEYS}
    keys = council.SEAT_KEYS
    seven = votes([(k, "buy", 0.9) for k in keys[:7]] + [(k, None, 0.0) for k in keys[7:]])
    assert council.tally(seven, ones)["decision"] == "none", "seven answers are no quorum"
    assert "kuorum" in council.tally(seven, ones)["why"]
    split = votes([(k, "buy", 0.8) for k in keys[:6]] + [(k, "sell", 0.8) for k in keys[6:]])
    assert council.tally(split, ones) | {"why": ""} == {"decision": "none", "net": 0.0, "answered": 12,
                                                        "counts": {"buy": 6, "sell": 6, "none": 0}, "why": ""}
    lean = votes([(k, "sell", 0.6) for k in keys[:6]] + [(k, "none", 0.5) for k in keys[6:]])
    out = council.tally(lean, ones)
    assert out["decision"] == "sell" and out["net"] == pytest.approx(-0.3), "waits count in the weight, not in the side"


def test_a_seat_that_has_earned_weight_outvotes_one_that_has_lost():
    keys = council.SEAT_KEYS
    ballot = votes([(keys[0], "buy", 0.9), (keys[1], "sell", 0.9)] + [(k, "none", 0.5) for k in keys[2:]])
    even = council.tally(ballot, {k: 1.0 for k in keys})
    assert even["decision"] == "none"
    trusted = council.tally(ballot, {k: 1.0 for k in keys} | {keys[0]: 4.0, keys[1]: 0.2})
    assert trusted["decision"] == "buy" and trusted["net"] > council.THRESHOLD


# ── the weights ────────────────────────────────────────────────────────────────
def test_the_weights_follow_the_results_and_stay_around_one():
    keys = council.SEAT_KEYS
    start = {k: 1.0 for k in keys}
    after = council.hedge(start, {keys[0]: 1.333, keys[1]: -1.0, keys[2]: 0.0})     # keys[3:] did not answer
    assert after[keys[0]] > after[keys[2]] > after[keys[1]], "a win lifts, a loss lowers, a wait sits between"
    assert after[keys[3]] == after[keys[11]] == pytest.approx(after[keys[2]]), "a seat that did not answer is left alone"
    assert sum(after.values()) == pytest.approx(len(keys)), "the mean stays 1"
    lost = start
    for _ in range(200):
        lost = council.hedge(lost, {keys[1]: -1.0} | {k: 0.0 for k in keys if k != keys[1]})
    assert lost[keys[1]] >= council.SHARE * 0.9, "the fixed share keeps a losing seat from vanishing, so it can come back"
    assert council.hedge(start, {keys[0]: 50.0})[keys[0]] == council.hedge(start, {keys[0]: council.CLIP_R})[keys[0]], \
        "one lucky round counts at most CLIP_R"


# ── what each seat reads ───────────────────────────────────────────────────────
def test_each_seat_reads_its_own_lens(market):
    held, log = hold(market)
    read = {key: set(facts) for key, facts in log}
    assert "news_brief" in read["berita"] and "last_candles" not in read["berita"]
    assert "brain" in read["kuant"] and "news_mood" not in read["kuant"] and "last_candles" not in read["kuant"]
    assert "similar_past" in read["sejarah"] and "brain" not in read["sejarah"]
    assert "momentum" in read["momentum"] and "levels" not in read["momentum"]
    assert len(dict(log)["tren"]["last_candles"]) == 24 and len(dict(log)["skeptis"]["last_candles"]) == 6
    for key, facts in log:
        assert {"symbol", "exits", "atr", "my_record", "my_weight"} <= set(facts), key
        assert facts["exits"] == {"stop_atr": 1.5, "target_atr": 2.0, "hold_bars": 8,
                                  "break_even_win_rate": facts["exits"]["break_even_win_rate"]}
        assert facts["exits"]["break_even_win_rate"] == round((1 + 0.2 / 3.0) / (1 + 2.0 / 1.5), 3), \
            "(1 + c) / (1 + T/S): the spread of 0.2 is 0.067 of a 1.5 x 2.0 stop"


def test_a_seat_without_its_own_facts_is_not_asked(market):
    held, log = hold(market)
    asked = {key for key, _ in log}
    silent = {v["seat"] for v in held["votes"] if v["side"] is None}
    assert {"candle", "makro"} <= silent, "no candle model and no macro series in a test folder"
    assert not asked & {"candle", "makro"}
    assert held["calls"] == len(asked) == len(log), "one call per seat asked, none for the rest"
    for v in held["votes"]:
        if v["seat"] in ("candle", "makro"):
            assert v["error"] == "tidak ada data untuk sudut pandang ini" and v["calls"] == 0
    untrained, log2 = hold({**market, "folder": market["folder"] / "b"}, brain=Mind(ok=False))
    assert not {key for key, _ in log2} & {"kuant", "sejarah"}, "an untrained brain: its seats sit the round out"
    assert untrained["atr"] == pytest.approx(council.atr_of(memory.resample(market["history"], H1, WALL + SERVER)))


# ── a round ────────────────────────────────────────────────────────────────────
def test_a_round_on_a_bar_is_held_once_and_shared(market):
    held, log = hold(market)
    assert held["bar"] == (WALL + SERVER) // H1 * H1, "the bar that just closed, on the server clock"
    assert held["decision"] == "buy" and held["net"] == pytest.approx(0.8) and held["answered"] >= council.QUORUM
    assert held["virtual"]["buy"] == {"entry": 2000.2, "stop": 1997.2, "target": 2004.2, "status": "open"}
    assert held["virtual"]["sell"] == {"entry": 2000.0, "stop": 2003.0, "target": 1996.0, "status": "open"}
    again, log2 = hold(market)
    assert again["id"] == held["id"] and not log2, "the auto trade gets the loop's round: no second twelve calls"
    stored = council.load("XAUUSD", "H1", market["folder"])["rounds"]
    assert [r["id"] for r in stored] == [held["id"]]


def test_failed_seats_cost_their_vote_not_the_round(market):
    held, _ = hold(market, answers={"tren": None, "balik": None, "level": None, "waktu": None})
    failed = [v for v in held["votes"] if v.get("error") == "tidak menjawab dalam 150 detik"]
    assert len(failed) == 4, "a timeout says how long the seat waited"
    assert held["decision"] == "none" and "kuorum" in held["why"], "too few answered: the council waits"


def test_the_day_has_a_budget_of_calls(market):
    first, _ = hold(market)
    later = Feed(WALL + H1)
    make, log = seats()
    with pytest.raises(council.CouncilError, match="Anggaran panggilan hari ini habis"):
        council.round_for_bar(later, "XAUUSD", "H1", make, now=later.wall, brain=Mind(), folder=market["folder"],
                              max_calls_day=first["calls"] + 5)
    assert not log, "refused before any call"


def test_no_model_says_why_before_any_call(market):
    def broken(calls: int) -> Any:
        raise RuntimeError("model 'x' is not served")

    with pytest.raises(council.CouncilError, match="Model LLM tidak tersedia: model 'x' is not served"):
        council.round_for_bar(market["feed"], "XAUUSD", "H1", broken, now=WALL, brain=Mind(), folder=market["folder"])


# ── following and learning ─────────────────────────────────────────────────────
def rally(after_server: float, price: float = 2000.0) -> list[dict[str, float]]:
    """After the round the price climbs 1 a bar: the buy reaches its target, the sell its stop."""
    start = after_server // 300 * 300 + 300
    return [{"t": start + 300 * i, "o": price + i, "h": price + i + 1.0, "l": price + i - 0.2, "c": price + i + 1.0, "v": 1.0}
            for i in range(12)]


def test_a_round_is_followed_both_ways_and_every_seat_learns_its_result(market):
    answers = {"balik": {"side": "sell", "confidence": 0.7, "why": "jenuh"}, "berita": {"side": "none", "confidence": 0.5, "why": "sepi"}}
    held, _ = hold(market, answers=answers)
    state = council.update("XAUUSD", "H1", rally(WALL + SERVER), market["folder"])
    done = state["rounds"][-1]
    assert done["virtual"]["buy"]["status"] == "target" and done["virtual"]["buy"]["r"] == pytest.approx(4.0 / 3, abs=1e-3)
    assert done["virtual"]["sell"]["status"] == "stop" and done["virtual"]["sell"]["r"] == pytest.approx(-1.0)
    assert done["scored"] and done["council_r"] == pytest.approx(4.0 / 3, abs=1e-3)
    by_seat = {v["seat"]: v for v in done["votes"]}
    assert by_seat["tren"]["r"] == pytest.approx(4.0 / 3, abs=1e-3) and by_seat["balik"]["r"] == pytest.approx(-1.0)
    assert by_seat["berita"]["r"] == 0.0 and "r" not in by_seat["candle"]
    w = state["weights"]
    assert w["tren"] > w["berita"] > w["balik"]
    assert w["candle"] == pytest.approx(w["berita"]), "a seat that did not answer is left alone, like a wait that earned 0"
    again = council.update("XAUUSD", "H1", rally(WALL + SERVER), market["folder"])
    assert again["weights"] == w, "a round is learned from once"
    assert council.load("XAUUSD", "H1", market["folder"])["rounds"][-1]["virtual"]["buy"]["closed_at"] < WALL + H1, \
        "the close time is on the wall clock the round was asked on"


def test_the_next_round_shows_each_seat_its_own_record(market):
    hold(market, answers={"balik": {"side": "sell", "confidence": 0.7, "why": "jenuh"}})
    council.update("XAUUSD", "H1", rally(WALL + SERVER), market["folder"])
    later = Feed(WALL + 9 * H1)
    make, log = seats()
    council.round_for_bar(later, "XAUUSD", "H1", make, now=later.wall, brain=Mind(), folder=market["folder"])
    record = dict(log)
    assert record["tren"]["my_record"]["wins"] == 1 and record["tren"]["my_record"]["last"] == [{"side": "buy", "r": 1.333}]
    assert record["balik"]["my_record"]["losses"] == 1
    assert record["tren"]["my_weight"] > 1 > record["balik"]["my_weight"]


# ── the record and the gate ────────────────────────────────────────────────────
def scored(decision: str, buy_r: float, sell_r: float) -> dict[str, Any]:
    council_r = {"buy": buy_r, "sell": sell_r}.get(decision)
    return {"decision": decision, "scored": True, "council_r": council_r, "votes": [],
            "virtual": {"buy": {"status": "x", "r": buy_r}, "sell": {"status": "x", "r": sell_r}}}


def state_of(rounds: list[dict[str, Any]]) -> dict[str, Any]:
    return {"weights": {k: 1.0 for k in council.SEAT_KEYS}, "rounds": rounds}


def test_real_orders_wait_for_ten_trades_with_at_most_three_lost():
    win, loss = scored("buy", 1.333, -1.0), scored("sell", 1.333, -1.0)
    nine = state_of([win] * 6 + [loss] * 3)
    assert not council.record(nine)["gate"]["passed"] and "baru 9 dari 10" in council.record(nine)["gate"]["why"]
    ten = state_of([loss] * 5 + [win] * 7 + [loss] * 3)       # the last ten: 7 won, 3 lost
    gate = council.record(ten)["gate"]
    assert gate["passed"] and gate["trades"] == 15 and gate["losses_last"] == 3
    four = state_of([win] * 6 + [loss] * 4)
    assert not council.record(four)["gate"]["passed"] and "4 rugi" in council.record(four)["gate"]["why"]
    waits = state_of([win] * 6 + [loss] * 3 + [scored("none", 1.333, -1.0)] * 5)
    assert council.record(waits)["gate"]["trades"] == 9, "a wait is no trade"


def test_the_record_stands_beside_a_coin_and_always_buy_or_sell_on_the_same_rounds():
    rounds = [scored("buy", 1.333, -1.0), scored("sell", -1.0, 1.333), scored("buy", -1.0, 1.333), scored("none", 1.333, -1.0)]
    out = council.record(state_of(rounds))
    assert out["council"]["trades"] == 3 and out["council"]["sum_r"] == pytest.approx(1.333 + 1.333 - 1.0)
    same = out["baseline_same"]
    assert same["rounds"] == 3 and same["coin"] == pytest.approx(0.333 / 2, abs=1e-3), "each round: (1.333 - 1) / 2"
    assert same["always_buy"] == pytest.approx(round((1.333 - 2.0) / 3, 3)) and same["always_sell"] == pytest.approx(round((-1.0 + 2.666) / 3, 3))
    assert out["baseline_all"]["rounds"] == 4


# ── the loop ───────────────────────────────────────────────────────────────────
def test_the_loop_asks_once_a_bar_has_closed_and_only_then(market):
    folder = market["folder"]
    make, log = seats()
    close = (WALL + SERVER) // H1 * H1 + H1                          # the next H1 close on the server clock
    feed = Feed(close - SERVER + 5)
    assert council.step(feed, make, lambda s: NEWS, now=feed.wall, folder=folder) == "mati"
    council.save_config({"enabled": True, "symbol": "XAUUSD", "timeframe": "H1"}, folder)
    history = m5_history(close + 5)
    memory_history = lambda symbol, backend=None, folder=None: history     # noqa: E731
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(memory, "history_m5", memory_history)
        mp.setattr(council.brain_mod, "get_brain", lambda symbol, timeframe: Mind())
        assert council.step(feed, make, lambda s: NEWS, now=feed.wall, folder=folder) == "menunggu bar tutup"
        assert not log
        feed.wall = close - SERVER + 15
        assert council.step(feed, make, lambda s: NEWS, now=feed.wall, folder=folder) == "ronde selesai: beli"
        asked = len(log)
        assert asked >= council.QUORUM
        assert "sudah diputuskan" in council.step(feed, make, lambda s: NEWS, now=feed.wall + 30, folder=folder)
        assert len(log) == asked
        feed.wall = close - SERVER + H1 + 1200                         # switched on twenty minutes into the next bar
        assert "tengah bar" in council.step(feed, make, lambda s: NEWS, now=feed.wall, folder=folder)
        quiet = Feed(close - SERVER + 2 * H1 + 15, quiet=3 * 3600)    # Saturday: the last quote is hours old
        assert "pasar tutup" in council.step(quiet, make, lambda s: NEWS, now=quiet.wall, folder=folder)
    assert len(log) == asked


def test_the_button_refuses_a_second_round_on_the_same_bar(market):
    hold(market)
    make, log = seats()
    with pytest.raises(council.CouncilError, match="sudah diputuskan"):
        council.ask_now(market["feed"], "XAUUSD", "H1", make, now=WALL, folder=market["folder"])


def test_the_settings_say_what_is_wrong(tmp_path):
    with pytest.raises(council.CouncilError, match="Pilih simbol"):
        council.save_config({"enabled": True}, tmp_path)
    with pytest.raises(council.CouncilError, match="Panggilan per hari"):
        council.save_config({"max_calls_day": 5}, tmp_path)
    with pytest.raises(council.CouncilError, match="Timeframe"):
        council.save_config({"timeframe": "D1"}, tmp_path)
    assert council.save_config({"symbol": "XAUUSD", "enabled": True, "max_calls_day": 120}, tmp_path)["max_calls_day"] == 120
    assert council.load_config(tmp_path)["enabled"] is True


# ── the auto trade ─────────────────────────────────────────────────────────────
def test_the_auto_trade_in_council_mode_sends_only_past_the_gate(monkeypatch, tmp_path):
    feed = Feed()
    with pytest.raises(ValueError, match="dewan"):
        autotrade.AutoTrader(feed, "XAUUSD", "H1", brain=Mind(), mode="dewan", folder=tmp_path)
    make, _ = seats()
    run = autotrade.AutoTrader(feed, "XAUUSD", "H1", brain=Mind(), mode="dewan", council_trader=make, folder=tmp_path)
    held = {"id": "r1", "decision": "buy", "net": 0.55, "atr": 2.0, "why": "suara bersih +0.55 (9 beli, 1 jual, 2 tunggu)"}
    monkeypatch.setattr(council, "round_when_ready", lambda *a, **kw: held)
    monkeypatch.setattr(council, "update", lambda *a, **kw: {})
    monkeypatch.setattr(memory, "history_m5", lambda symbol, backend=None, folder=None: [])
    monkeypatch.setattr(council, "gate", lambda symbol, timeframe, folder=None: {"passed": False, "why": "baru 4 dari 10 transaksi simulasi selesai"})
    shut = run._decide(2000.0, 2000.2, WALL)
    assert shut["side"] == 0 and "10/3" in shut["why"] and "baru 4 dari 10" in shut["why"]
    monkeypatch.setattr(council, "gate", lambda symbol, timeframe, folder=None: {"passed": True, "why": "lolos"})
    go = run._decide(2000.0, 2000.2, WALL)
    assert go["side"] == 1 and (go["stop_atr"], go["target_atr"]) == memory.REFERENCE and go["source"] == "dewan"
    assert go["council_round"] == "r1" and math.isclose(go["net"], 0.55) and go["atr"] == 2.0


def test_the_analyst_follow_is_the_one_the_council_uses():
    assert council.analyst.follow is analyst.follow


# ── slow seats ─────────────────────────────────────────────────────────────────
class Moving(Feed):
    """A terminal whose price moves while the seats think, as it does over a minute of slow answers."""

    def __init__(self, wall: float = WALL) -> None:
        super().__init__(wall)
        self.moved = False

    def tick(self, symbol: str) -> dict[str, Any]:
        quote = super().tick(symbol)
        return {**quote, "bid": 2003.0, "ask": 2003.2} if self.moved else quote


def test_the_virtual_trades_enter_at_the_price_once_the_votes_are_in(market):
    feed = Moving()
    make, _ = seats()

    def thinking(calls: int) -> Seat:
        seat = make(calls)
        answer = seat.decide

        def decide(facts: dict[str, Any], system: str | None = None) -> dict[str, Any] | None:
            feed.moved = True
            return answer(facts, system)

        seat.decide = decide  # type: ignore[method-assign]
        return seat

    held = council.round_for_bar(feed, "XAUUSD", "H1", thinking, news=lambda: NEWS, now=feed.wall, brain=Mind(),
                                 folder=market["folder"])
    assert held["virtual"]["buy"] == {"entry": 2003.2, "stop": 2000.2, "target": 2007.2, "status": "open"}
    assert held["virtual"]["sell"] == {"entry": 2003.0, "stop": 2006.0, "target": 1999.0, "status": "open"}
    assert held["asked_at"] <= held["decided_at"] and held["hold_until"] == pytest.approx(held["decided_at"] + 8 * H1)


def test_the_auto_trade_reads_the_round_without_waiting_for_slow_seats(market, monkeypatch):
    monkeypatch.setattr(council, "_background", {})
    monkeypatch.setattr(council.brain_mod, "get_brain", lambda symbol, timeframe: Mind())
    feed, folder = market["feed"], market["folder"]
    make, log = seats()
    with council._round_lock("XAUUSD", "H1"):                      # the loop is sitting on this bar
        assert council.round_when_ready(feed, "XAUUSD", "H1", make, now=feed.wall, folder=folder) == {"sitting": True}
    assert not log, "nothing asked while another round sits"
    started = council.round_when_ready(feed, "XAUUSD", "H1", make, news=lambda: NEWS, now=feed.wall, folder=folder)
    assert started == {"sitting": True}, "no round and no one sitting (the loop may be off): one starts in the background"
    council._background[("XAUUSD", "H1")]["thread"].join(10)
    held = council.round_when_ready(feed, "XAUUSD", "H1", make, now=feed.wall, folder=folder)
    assert held["decision"] == "buy" and held["bar"] == (WALL + SERVER) // H1 * H1
    asked = len(log)
    assert council.round_when_ready(feed, "XAUUSD", "H1", make, now=feed.wall, folder=folder)["id"] == held["id"]
    assert len(log) == asked >= council.QUORUM, "read again, not asked again"


def test_a_round_started_for_the_auto_trade_that_failed_says_why(market, monkeypatch):
    monkeypatch.setattr(council, "_background", {})
    monkeypatch.setattr(council.brain_mod, "get_brain", lambda symbol, timeframe: Mind())
    feed, folder = market["feed"], market["folder"]

    def broken(calls: int) -> Any:
        raise RuntimeError("model 'x' is not served")

    assert council.round_when_ready(feed, "XAUUSD", "H1", broken, now=feed.wall, folder=folder) == {"sitting": True}
    council._background[("XAUUSD", "H1")]["thread"].join(10)
    again = council.round_when_ready(feed, "XAUUSD", "H1", broken, now=feed.wall, folder=folder)
    assert again == {"error": "Model LLM tidak tersedia: model 'x' is not served"}, "said once, not started over and over"


class Desk(Feed):
    """A demo account for the auto trade: quotes on the server clock, fills at once, records the orders."""

    def __init__(self, wall: float) -> None:
        super().__init__(wall)
        self.mid, self.sent = 2000.1, []

    def tick(self, symbol: str) -> dict[str, Any]:
        return {**super().tick(symbol), "bid": round(self.mid - 0.1, 2), "ask": round(self.mid + 0.1, 2)}

    def account(self) -> dict[str, Any]:
        return {"equity": 10_000.0, "balance": 10_000.0, "live": False}

    def send(self, order: dict[str, Any]) -> dict[str, Any]:
        self.sent.append(order)
        return {"ok": True, "order": 500 + len(self.sent)}

    def positions(self) -> list[dict[str, Any]]:
        return [{"ticket": 500 + i, "symbol": o["symbol"], "side": o["side"], "volume": o["volume"], "open_price": self.mid,
                 "price": self.mid, "sl": o["sl"], "tp": None, "profit": 0.0, "swap": 0.0} for i, o in enumerate(self.sent, 1)]

    def modify(self, ticket: int, sl: float | None, tp: float | None) -> dict[str, Any]:
        return {"ok": True}

    def close(self, ticket: int, volume: float) -> dict[str, Any]:
        return {"ok": True}


class Counting(Mind):
    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    def analyse(self, backend: Any, *, now: float, **kw: Any) -> dict[str, Any]:
        self.reads += 1
        return super().analyse(backend, now=now, **kw)


def desk_run(monkeypatch, tmp_path, answers: list[dict[str, Any]]) -> tuple[Any, Desk, Counting, list[int]]:
    """An auto trade in council mode twenty seconds after an H1 close; the council answers ``answers`` in turn."""
    from addons.trading import journal

    monkeypatch.setattr(journal, "path", lambda: tmp_path / "journal.jsonl")
    close = (WALL + SERVER) // H1 * H1 + H1
    desk, mind, asked = Desk(close - SERVER + 20), Counting(), []

    def ready(*a: Any, **kw: Any) -> dict[str, Any]:
        asked.append(1)
        return answers[min(len(asked), len(answers)) - 1]

    monkeypatch.setattr(council, "round_when_ready", ready)
    monkeypatch.setattr(council, "update", lambda *a, **kw: {})
    monkeypatch.setattr(council, "gate", lambda symbol, timeframe, folder=None: {"passed": True, "why": "lolos"})
    monkeypatch.setattr(memory, "history_m5", lambda symbol, backend=None, folder=None: [])
    make, _ = seats()
    run = autotrade.AutoTrader(desk, "XAUUSD", "H1", brain=mind, mode="dewan", council_trader=make, clock=lambda: desk.wall,
                               sleep=lambda s: None, folder=tmp_path)
    run.state, run.started_at = "running", desk.wall
    run._check_day(10_000.0, desk.wall)
    return run, desk, mind, asked


def test_while_the_council_sits_the_auto_trade_keeps_cycling_and_enters_at_the_price_of_the_answer(monkeypatch, tmp_path):
    held = {"id": "r1", "decision": "buy", "net": 0.6, "atr": 2.0, "why": "suara bersih +0.60 (9 beli, 1 jual, 2 tunggu)"}
    run, desk, mind, asked = desk_run(monkeypatch, tmp_path, [{"sitting": True}, {"sitting": True}, held])
    run._cycle()
    assert not desk.sent and run.last_decision == {}, "no decision yet, and the cycle came back at once"
    desk.wall += 2
    run._cycle()
    assert not desk.sent and mind.reads == 1, "the bar is asked again, the brain is not read again"
    desk.mid, desk.wall = 2003.1, desk.wall + 2                     # the price moved while the seats thought
    run._cycle()
    assert len(desk.sent) == 1 and desk.sent[0]["side"] == "buy"
    assert desk.sent[0]["sl"] == pytest.approx(2003.2 - 1.5 * 2.0), "the entry is the price when the answer came, the ATR the round's"
    desk.wall += 2
    run._cycle()
    assert len(asked) == 3 and len(desk.sent) == 1, "one decision per bar"
    assert [e["why"] for e in run.log if e["type"] == "wait"] == ["dewan masih bersidang"], "one wait line per bar, not per cycle"
    assert run.decisions == 1


def test_a_council_that_has_not_answered_ten_minutes_after_the_close_loses_the_bar(monkeypatch, tmp_path):
    run, desk, _, asked = desk_run(monkeypatch, tmp_path, [{"sitting": True}])
    run._cycle()
    desk.wall += council.LATE_S
    run._cycle()
    assert not desk.sent and "belum selesai 10 menit" in run.last_decision["why"]
    desk.wall += 2
    run._cycle()
    assert len(asked) == 2, "given up on this bar: not asked again until the next close"
