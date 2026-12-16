"""Dewan 12 analis: twelve LLM seats, each reading its own part of the evidence, vote on every closed bar.

The votes are weighted by how each seat's earlier votes ended, every round is followed as a virtual buy and sell, and real
orders wait for the 10/3 gate. No network: the seats are fake traders.
"""

from __future__ import annotations

import json
import math
import os
import random
import sys
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from addons.trading.quant import analyst, autotrade, claude_bridge, council, council_drill, memory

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
    keys = [s["key"] for s in council.LENS_SEATS]           # the twelve lens seats; Claude sits this one out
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
    keys = council.LENS_KEYS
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


def test_every_fact_claude_is_told_a_seat_reads_is_named_in_that_seats_prompt(market):
    """Claude keys a seat on the facts it is told the seat reads. The news brief went after the facts as text under a
    heading of its own, and in 14 of 16 live rounds with fresh gold headlines Claude keyed the news seat as having none."""
    from addons.trading.quant import llm_trader

    _, log = hold(market)
    seats = {s["key"]: s for s in council.SEATS}
    for key, facts in log:
        prompt = llm_trader.build_prompt(facts)
        for group in seats[key]["facts"]:
            for name in council.READS.get(group, group).split(", "):
                bare = name.split(" ")[0].split(".")[0]          # "last_candles (24)", "brain.best_buy"
                if bare in facts:
                    assert f'"{bare}":' in prompt or f"({bare}):" in prompt, (key, bare)
        assert facts["exits"]["break_even_win_rate"] == round((1 + 0.2 / 3.0) / (1 + 2.0 / 1.5), 3), \
            "(1 + c) / (1 + T/S): the spread of 0.2 is 0.067 of a 1.5 x 2.0 stop"


def test_the_reversal_seat_reads_how_far_the_move_went(market):
    """The reversal seat fades a stretched move, and its rules name the 12 and 24 bar moves. With 12 candles and no move
    sizes it guessed: on the live H1 bar of 2026-12-16 10:00 UTC it bought "after a move of more than 3 ATR" when the
    12 bar move was 2.49 ATR and the 24 bar move 2.27. Claude writes a seat's rules only on the facts it reads."""
    _, log = hold(market)
    moves = dict(log)["balik"]["momentum"]["move_atr"]
    assert {"12_bars", "24_bars"} <= set(moves)
    assert "a number it never sees" in council.CLAUDE_SYSTEM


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
    assert state["learning"]["rounds"] == 1 and len(state["learning"]["learners"]) == len(council.TARGETS) * len(council.LEARNERS)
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


# ── the learning rates ─────────────────────────────────────────────────────────
LENS = [s["key"] for s in council.LENS_SEATS]


def history(n: int, good_until: int, seed: int = 11) -> list[dict[str, Any]]:
    """Scored rounds where 'tren' calls the side that paid until ``good_until`` and the other side after; the other lens
    seats vote at random and Claude is silent."""
    rng = random.Random(seed)
    out = []
    for t in range(n):
        winner = rng.choice(["buy", "sell"])
        loser = "sell" if winner == "buy" else "buy"
        paid = {winner: 1.333, loser: -1.0}
        votes: list[dict[str, Any]] = [{"seat": "tren", "side": winner if t < good_until else loser, "confidence": 0.9}]
        votes += [{"seat": k, "side": rng.choice(["buy", "sell", "none"]), "confidence": 0.6} for k in LENS if k != "tren"]
        votes.append({"seat": "claude", "side": None})
        for v in votes:
            if v["side"] in paid:
                v["r"] = paid[v["side"]]
            elif v["side"] == "none":
                v["r"] = 0.0
        out.append({"scored": True, "votes": votes, "virtual": {side: {"r": r} for side, r in paid.items()},
                    "decision": "none", "council_r": None})
    return out


def test_every_learning_rate_is_replayed_and_the_one_that_earns_leads():
    out = council.learn(history(40, good_until=40))
    by = {(x["target"], x["eta"], x["loss"]): x for x in out["learners"]}
    assert len(by) == 3 * len(council.LEARNERS) == 24 and out["rounds"] == 40 and out["judged_by"] == "market"
    assert out["leader"] is not None and out["leader"]["target"] == "market" and out["leader"]["eta"] >= 0.4, \
        "a seat that is always right is found fastest by a quick rate"
    assert by[("market", 0.4, 1.0)]["sum_r"] > 2 * by[("market", 0.05, 1.0)]["sum_r"], "the slowest rate listened to the noise longer"
    assert max(out["weights"], key=lambda k: out["weights"][k]) == "tren"
    assert sum(x["share"] for x in out["learners"]) == pytest.approx(1.0, abs=1e-3)
    assert sum(out["weights"].values()) == pytest.approx(len(council.SEAT_KEYS), rel=1e-4), "the mixed weights still average 1"


def test_when_a_seat_turns_bad_its_weight_falls_faster_than_with_one_fixed_rate():
    rounds = history(50, good_until=30)
    before, after5, after20 = (council.learn(rounds[:n])["weights"]["tren"] for n in (30, 35, 50))
    fixed = {k: 1.0 for k in council.SEAT_KEYS}
    for held in rounds[:35]:                                      # the single rate of 0.1 the council used before
        fixed = council.hedge(fixed, {v["seat"]: v["r"] for v in held["votes"] if v.get("r") is not None})
    assert before > 10 and after5 < before / 5, "five wrong calls undo thirty right ones"
    assert after5 < fixed["tren"] / 2, "faster than one fixed rate"
    assert after20 < 0.2


