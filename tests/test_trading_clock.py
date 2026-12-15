"""The broker's clock. MT4 stamps quotes and bars in server time (MetaQuotes-Demo: UTC+2), while ``time.time()`` is UTC.

A wall-clock "now" made the newest two hours of bars look unfinished, so every live view read the past: on 2026-12-15 the
H1 brain decided on the bar that closed at 08:00 server time while the server clock showed 10:47. Plans in the analyst's
journal were followed on the bars of two hours before they were made. No network.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from addons.trading.quant import (
    analyst,
    autotrade,
    brain,
    cycles,
    freedata,
    memory,
    playbook,
    sessions,
)
from addons.trading.quant.memory import PLANS

WALL = 1_797_300_000.0          # Tuesday 2026-12-15 02:00 UTC
SERVER = 7200.0                 # MetaQuotes-Demo in winter: UTC+2


class Quotes:
    """A feed whose quotes carry the server time and, like the MT4 bridge, when they arrived."""

    name = "fake"

    def __init__(self, stamp: float | None, seen: float | None = None) -> None:
        self.stamp, self.seen = stamp, seen

    def tick(self, symbol: str) -> dict[str, Any]:
        out: dict[str, Any] = {"bid": 2000.0, "ask": 2000.2}
        if self.stamp is not None:
            out["time"] = self.stamp
        if self.seen is not None:
            out["seen"] = self.seen
        return out


def server_bars(end: float, count: int, seconds: int = 300, price: float = 2000.0) -> list[dict[str, float]]:
    """``count`` flat bars on the server clock, the last one forming at ``end``."""
    last = end // seconds * seconds
    return [{"t": last - seconds * (count - 1 - i), "o": price, "h": price + 1, "l": price - 1, "c": price, "v": 1.0}
            for i in range(count)]


# ── the offset ─────────────────────────────────────────────────────────────────
def test_the_offset_is_the_quotes_server_time_less_its_arrival_even_days_later():
    friday = WALL - 3 * 86400
    quotes = Quotes(friday + SERVER - 3, seen=friday - 3)       # the week's last quote: the EA sends a quote only when it changes
    assert memory.clock_offset(quotes, "XAUUSD", now=WALL) == SERVER
    assert memory.bar_now(quotes, "XAUUSD", now=WALL) == WALL + SERVER


def test_a_quote_without_its_arrival_counts_only_while_it_is_fresh(monkeypatch):
    monkeypatch.setattr(freedata, "clock_rule", lambda instrument="XAUUSD": "fixed3")
    assert memory.clock_offset(Quotes(WALL + SERVER - 40), "XAUUSD", now=WALL) == SERVER
    assert memory.clock_offset(Quotes(WALL - 3 * 86400), "XAUUSD", now=WALL) == 10800, "a quote from Friday: the rule"
    assert memory.clock_offset(Quotes(None), "XAUUSD", now=WALL) == 10800, "no time on the quote: the rule"
    assert memory.clock_offset(None, "XAUUSD", now=WALL) == 10800, "no feed: the rule"


def test_on_the_server_clock_the_newest_closed_bar_is_the_one_that_just_closed():
    server_now = WALL + SERVER
    bars = server_bars(server_now, 400)
    quotes = Quotes(server_now - 2, seen=WALL - 2)
    hour = memory.resample(bars, 3600, memory.bar_now(quotes, "XAUUSD", now=WALL))
    assert hour[-1]["t"] + 3600 <= server_now < hour[-1]["t"] + 7200, "the hour that closed last"
    behind = memory.resample(bars, 3600, WALL)
    assert hour[-1]["t"] - behind[-1]["t"] == SERVER, "the wall clock read the bars two hours behind"


def test_the_brain_builds_its_memory_up_to_now_on_the_server_clock(tmp_path, monkeypatch):
    asked: dict[str, float] = {}

    def build(symbol: str, timeframe: str, base: list[dict[str, float]], *, now: float, **kw: Any) -> memory.Dataset:
        asked["now"] = now
        raise RuntimeError("seen enough")

    monkeypatch.setattr(memory, "build", build)
    import time

    wall = time.time()
    quotes = Quotes(wall + SERVER - 1, seen=wall - 1)
    b = brain.Brain("SYNTH", "H1", folder=tmp_path)
    with pytest.raises(RuntimeError, match="seen enough"):
        b.dataset(quotes, base=server_bars(wall + SERVER, 400), spread=0.2)
    assert asked["now"] == pytest.approx(wall + SERVER, abs=5)


# ── the analyst's journal ──────────────────────────────────────────────────────
def view(side: str = "buy") -> dict[str, Any]:
    best = {"plan": PLANS.index((1 if side == "buy" else -1, 1.5, 3.0)), "name": f"{side} SL1.5/TP3", "side": side,
            "stop_atr": 1.5, "target_atr": 3.0, "p_target": 0.5, "p_stop": 0.4, "ev_atr": 0.4, "edge_atr": 0.3}
    return {"ok": True, "atr": 2.0, "hold_bars": 4, "best": best, "plans": [best], "best_buy": best, "best_sell": best,
            "exam": {"passed": True}}


def runs(made: float, offset: float) -> list[dict[str, float]]:
    """Two hours before the plan (server clock) the price fell through its stop; after it, it rose to its target."""
    start = (made + offset) // 300 * 300
    before = [{"t": start - 7200 + 300 * i, "o": 100.0, "h": 100.2, "l": 90.0, "c": 100.0, "v": 1.0} for i in range(24)]
    after = [{"t": start + 300 * (i + 1), "o": 100.0, "h": 107.0 if i == 2 else 100.2, "l": 99.9, "c": 100.0, "v": 1.0}
             for i in range(60)]
    return before + after


def test_a_plan_is_followed_on_the_bars_after_it_was_made(tmp_path):
    plan = analyst.make_plan({"side": "buy", "why": "trend"}, view(), symbol="XAU", timeframe="H1", bid=100.0, ask=100.0, digits=2,
                             now=WALL, source="analyst", bar_offset=SERVER)
    assert plan["bar_offset"] == SERVER
    analyst.record(plan, tmp_path)
    done = analyst.update("XAU", runs(WALL, SERVER), tmp_path)[-1]
    assert done["status"] == "target" and done["result_r"] == pytest.approx(2.0)


def test_a_plan_closed_on_the_wrong_bars_is_followed_again(tmp_path, monkeypatch):
    monkeypatch.setattr(freedata, "clock_rule", lambda instrument="XAUUSD": "fixed2")
    plan = analyst.make_plan({"side": "buy", "why": "trend"}, view(), symbol="XAU", timeframe="H1", bid=100.0, ask=100.0, digits=2,
                             now=WALL, source="analyst")
    for key in ("bar_offset", "clock"):          # written before the fix: closed by the bars of two hours earlier
        plan.pop(key, None)
    plan.update(status="stop", exit=97.0, closed_at=WALL, result_atr=-1.5, result_r=-1.0)
    analyst.record(plan, tmp_path)
    again = analyst.update("XAU", runs(WALL, SERVER), tmp_path)[-1]
    assert again["status"] == "target" and again["result_r"] == pytest.approx(2.0) and again["bar_offset"] == SERVER
    assert analyst.update("XAU", runs(WALL, SERVER), tmp_path)[-1]["status"] == "target", "followed again once, not every time"


def test_the_llm_reads_candle_times_in_utc_beside_time_utc():
    midnight = WALL // 86400 * 86400                    # Tuesday 00:00 on the server clock
    bars = [{"t": midnight, "o": 1.0, "h": 2.0, "l": 0.5, "c": 1.5, "v": 1.0}]
    assert analyst.candles(bars, 2.0, count=1, offset=SERVER)[0]["time"] == "Mon 22:00", "it opened at 22:00 UTC on Monday"
    assert analyst.candles(bars, 2.0, count=1)[0]["time"] == "Tue 00:00"


# ── the checklist's hours ──────────────────────────────────────────────────────
def ny_hour(t: float) -> int:
    return int(sessions.local_seconds(t) % 86400 // 3600)


def test_the_hour_table_names_new_york_hours_and_finds_the_current_one():
    rng = np.random.default_rng(5)
    start = 1_780_000_000 // 3600 * 3600
    bars, price = [], 2000.0
    for i in range(24 * 60):                    # bars stamped on the server clock; the drift is at 09:00 New York
        utc = start + i * 3600
        step = rng.normal(0, 1.0) + (2.0 if ny_hour(utc) == 9 else 0.0)
        bars.append({"t": float(utc + SERVER), "o": price, "h": price + abs(step) + 0.3, "l": price - abs(step) - 0.3,
                     "c": price + step, "v": 1.0})
        price += step
    table = cycles.seasonality(bars, 3600, now=float(start + 24 * 60 * 3600), offset=SERVER)
    assert [r["key"] for r in table["significant"] if r["label"].endswith("NY")] == [9]
    shifted = cycles.seasonality(bars, 3600, now=float(start + 24 * 60 * 3600))
    assert [r["key"] for r in shifted["significant"] if r["label"].endswith("NY")] == [11], "read as UTC, the hour moves by two"
    picture = playbook.considerations(bars, 3600, float(start + 24 * 60 * 3600), offset=SERVER)
    assert picture["seasonality"]["significant"][0]["key"] == 9
    assert picture["clock"]["utc"] == cycles.clock(float(start + 24 * 60 * 3600))["utc"], "the clocks stay on UTC"


# ── the auto trade ─────────────────────────────────────────────────────────────
class Brain:
    folder = None
    ready = True

    def __init__(self) -> None:
        self.asked: list[float] = []

    def analyse(self, backend: Any, *, now: float, **kw: Any) -> dict[str, Any]:
        self.asked.append(now)
        return {"ok": False, "reason": "seen enough"}

    def maybe_train(self, backend: Any) -> bool:
        return False


class Feed(Quotes):
    def __init__(self) -> None:
        super().__init__(None)
        self.wall = WALL

    def tick(self, symbol: str) -> dict[str, Any]:
        return {"bid": 2000.0, "ask": 2000.2, "time": self.wall + SERVER - 1, "seen": self.wall - 1}

    def symbol_spec(self, symbol: str) -> dict[str, Any]:
        return {"digits": 2}


def test_the_auto_trade_decides_at_the_close_of_a_server_clock_bar_on_that_bar(tmp_path):
    feed = Feed()
    mind = Brain()
    clock = {"t": 0.0}
    run = autotrade.AutoTrader(feed, "XAUUSD", "H4", brain=mind, mode="brain", clock=lambda: clock["t"], folder=tmp_path)
    server_close = math.ceil((WALL + SERVER) / 14400) * 14400          # the next H4 close on the server clock
    clock["t"] = feed.wall = server_close - SERVER + 20                 # 20 s after it, on the wall clock
    run._bucket = int((clock["t"] + SERVER - 20 - autotrade.BAR_GRACE_S) // 14400)  # the bar before was decided
    run._cycle()
    assert mind.asked == [pytest.approx(server_close + 20)], "asked at once, about the bar that just closed"
