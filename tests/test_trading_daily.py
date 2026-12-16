"""The daily (D1) memory: loading an MT4 export, the dl_ columns, and the forecast readers."""

from __future__ import annotations

import math

import numpy as np

from addons.trading.quant import daily, forecast, memory
from addons.trading.quant.daily import DAY

D0 = 1_700_006_400 // DAY * DAY          # a UTC midnight in 2023

DAILY_COLUMNS = (
    "dl_ret1", "dl_ret5", "dl_ret20", "dl_ret60", "dl_vol_ratio", "dl_vol_rank", "dl_ema20_dist", "dl_ema50_dist",
    "dl_ema200_dist", "dl_ema20_slope", "dl_hi20_dist", "dl_lo20_dist", "dl_hi55_dist", "dl_lo55_dist",
    "dl_prev_body", "dl_prev_upper", "dl_prev_lower", "dl_prev_range", "dl_rsi14", "dl_vr5", "dl_ac1",
    "dl_range_used", "dl_p_bear", "dl_p_side", "dl_p_bull", "dl_cy128_sin", "dl_cy128_cos", "dl_cy128_power",
    "dl_cy256_sin", "dl_cy256_cos", "dl_cy256_power",
)


def walk(days: int = 900, seed: int = 1, *, ar: float = 0.0, cycle: float = 0.0, period: float = 40.0) -> list[dict[str, float]]:
    """Daily candles from a random walk: ``ar`` makes today's move follow yesterday's, ``cycle`` adds a sine."""
    rng = np.random.default_rng(seed)
    price, prev, out = 2000.0, 0.0, []
    for i in range(days):
        move = ar * prev + rng.normal(0, 0.01) + cycle * math.cos(2 * math.pi * i / period) * 0.01
        prev = move
        o, c = price, price * math.exp(move)
        out.append({"t": float(D0 + i * DAY), "o": o, "h": max(o, c) * (1 + abs(rng.normal(0, 0.004))),
                    "l": min(o, c) * (1 - abs(rng.normal(0, 0.004))), "c": c, "v": 1000.0})
        price = c
    return out


def test_an_mt4_export_is_read_and_bad_lines_are_skipped():
    text = ("2026.11.09,00:00,4064.71,4148.50,4054.30,4140.98,345\n"
            "2026.11.10,00:00,4086.43,4146.52,4013.68,4032.72,300\n"
            "2026.11.10,00:00,4086.43,4146.52,4013.68,4033.00,310\n"      # the same day again: the latest wins
            "garbage\n"
            "2026.11.11,00:00,4000,3990,4010,4005,1\n")                    # high below low: dropped
    bars = daily.parse(text)
    assert [b["c"] for b in bars] == [4140.98, 4033.0]
    assert bars[0]["t"] % DAY == 0 and bars[1]["t"] - bars[0]["t"] == DAY


def test_a_broker_suffix_still_finds_the_file(tmp_path):
    (tmp_path / "XAUUSD1440.csv").write_text("2026.11.09,00:00,1,2,0.5,1.5,10\n", encoding="utf-8")
    assert len(daily.load("XAUUSDcheck", tmp_path)) == 1
    assert daily.load("EURUSD", tmp_path) == []