def test_a_round_is_never_decided_with_what_was_learned_from_it():
    votes = [{"seat": "tren", "side": "buy", "confidence": 0.8, "r": 1.333}, {"seat": "balik", "side": "sell", "confidence": 0.8, "r": -1.0}]
    votes += [{"seat": k, "side": "none", "confidence": 0.5, "r": 0.0} for k in LENS[2:8]]
    out = council.learn([{"scored": True, "votes": votes, "virtual": {"buy": {"r": 1.333}, "sell": {"r": -1.0}}, "decision": "none"}])
    assert all(x["sum_r"] == 0.0 for x in out["learners"]) and out["leader"] is None, "even weights split the vote: no rate earned"
    assert out["weights"]["tren"] > out["weights"]["balik"], "the next round's weights did learn from it"


def test_a_loss_counts_double_in_the_rates_that_are_hard_on_losses(monkeypatch):
    monkeypatch.setattr(council, "SHARE", 0.0)
    start = {k: 1.0 for k in council.SEAT_KEYS}

    def gap(w: dict[str, float]) -> float:
        return math.log(w["tren"] / w["balik"])

    assert gap(council.hedge(start, {"tren": -1.0}, eta=0.4, loss=2.0)) == pytest.approx(-0.8)
    assert gap(council.hedge(start, {"tren": -1.0}, eta=0.4, loss=1.0)) == pytest.approx(-0.4)
    assert gap(council.hedge(start, {"tren": 1.0}, eta=0.4, loss=2.0)) == pytest.approx(0.4), "a win counts once"


def test_while_the_council_loses_the_mix_moves_faster():
    four = [scored("buy", 1.333, -1.0)] * 6 + [scored("buy", -1.0, 1.333)] * 4
    three = [scored("buy", 1.333, -1.0)] * 7 + [scored("buy", -1.0, 1.333)] * 3
    assert council.learn(four)["meta_eta"] == council.META_ETA_BAD and council.learn(four)["bad"]
    assert council.learn(three)["meta_eta"] == council.META_ETA and not council.learn(three)["bad"]


# ── Claude's seat and its coaching ─────────────────────────────────────────────
class Claude:
    """A fake headless Claude: it votes, and its raw answer carries its chances and its rule changes."""

    def __init__(self, log: list, box: dict[str, Any]) -> None:
        self.log, self.box = log, dict(box)
        self.calls, self.cost_usd, self.model, self.last_error, self.why_unavailable = 0, 0.0, "claude-cli", "", ""
        self.timeout_s, self.raw = council.CLAUDE_TIMEOUT_S, ""

    def decide(self, facts: dict[str, Any], system: str | None = None) -> dict[str, Any] | None:
        self.calls += 1
        self.log.append((facts, system))
        if self.box.get("fail"):
            self.last_error = self.box["fail"]
            return None
        answer = self.box.get("answer") or {"side": "buy", "confidence": 0.62, "why": "peluang beli lebih tinggi"}
        self.raw = json.dumps({**answer, **(self.box.get("extras") or {})})
        return dict(answer)

    def close(self) -> None:
        return None


@pytest.fixture()
def with_claude(market, monkeypatch):
    monkeypatch.setenv("TRADING_COUNCIL_CLAUDE", "on")
    log: list = []
    box: dict[str, Any] = {}
    monkeypatch.setattr(council, "make_claude", lambda: Claude(log, box))
    return {**market, "log": log, "box": box}


def test_claude_starts_at_once_beside_the_busy_seats(monkeypatch):
    monkeypatch.setattr(council, "WORKERS", 1)                  # the seats' only worker is busy with the first seat
    claude_started = threading.Event()
    waited: list[bool] = []

    class Slow:
        calls, cost_usd, model, raw = 1, 0.0, "fake", ""

        def __init__(self, teacher: bool) -> None:
            self.teacher = teacher

        def decide(self, facts: dict[str, Any], system: str | None = None) -> dict[str, Any]:
            if self.teacher:
                claude_started.set()
                return {"side": "none", "confidence": 0.5, "why": "tunggu"}
            if not waited:
                waited.append(claude_started.wait(2.0))
            return {"side": "buy", "confidence": 0.7, "why": "naik"}

        def close(self) -> None:
            return None

    asked = [(seat, {"close": 1.0}, "") for seat in council.SEATS]
    out = council.ask_seats(asked, lambda calls: Slow(False), claude=lambda: Slow(True))
    assert waited == [True], "Claude's call starts at once, not after a seat's model call ends"
    assert [v["seat"] for v in out] == list(council.SEAT_KEYS) and out[-1]["side"] == "none", "the votes keep the seat order"


RULE = "Jangan beli bila RSI di atas 70 dan harga di resisten harian."
NOTE = "Tunggu sumbu penolakan yang jelas sebelum melawan tren."


