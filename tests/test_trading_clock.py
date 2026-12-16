"""The broker's clock. MT4 stamps quotes and bars in server time (MetaQuotes-Demo: UTC+2), while ``time.time()`` is UTC.

A wall-clock "now" made the newest two hours of bars look unfinished, so every live view read the past: on 2026-12-15 the
H1 decision was made on the bar that closed at 08:00 server time while the server clock showed 10:47. No network.
"""

from __future__ import annotations

from typing import Any

import numpy as np

from addons.trading.quant import (
    cycles,
    freedata,
    memory,
    playbook,
    sessions,
)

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