def test_a_row_sees_only_the_days_closed_by_its_close():
    bars = walk(400)
    t_close = np.array([D0 + 300 * DAY + 5 * 3600.0])                       # five hours into day 300
    price, hi, lo = np.array([2000.0]), np.array([2010.0]), np.array([1990.0])
    base = daily.feature_columns(bars, t_close, price, hi, lo, key="a")
    changed = [dict(b) for b in bars]
    for b in changed[300:]:                                                  # day 300 (still open) and everything after
        b["o"], b["h"], b["l"], b["c"] = b["o"] * 2, b["h"] * 3, b["l"] * 0.5, b["c"] * 2
    again = daily.feature_columns(changed, t_close, price, hi, lo, key="b")
    assert set(base) == set(DAILY_COLUMNS)
    for name in base:
        assert np.allclose(base[name], again[name], equal_nan=True), f"{name} looked at a day that had not closed"
    edge = np.array([D0 + 301 * DAY + 0.0])                                  # the very moment day 300 closes
    just_before = daily.feature_columns(bars, edge - 1, price, hi, lo, key="c")
    just_before_changed = daily.feature_columns(changed, edge - 1, price, hi, lo, key="d")
    assert np.allclose(just_before["dl_ret1"], just_before_changed["dl_ret1"])
    after, after_changed = (daily.feature_columns(b, edge, price, hi, lo, key=k) for b, k in ((bars, "e"), (changed, "f")))
    assert after["dl_ret1"][0] != after_changed["dl_ret1"][0], "once day 300 has closed it counts"


def test_too_little_history_gives_nothing():
    assert daily.feature_columns(walk(30), np.array([D0 + 40 * DAY]), np.array([1.0]), np.array([1.0]), np.array([1.0])) == {}
    assert daily.brief(walk(30), D0 + 40 * DAY, price=2000.0) == {}


def test_the_memory_gets_the_dl_group_only_with_daily_bars():
    base = [{"t": float(D0 + 800 * DAY + i * 300), "o": 2000.0 + i * 0.01, "h": 2001.0 + i * 0.01, "l": 1999.0 + i * 0.01,
             "c": 2000.5 + i * 0.01, "v": 10.0} for i in range(288 * 3)]
    bars = memory.resample(base, 900, base[-1]["t"] + 300)
    plain, names = memory.feature_matrix(bars, 900)
    with_daily, names_d = memory.feature_matrix(bars, 900, daily_bars=walk(1000))
    assert not any(n.startswith("dl_") for n in names)
    assert sorted(n for n in names_d if n.startswith("dl_")) == sorted(DAILY_COLUMNS)
    assert with_daily.shape[1] == plain.shape[1] + len(DAILY_COLUMNS)
    assert names_d[: len(names)] == names, "the existing columns keep their places"


def test_a_cycle_that_is_really_there_passes_and_noise_does_not():
    planted = np.array([b["c"] for b in walk(700, cycle=1.5, period=40.0)])
    found = forecast.cycle_view(planted)
    assert found["passed"] and any(abs(f["period_days"] - 40) <= 6 for f in found["passed"])
    noise = np.array([b["c"] for b in walk(700, seed=5)])
    assert forecast.cycle_view(noise)["passed"] == []


def test_the_network_claims_an_edge_only_when_it_beats_a_constant_guess_on_unseen_days():
    noise = walk(800, seed=7)
    ind = daily.indicators(noise)
    result = forecast.walk_forward(ind, len(noise) - 1)
    assert result["1d"]["edge"] is False and "p_up" not in result["1d"], "a number that did not earn its place is withheld"
    momentum = walk(800, seed=7, ar=0.7)
    ind = daily.indicators(momentum)
    result = forecast.walk_forward(ind, len(momentum) - 1)
    assert result["1d"]["edge"] is True and result["1d"]["oos_hit"] > result["1d"]["constant_guess_hit"] + 0.05
    assert 0.0 <= result["1d"]["p_up"] <= 1.0


def test_the_brief_says_what_it_rests_on_and_what_failed(tmp_path):
    bars = walk(900, seed=2)
    now = bars[-1]["t"] + DAY + 10 * 3600
    brief = daily.brief(bars, now, price=bars[-1]["c"], day_hi=bars[-1]["c"] * 1.01, day_lo=bars[-1]["c"] * 0.99, key="t")
    for key in ("days", "atr_d", "trend", "volatility", "regime", "today", "next_day", "after_a_day", "forecast", "note"):
        assert key in brief
    assert brief["forecast"]["verdict"].startswith("none of the three passed")
    assert 0 <= brief["today"]["days_wider_pct"] <= 100
    low, high = brief["next_day"]["move_90pct_atr"]
    assert low < 0 < high