def test_claude_reads_all_the_evidence_and_decides_by_its_own_method(with_claude):
    with_claude["box"]["extras"] = {"p_buy": 0.62, "p_sell": 0.31, "my_rules": [{"op": "add", "text": RULE}],
                                    "coach": [{"seat": "balik", "op": "add", "text": NOTE}]}
    held, _ = hold(with_claude)
    facts, system = with_claude["log"][0]
    assert system == council.CLAUDE_SYSTEM and "p_buy" in system and "Your lens" not in system
    assert {"last_candles", "momentum", "levels", "brain", "similar_past", "my_rules", "review", "seat_lenses"} <= set(facts)
    assert len(facts["last_candles"]) == 24 and set(facts["seat_lenses"]) == set(LENS)
    vote = next(v for v in held["votes"] if v["seat"] == "claude")
    assert vote["side"] == "buy" and (vote["p_buy"], vote["p_sell"]) == (0.62, 0.31) and "changes" not in vote
    state = council.load("XAUUSD", "H1", with_claude["folder"])
    assert [x["text"] for x in state["rules"]["claude"]] == [RULE] and [x["text"] for x in state["rules"]["balik"]] == [NOTE]
    assert [(x["seat"], x["op"]) for x in held["rule_changes"]] == [("claude", "add"), ("balik", "add")]
    later = Feed(WALL + H1)
    make, log = seats()
    council.round_for_bar(later, "XAUUSD", "H1", make, news=lambda: NEWS, now=later.wall, brain=Mind(), folder=with_claude["folder"])
    assert dict(log)["balik"]["coach_notes"] == [NOTE] and "coach_notes" not in dict(log)["tren"], "the coached seat reads its note"
    assert with_claude["log"][1][0]["my_rules"] == [{"id": "r1", "text": RULE}], "Claude reads the rule it wrote"


def test_the_rule_books_stay_small_and_every_change_is_logged():
    state = {"weights": {}, "rounds": [], "rules": {k: [] for k in council.SEAT_KEYS}, "rule_log": []}
    made = council.apply_rules(state, [("balik", {"op": "add", "text": f"aturan {i}"}) for i in range(4)], at=1.0, round_id="a")
    assert [x["text"] for x in state["rules"]["balik"]] == ["aturan 1", "aturan 2", "aturan 3"], "three at most: the oldest gives way"
    assert [x["id"] for x in made] == ["r1", "r2", "r3", "r4"] and made[-1]["replaced"] == "r1"
    council.apply_rules(state, [("balik", {"op": "edit", "id": "r3", "text": "aturan tiga"}), ("balik", {"op": "drop", "id": "r2"}),
                                ("balik", {"op": "drop", "id": "r99"})], at=2.0, round_id="b")
    assert [(x["id"], x["text"]) for x in state["rules"]["balik"]] == [("r3", "aturan tiga"), ("r4", "aturan 3")]
    assert [x["op"] for x in state["rule_log"]] == ["add"] * 4 + ["edit", "drop"], "an unknown id changes nothing"
    coach = [{"seat": "claude", "op": "add", "text": "x"}, {"seat": "nobody", "op": "add", "text": "x"},
             {"seat": "tren", "op": "edit", "text": "tanpa id"}, {"seat": "tren", "op": "add", "text": "Ikuti tren \u2014 " + "a" * 300}]
    coach += [{"seat": "level", "op": "add", "text": f"level {i}"} for i in range(9)]
    ops = council.claude_extras(json.dumps({"side": "none", "coach": coach}))["changes"]["coach"]
    assert len(ops) == council.COACH_MAX and ops[0]["seat"] == "tren", "only seats it may coach, at most COACH_MAX a round"
    assert "\u2014" not in ops[0]["text"] and len(ops[0]["text"]) <= council.RULE_CHARS and ops[0]["text"].endswith("\u2026")
    long = "Ambil sisi tren bila gerak 24 bar searah minimal dua ATR dan RSI di antara 30 dan 70, " * 4 + "jika tidak jawab none."
    cut = council._rule_text(long)
    assert len(cut) <= council.RULE_CHARS and cut.endswith("\u2026") and long.startswith(cut[:-1]), "cut at a word, marked"
    assert council._rule_text("Jawab none bila ruang kurang dari target.") == "Jawab none bila ruang kurang dari target."
    assert "\u2026 was cut" in council.CLAUDE_SYSTEM, "Claude is told to write a cut rule again"
    assert council.claude_extras("tidak ada json") == {} and council.claude_extras('{"p_buy": 3}') == {}


KEY_BUY = {k: {"side": "buy", "confidence": 0.7, "why": "naik"} for k in LENS}


def round_at(env: dict[str, Any], hours: int, answers: dict[str, dict[str, Any] | None] | None = None) -> dict[str, Any]:
    feed = Feed(WALL + hours * H1)
    make, _ = seats(answers)
    return council.round_for_bar(feed, "XAUUSD", "H1", make, news=lambda: NEWS, now=feed.wall, brain=Mind(), folder=env["folder"])


def test_claude_does_not_vote_its_analysis_is_what_the_council_must_reach(with_claude):
    with_claude["box"]["answer"] = {"side": "sell", "confidence": 0.61, "why": "jual"}
    with_claude["box"]["extras"] = {"lenses": {**KEY_BUY, "balik": {"side": "sell", "confidence": 0.6, "why": "jenuh di resisten"},
                                               "nobody": {"side": "buy"}, "level": {"side": "maybe"}}}
    held, _ = hold(with_claude)
    assert held["counts"] == {"buy": 10, "sell": 0, "none": 0} and held["decision"] == "buy", "Claude's sell is not counted"
    found = held["compare"]
    assert (found["claude"], found["claude_own"], found["council"], found["same"]) == ("buy", "sell", "buy", True), \
        "the council is held to Claude's keys counted its way (nine keys buy); Claude's own sell stays beside it"
    assert found["keys_net"] > council.THRESHOLD
    assert found["seats"]["balik"] is False and found["seats"]["tren"] is True and "level" not in found["seats"], \
        "a key with no valid side is no key"
    assert not {"candle", "makro", "claude"} & set(found["seats"]), "no model, no macro series offline, and Claude itself"
    teacher = next(v for v in held["votes"] if v["seat"] == "claude")
    assert set(teacher["lenses"]) == set(LENS) - {"level"}, "a key only for a real lens, with a real side"
    facts, _ = with_claude["log"][0]
    assert "next_high_impact" in facts and "my_weight" not in facts, "Claude reads the news calendar the risk seat reads"
    alike = council.record(council.load("XAUUSD", "H1", with_claude["folder"]))["likeness"]
    assert (alike["rounds"], alike["same"], alike["seats"]) == (1, 1, {"same": 8, "of": 9}), "level had no valid key"
    assert alike["parts"] == {"grafik": {"same": 7, "of": 8}, "berita": {"same": 1, "of": 1}}
    learning = council.load("XAUUSD", "H1", with_claude["folder"])["learning"]
    assert learning["judged_by"] == "claude" and learning["compared"] == 1, "the weights learn from the round at once"
    quiet = Feed(WALL + H1)
    make, _ = seats()
    council.round_for_bar(quiet, "XAUUSD", "H1", make, news=lambda: {"calendar": NEWS["calendar"]}, now=quiet.wall, brain=Mind(),
                          folder=with_claude["folder"])
    facts, _ = with_claude["log"][-1]
    assert "next_high_impact" in facts and "news_mood" not in facts, "no headlines today: Claude still sees the release ahead"


def test_the_council_is_held_to_claudes_keys_counted_its_way():
    """The gap the drills showed (2026-12-16): Claude sold at a chance just past break-even while its own keys added up to
    only -0.10 to -0.16. A council whose every seat gave its key said none, and was counted as missing Claude."""
    keys = {k: {"side": "none", "confidence": 0.4, "why": "x"} for k in LENS}
    keys |= {k: {"side": "sell", "confidence": 0.5, "why": "x"} for k in LENS[:3]}
    teacher = {"seat": "claude", "side": "sell", "confidence": 0.47, "lenses": keys}
    seats = [{"seat": k, **{x: keys[k][x] for x in ("side", "confidence")}} for k in LENS]
    even = council.tally(seats, {})
    assert even["decision"] == "none", "every seat gave its key: the council waits"
    found = council.compare(seats + [teacher], even["decision"])
    assert (found["claude"], found["claude_own"], found["same"]) == ("none", "sell", True)
    assert found["keys_net"] == pytest.approx(-1.5 / len(LENS), abs=1e-4)
    heavy = {k: 3.0 if k in LENS[:3] else 1.0 for k in LENS}
    weighted = council.tally(seats, heavy)
    assert weighted["decision"] == "sell", "with the round's weights the same keys carry the sell"
    assert council.compare(seats + [teacher], weighted["decision"], heavy)["claude"] == "sell"
    few = {k: keys[k] for k in LENS[:council.QUORUM - 1]}
    fallback = council.compare(seats + [{**teacher, "lenses": few}], "none")
    assert (fallback["claude"], fallback["keys_net"], fallback["same"]) == ("sell", None, False), \
        "keys for too few seats add up to nothing: Claude's own call is the one compared"


def test_claude_reviews_a_call_its_keys_did_not_carry():
    keys = {k: {"side": "none", "confidence": 0.4, "why": "x"} for k in LENS}
    keys |= {k: {"side": "sell", "confidence": 0.5, "why": "x"} for k in LENS[:3]}
    votes = [{"seat": k, "side": keys[k]["side"], "confidence": keys[k]["confidence"], "why": "x"} for k in LENS]
    votes.append({"seat": "claude", "side": "sell", "confidence": 0.47, "lenses": keys})
    held = {"id": "r1", "asked_at": 0.0, "votes": votes, "decision": "none", "compare": council.compare(votes, "none")}
    state = {"rounds": [held], "rules": {}, "weights": {k: 1.0 for k in LENS}}
    facts, reviews = council.claude_facts(state)
    assert reviews == ["r1"], "every seat matched its key and the calls matched, but Claude's own call was not its keys'"
    assert (facts["review"][0]["your_call"], facts["review"][0]["your_keys_counted"]) == ("sell", "none")
    assert facts["seat_weights"]["tren"] == 1.0
    assert "your_keys_counted" in council.CLAUDE_SYSTEM and "never bend a key" in council.CLAUDE_SYSTEM


def test_the_likeness_counts_the_calls_the_seats_and_the_chart_and_news_apart():
    def one(same: bool, seats: dict[str, bool]) -> dict[str, Any]:
        return {"compare": {"claude": "buy", "council": "buy" if same else "none", "same": same, "seats": seats}}

    rounds = [one(False, {"tren": False, "berita": False})] + [one(True, {"tren": True, "berita": i % 2 == 0}) for i in range(24)]
    alike = council.likeness(rounds + [{"decision": "buy"}])
    assert (alike["rounds"], alike["same"], alike["streak"], alike["reached"], alike["bad"]) == (24, 24, 24, True, False)
    assert alike["parts"]["grafik"] == {"same": 24, "of": 24} and alike["parts"]["berita"] == {"same": 12, "of": 24}
    assert alike["by_seat"]["berita"] == {"same": 12, "of": 24} and alike["by_seat"]["makro"] == {"same": 0, "of": 0}
    short = council.likeness(rounds[-5:])
    assert short["same"] == 5 and not short["reached"], "a full window of matching calls is the goal, not a lucky few"
    missed = council.likeness(rounds[:-10] + [one(i >= 4, {}) for i in range(10)])
    assert missed["bad"] and missed["misses_last"] == 4 and missed["streak"] == 6
    assert not council.likeness(rounds[:-10] + [one(i >= 3, {}) for i in range(10)])["bad"], "three of ten is not bad yet"


def taught(n: int, seed: int = 5) -> list[dict[str, Any]]:
    """Rounds Claude answered: its call is the side 'tren' votes, its key agrees with each other seat half of the time, and
    the other seats vote at random. The keys that follow Claude's call are firm and the others weak, so the keys add up to
    its call, as a teacher's keys should: the council is held to the keys' count."""
    rng = random.Random(seed)
    out = []
    for t in range(n):
        call = rng.choice(["buy", "sell", "none"])
        votes: list[dict[str, Any]] = [{"seat": "tren", "side": call, "confidence": 0.9}]
        votes += [{"seat": k, "side": rng.choice(["buy", "sell", "none"]), "confidence": 0.6} for k in LENS if k != "tren"]
        keys = {v["seat"]: {"side": v["side"], "confidence": 0.3, "why": "x"} if rng.random() < 0.5 and v["seat"] != "tren"
                else {"side": call, "confidence": 0.8, "why": "x"} for v in votes}
        votes.append({"seat": "claude", "side": call, "confidence": 0.7, "lenses": keys})
        decision = council.tally(votes, {k: 1.0 for k in council.SEAT_KEYS})["decision"]
        out.append({"asked_at": t * H1, "votes": votes, "decision": decision, "compare": council.compare(votes, decision)})
    return out


def test_while_claude_teaches_the_weights_learn_to_reach_its_call():
    rounds = taught(60)
    out = council.learn(rounds[:40], teacher=True)
    assert out["judged_by"] == "claude" and out["compared"] == 40 and out["leader"]["target"] in ("call", "lens")
    assert max(out["weights"], key=lambda k: out["weights"][k]) == "tren", "the seat that reads like Claude gets the weight"
    later = [r for r in rounds[40:] if council.tally(r["votes"], out["weights"])["decision"] == r["compare"]["claude"]]
    even = [r for r in rounds[40:] if r["decision"] == r["compare"]["claude"]]
    assert len(later) >= 19 and len(even) <= 12, "on rounds it never saw, the learned council reaches Claude's call"
    assert council.learn(rounds[:40])["judged_by"] == "market", "without the teacher the books are judged on the market"


def test_a_book_learning_from_claude_decides_a_round_before_it_learns_from_it():
    votes = [{"seat": "tren", "side": "buy", "confidence": 0.9}, {"seat": "balik", "side": "sell", "confidence": 0.9}]
    votes += [{"seat": k, "side": "none", "confidence": 0.5} for k in LENS[2:8]]
    votes.append({"seat": "claude", "side": "buy", "confidence": 0.7, "lenses": {"tren": {"side": "buy"}, "balik": {"side": "buy"}}})
    held = {"asked_at": 0.0, "votes": votes, "decision": "none", "compare": council.compare(votes, "none")}
    out = council.learn([held], teacher=True)
    assert all(x["hits"] == 0 for x in out["learners"]) and out["leader"] is None, \
        "even weights split the vote, so no book reached Claude's buy on the round it then learned from"
    assert out["weights"]["tren"] > out["weights"]["balik"], "the next round's weights did learn from it"


def test_misses_against_claude_make_the_mix_move_faster():
    def rounds(misses: int) -> list[dict[str, Any]]:
        return [{"asked_at": i * H1, "votes": [], "compare": {"claude": "none", "council": "none", "same": i >= misses, "seats": {}}}
                for i in range(10)]

    assert council.learn(rounds(4), teacher=True)["meta_eta"] == council.META_ETA_BAD
    assert council.learn(rounds(3), teacher=True)["meta_eta"] == council.META_ETA


def test_a_market_result_is_learned_only_once_its_trades_ended():
    def scored_at(hour: float) -> dict[str, Any]:
        votes = [{"seat": "tren", "side": "buy", "confidence": 0.9, "r": 1.333}, {"seat": "balik", "side": "sell", "confidence": 0.9, "r": -1.0}]
        votes += [{"seat": k, "side": "none", "confidence": 0.5, "r": 0.0} for k in LENS[2:8]]
        ended = (hour + 8) * H1
        return {"asked_at": hour * H1, "scored": True, "votes": votes, "decision": "none", "council_r": None,
                "virtual": {"buy": {"r": 1.333, "closed_at": ended}, "sell": {"r": -1.0, "closed_at": ended}}}

    blind = council.learn([scored_at(0), scored_at(1)])
    assert all(x["sum_r"] == 0.0 for x in blind["learners"]), "the next bar was decided before the first trades had ended"
    seen = council.learn([scored_at(0), scored_at(9)])
    assert max(x["sum_r"] for x in seen["learners"]) == pytest.approx(1.333, abs=1e-3), "once they had, the fast books used it"


def test_claude_reviews_each_round_that_differed_once(with_claude):
    with_claude["box"]["extras"] = {"lenses": KEY_BUY}
    jenuh = {"balik": {"side": "sell", "confidence": 0.7, "why": "jenuh"}}
    first = hold(with_claude, answers=jenuh)[0]["id"]
    assert with_claude["log"][0][0]["review"] == []
    with_claude["box"]["fail"] = "TimeoutError: Claude Code tidak menjawab dalam 180 detik"
    round_at(with_claude, 1, jenuh)
    assert [r["round"] for r in with_claude["log"][-1][0]["review"]] == [first]
    assert not council.load("XAUUSD", "H1", with_claude["folder"])["rounds"][0].get("reviewed"), "no answer: it waits"
    with_claude["box"]["fail"] = None
    third = round_at(with_claude, 2, jenuh)
    review = with_claude["log"][-1][0]["review"]
    assert [r["round"] for r in review] == [first], "a round Claude did not answer has nothing to review"
    assert review[0]["differed"] == [{"seat": "balik", "side": "sell", "confidence": 0.7, "why": "jenuh",
                                      "key": KEY_BUY["balik"], "rules": []}]
    assert (review[0]["council"], review[0]["your_call"], review[0]["your_keys_counted"]) == ("buy", "buy", "buy")
    assert with_claude["log"][-1][0]["match_by_seat"]["balik"] == "0/1" and with_claude["log"][-1][0]["likeness"]["of"] == 1
    assert council.load("XAUUSD", "H1", with_claude["folder"])["rounds"][0]["reviewed"] is True
    round_at(with_claude, 3)
    assert [r["round"] for r in with_claude["log"][-1][0]["review"]] == [third["id"]], \
        "the round that reviewed others is reviewed in its turn"
    round_at(with_claude, 4)
    assert with_claude["log"][-1][0]["review"] == [], "a round where every seat matched the key needs no review"


def test_the_council_sits_without_claude(with_claude, monkeypatch):
    council.save_config({"claude": False}, with_claude["folder"])
    held, _ = hold(with_claude)
    silent = next(v for v in held["votes"] if v["seat"] == "claude")
    assert silent == {"seat": "claude", "side": None, "error": "Claude dimatikan di kartu dewan", "calls": 0}
    assert not with_claude["log"] and held["decision"] == "buy", "the twelve decide alone"
    council.save_config({"claude": True}, with_claude["folder"])
    monkeypatch.setattr(council, "make_claude", lambda: claude_bridge.ClaudeCliTrader(binary=""))
    later = Feed(WALL + H1)
    make, _ = seats()
    held = council.round_for_bar(later, "XAUUSD", "H1", make, now=later.wall, brain=Mind(), folder=with_claude["folder"])
    missing = next(v for v in held["votes"] if v["seat"] == "claude")
    assert missing["error"] == "Claude Code tidak terpasang di mesin ini" and held["answered"] >= council.QUORUM


def fake_cli(folder: Path, body: str) -> str:
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / "claude"
    script.write_text(f"#!{sys.executable}\n{body}", encoding="utf-8")
    script.chmod(0o755)
    return str(script)


def test_claude_runs_headless_without_tools_mcp_or_the_parent_session(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "the-session-that-started-the-server")
    seen = tmp_path / "seen.json"
    answer = json.dumps({"side": "sell", "confidence": 0.58, "why": "jual", "p_sell": 0.58,
                         "lenses": {"tren": {"side": "sell", "confidence": 0.6, "why": "turun"}},
                         "coach": [{"seat": "balik", "op": "add", "text": "Tunggu sumbu penolakan."}]})
    binary = fake_cli(tmp_path / "ok", (
        "import json, os, sys\n"
        f"json.dump({{'argv': sys.argv[1:], 'env': sorted(k for k in os.environ if k.upper().startswith('CLAUDE')),"
        f" 'prompt': sys.stdin.read(), 'cwd': os.getcwd()}}, open({str(seen)!r}, 'w'))\n"
        f"print(json.dumps({{'result': {answer!r}, 'total_cost_usd': 0.0123, 'is_error': False}}))\n"))
    trader = claude_bridge.ClaudeCliTrader(binary=binary, cwd=tmp_path, timeout_s=20)
    out = trader.decide({"symbol": "XAUUSD"}, system="SYS")
    got = json.loads(seen.read_text(encoding="utf-8"))
    argv = got["argv"]
    assert out is not None and out["side"] == "sell" and trader.cost_usd == pytest.approx(0.0123) and '"p_sell": 0.58' in trader.raw
    extras = council.claude_extras(trader.raw)
    assert extras["lenses"]["tren"]["side"] == "sell" and extras["changes"]["coach"][0]["seat"] == "balik", "a nested answer reads whole"
    assert argv[0] == "-p" and argv[argv.index("--tools") + 1] == "" and argv[argv.index("--system-prompt") + 1] == "SYS"
    assert {"--strict-mcp-config", "--no-session-persistence"} <= set(argv) and argv[argv.index("--output-format") + 1] == "json"
    assert got["env"] == [], "the server's Claude Code session variables stay behind"
    assert '"symbol":"XAUUSD"' in got["prompt"] and Path(got["cwd"]) == tmp_path

    slow = claude_bridge.ClaudeCliTrader(binary=fake_cli(tmp_path / "slow", "import time\ntime.sleep(30)\n"), timeout_s=1)
    started = time.monotonic()
    assert slow.decide({"symbol": "X"}, system="S") is None and time.monotonic() - started < 10, "killed at its limit"
    assert slow.last_error == "TimeoutError: Claude Code tidak menjawab dalam 1 detik"
    broken = claude_bridge.ClaudeCliTrader(binary=fake_cli(tmp_path / "bad", "import sys\nsys.stderr.write('not logged in')\nsys.exit(1)\n"))
    assert broken.decide({"symbol": "X"}, system="S") is None
    assert "kode 1" in broken.last_error and "not logged in" in broken.last_error


def test_claude_is_told_what_each_seat_reads_and_keys_it_by_the_seats_own_rule(with_claude):
    folder = with_claude["folder"]
    state = council.load("XAUUSD", "H1", folder)
    council.apply_rules(state, [("level", {"op": "add", "text": NOTE})], at=1.0, round_id="a")
    council._save_rules("XAUUSD", state, folder)
    hold(with_claude)
    facts, system = with_claude["log"][0]
    tren = next(s for s in council.SEATS if s["key"] == "tren")
    assert facts["seat_lenses"]["tren"] == {"lens": tren["lens"], "reads": ["last_candles (24)", "daily", "momentum"], "rules": []}
    assert facts["seat_lenses"]["level"]["reads"] == ["levels", "last_candles (the last 6)"]
    assert facts["seat_lenses"]["level"]["rules"] == [{"id": "r1", "text": NOTE}], "keyed by the rules the seat follows"
    assert "'reads'" in system and "break_even_win_rate, otherwise none" in system
    assert "A key never goes against a rule you keep" in system
    assert "take a side only when that chance is above exits.break_even_win_rate" in council.SYSTEM


def test_the_rule_books_are_shared_by_every_timeframe_of_a_symbol(tmp_path):
    state = council.load("XAUUSD", "H1", tmp_path)
    council.apply_rules(state, [("tren", {"op": "add", "text": NOTE})], at=1.0, round_id="a")
    council._save_rules("XAUUSD", state, tmp_path)
    council._save("XAUUSD", "H1", state, tmp_path)
    m15 = council.load("XAUUSD", "M15", tmp_path)
    assert [x["text"] for x in m15["rules"]["tren"]] == [NOTE] and m15["rule_log"], "a rule taught on H1 holds on M15"
    assert council.load("EURUSD", "H1", tmp_path)["rules"]["tren"] == [], "another symbol keeps its own book"
    assert "rules" not in json.loads((tmp_path / "rounds-XAUUSD-H1.json").read_text()), "one book, not a copy per timeframe"
    older = tmp_path / "older"
    older.mkdir()
    (older / "rounds-XAUUSD-H1.json").write_text(json.dumps({"rounds": [], "rules": {"balik": [{"id": "r1", "text": RULE}]}}))
    assert [x["text"] for x in council.load("XAUUSD", "H1", older)["rules"]["balik"]] == [RULE], "a book from before is read"


def test_each_round_keeps_what_its_seats_read_and_they_can_be_asked_again(with_claude):
    with_claude["box"]["extras"] = {"lenses": {"tren": {"side": "sell", "confidence": 0.6, "why": "turun"},
                                               "balik": {"side": "buy", "confidence": 0.6, "why": "pantul"}}}
    held, _ = hold(with_claude)
    folder = with_claude["folder"]
    kept = json.loads((council._facts_dir("XAUUSD", "H1", folder) / f"{held['id']}.json").read_text())
    assert "claude" not in kept and {"last_candles", "daily", "momentum", "exits"} <= set(kept["tren"])
    assert "_facts" not in held and "_facts" not in council.load("XAUUSD", "H1", folder)["rounds"][-1]
    state = council.load("XAUUSD", "H1", folder)
    council.apply_rules(state, [("tren", {"op": "add", "text": NOTE})], at=2.0, round_id="b")
    council._save_rules("XAUUSD", state, folder)
    make, log = seats({"tren": {"side": "sell", "confidence": 0.7, "why": "turun"}})
    out = council.replay("XAUUSD", "H1", make, folder=folder)
    assert (out["of"], out["then"], out["now"]) == (2, 1, 2), "tren read buy then, sell now, as the key says"
    assert out["by_seat"]["tren"] == {"then": 0, "now": 1, "of": 1}
    asked = dict(log)
    assert asked["tren"]["last_candles"] == kept["tren"]["last_candles"] and asked["tren"]["coach_notes"] == [NOTE]
    assert council.replay("XAUUSD", "H1", make, seats=["balik"], folder=folder)["of"] == 1


def test_the_kept_facts_stay_few(tmp_path, monkeypatch):
    monkeypatch.setattr(council, "FACTS_KEEP", 2)
    where = council._facts_dir("XAUUSD", "H1", tmp_path)
    for i, name in enumerate(("a", "b")):
        council._keep_facts("XAUUSD", "H1", name, {"tren": {}}, tmp_path)
        os.utime(where / f"{name}.json", (1000.0 + i, 1000.0 + i))
    council._keep_facts("XAUUSD", "H1", "c", {"tren": {}}, tmp_path)
    assert sorted(p.stem for p in where.glob("*.json")) == ["b", "c"], "the oldest round's facts go first"


def test_only_one_process_writes_the_rule_book_at_a_time(tmp_path):
    held = threading.Event()
    release = threading.Event()

    def other_process() -> None:
        with council.rules_held("XAUUSD", tmp_path):
            held.set()
            release.wait(5)

    worker = threading.Thread(target=other_process)
    worker.start()
    held.wait(5)
    with pytest.raises(council.CouncilError, match="Buku aturan"), council.rules_held("XAUUSD", tmp_path, wait_s=0.2):
        pass
    release.set()
    worker.join(5)
    with council.rules_held("XAUUSD", tmp_path, wait_s=1.0):
        pass


def test_scoring_a_round_never_rewrites_the_rule_book(with_claude):
    hold(with_claude)
    folder = with_claude["folder"]
    book = council._rules_path("XAUUSD", folder)
    before = book.stat().st_mtime_ns if book.exists() else None
    state = council.load("XAUUSD", "H1", folder)
    council._save("XAUUSD", "H1", state, folder)
    assert (book.stat().st_mtime_ns if book.exists() else None) == before, "only a round's teaching writes the book"


def test_a_drill_reads_only_the_past_and_is_scored_on_what_came_next(with_claude, monkeypatch):
    monkeypatch.setattr(council_drill.daily, "load", lambda symbol, folder=None: [])
    with_claude["box"]["extras"] = {"lenses": {"tren": {"side": "sell", "confidence": 0.6, "why": "turun"}},
                                    "coach": [{"seat": "tren", "op": "add", "text": NOTE}]}
    m5, folder = with_claude["history"], with_claude["folder"]
    at = float(m5[-400]["t"] // 900 * 900)                    # a past moment with more than a day of bars after it
    make, log = seats({"tren": {"side": "buy", "confidence": 0.7, "why": "naik"}})
    held = council_drill.run_drill({"symbol": "XAUUSD", "timeframe": "M15", "at": at, "offset": SERVER, "spread": 0.3,
                                    "news": NEWS, "name": "uji pembalikan", "kind": "balik"}, m5, make, folder=folder)
    assert held["bid"] == [b for b in m5 if b["t"] + 300 <= at][-1]["c"], "the price is the last close before the moment"
    assert held["asked_at"] == at - SERVER and held["drill"] == "uji pembalikan" and held["kind"] == "balik"
    assert held["scored"] and {held["virtual"]["buy"]["r"], held["virtual"]["sell"]["r"]} != {None}, "scored on what came next"
    silent = {v["seat"]: v.get("error") for v in held["votes"] if v.get("side") is None}
    assert {"kuant", "sejarah", "candle"} <= set(silent), "the brain and the candle model knew these days, so they sit out"
    assert held["compare"]["seats"]["tren"] is False and held["compare"]["claude"] == "buy"
    assert council.calls_today(at - SERVER, folder) == 0, "drills stay out of the live call budget"
    assert (folder / "drills-XAUUSD.json").exists() and not list(folder.glob("rounds-*.json"))
    assert [x["text"] for x in council.load("XAUUSD", "H1", folder)["rules"]["tren"]] == [NOTE], "the teaching reaches live"
    logged = council.load("XAUUSD", "H1", folder)["rule_log"][-1]
    assert logged["drill"] is True and logged["at"] >= held["ran_at"] - 1 > at, "taught now, from a drill, not in the past"
    again, _ = seats({"tren": {"side": "sell", "confidence": 0.6, "why": "turun"}})
    out = council.replay("XAUUSD", council.DRILL, again, seats=["tren"], folder=folder)
    assert (out["of"], out["then"], out["now"]) == (1, 0, 1), "a drill's seats can be asked again on what they read"


def test_a_drill_before_its_past_is_long_enough_says_so(with_claude):
    m5 = with_claude["history"]
    make, _ = seats()
    with pytest.raises(council.CouncilError, match="sebelum momen ini"):
        council_drill.run_drill({"symbol": "XAUUSD", "timeframe": "M15", "at": m5[30]["t"], "offset": SERVER}, m5, make,
                                folder=with_claude["folder"])


def test_while_the_seats_model_is_down_one_seat_is_tried_and_claude_is_not_asked(with_claude):
    down = {key: None for key in LENS}
    first, log = hold(with_claude, down)
    assert first["answered"] == 0 and len(with_claude["log"]) == 1, "the first failing round still asks everyone"
    with_claude["feed"].wall += 3600
    second, log = hold(with_claude, down)
    assert len(log) == 1 and len(with_claude["log"]) == 1, "one seat tried, the rest and Claude not asked"
    for vote in second["votes"]:
        if vote["seat"] == log[0][0]:
            assert vote["side"] is None and vote["calls"] == 1
        elif vote.get("error") != "tidak ada data untuk sudut pandang ini":
            assert vote["error"].startswith("tidak ditanya: model kursi masih gagal") and vote["calls"] == 0
    assert second["calls"] == 1 and second.get("compare") is None
    with_claude["feed"].wall += 3600
    third, log = hold(with_claude)
    assert third["answered"] >= council.QUORUM and len(with_claude["log"]) == 2, "back up: everyone is asked again"


def test_a_council_that_could_not_sit_is_not_counted_as_matching_claude():
    keys = {k: {"side": "none", "confidence": 0.4, "why": "x"} for k in LENS}
    teacher = {"seat": "claude", "side": "none", "confidence": 0.4, "lenses": keys}
    dead = [{"seat": k, "side": None, "error": "HTTP 403", "calls": 1} for k in LENS] + [teacher]
    assert council.compare(dead, "none") is None, "no seat answered: there is no call to compare"
    few = [{"seat": k, "side": "none", "confidence": 0.4} for k in LENS[:council.QUORUM - 1]] + [teacher]
    assert council.compare(few, "none") is None
    enough = [{"seat": k, "side": "none", "confidence": 0.4} for k in LENS[:council.QUORUM]] + [teacher]
    assert council.compare(enough, "none")["same"] is True

