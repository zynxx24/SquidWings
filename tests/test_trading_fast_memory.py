"""The memory's two slow loops, now whole-array numpy: the same answers as the bar-by-bar code they replaced.

``memory.outcomes`` must match the old loop exactly (the same comparisons on the same float64 numbers), and
``confluence.regime_rows`` must match ``hurst``, ``variance_ratio``, ``autocorr`` and ``sign_entropy`` called bar by bar
(the sums run in another order, so to about 1e-12)."""

from __future__ import annotations

import math

import numpy as np
import pytest

from addons.trading.quant import confluence, memory
from addons.trading.quant.memory import PLANS, SL, TIMEOUT, TP, wilder_atr


def _outcomes_loop(bars, base, seconds, hold, spread):
    """memory.outcomes as it was before 2026-12-15: one bar and one plan at a time."""
    n, plans = len(bars), len(PLANS)
    cls = np.full((n, plans), -1, dtype=np.int8)
    res = np.zeros((n, plans), dtype=np.float32)
    done = np.zeros(n, dtype=bool)
    bt = np.array([b["t"] for b in base])
    bh = np.array([b["h"] for b in base])
    bl = np.array([b["l"] for b in base])
    bc = np.array([b["c"] for b in base])
    h = np.array([b["h"] for b in bars])
    lo = np.array([b["l"] for b in bars])
    c = np.array([b["c"] for b in bars])
    atr = wilder_atr(h, lo, c)
    width = hold * max(1, seconds // memory.BASE_SECONDS)
    starts = np.searchsorted(bt, np.array([b["t"] for b in bars]) + seconds, side="left")
    for i in range(n):
        j0 = int(starts[i])
        j1 = j0 + width
        if j1 > len(bt):
            continue
        done[i] = True
        low_path = np.minimum.accumulate(bl[j0:j1])
        high_path = np.maximum.accumulate(bh[j0:j1])
        neg_low = -low_path
        a = atr[i]
        for p, (side, sl, tp) in enumerate(PLANS):
            if side > 0:
                entry = c[i] + spread
                hit_sl = int(np.searchsorted(neg_low, -(entry - sl * a), side="left"))
                hit_tp = int(np.searchsorted(high_path, entry + tp * a, side="left"))
                exit_r = (bc[j1 - 1] - entry) / a
            else:
                entry = c[i]
                hit_sl = int(np.searchsorted(high_path, entry + sl * a - spread, side="left"))
                hit_tp = int(np.searchsorted(neg_low, -(entry - tp * a - spread), side="left"))
                exit_r = (entry - bc[j1 - 1] - spread) / a
            if hit_sl < width and hit_sl <= hit_tp:
                cls[i, p], res[i, p] = SL, -sl
            elif hit_tp < width:
                cls[i, p], res[i, p] = TP, tp
            else:
                cls[i, p], res[i, p] = TIMEOUT, exit_r
    return cls, res, done


def _m5(n: int, seed: int, flat_every: int = 0) -> list[dict[str, float]]:
    """A random walk of M5 bars, some of them flat (a quiet market: equal highs and lows touch both levels at once)."""
    rng = np.random.default_rng(seed)
    price, out = 2000.0, []
    for i in range(n):
        step = 0.0 if flat_every and i % flat_every == 0 else float(rng.normal(0, 1.2))
        o, c = price, price + step
        hi = max(o, c) + abs(float(rng.normal(0, 0.6)))
        lo = min(o, c) - abs(float(rng.normal(0, 0.6)))
        out.append({"t": 1_700_000_100.0 + 300 * i, "o": o, "h": hi, "l": lo, "c": c, "v": 10.0})
        price = c
    return out


@pytest.mark.parametrize(("timeframe", "spread"), [("M15", 0.0), ("M15", 0.35), ("H1", 0.6)])
def test_outcomes_match_the_bar_by_bar_loop_exactly(timeframe: str, spread: float) -> None:
    base = _m5(4000, 3, flat_every=17)
    seconds = memory.TIMEFRAMES[timeframe]
    bars = memory.resample(base, seconds, base[-1]["t"] + 300)
    hold = memory.HOLD_BARS[timeframe]
    fast = memory.outcomes(bars, base, seconds, hold, spread)
    slow = _outcomes_loop(bars, base, seconds, hold, spread)
    for got, want in zip(fast, slow, strict=True):
        assert got.dtype == want.dtype and got.shape == want.shape
        assert np.array_equal(got, want), f"{timeframe} spread {spread}: {np.argwhere(got != want)[:5]}"
    assert fast[2].sum() > 0 and not fast[2][-1], "bars without a full future are not done"


def test_outcomes_of_too_short_a_history_are_all_unknown() -> None:
    base = _m5(30, 5)
    bars = memory.resample(base, 900, base[-1]["t"] + 300)
    cls, res, done = memory.outcomes(bars, base, 900, 16, 0.2)
    assert not done.any() and (cls == -1).all() and (res == 0).all()


def _regime_loop(r: np.ndarray, window: int = confluence.REGIME_WINDOW):
    n = len(r)
    out = [np.full(n, np.nan) for _ in range(4)]
    for i in range(window, n):
        w = r[i - window + 1:i + 1]
        values = (confluence.hurst(w), confluence.variance_ratio(w), confluence.autocorr(w[-32:]),
                  confluence.sign_entropy(w[-20:]))
        for column, value in zip(out, values, strict=True):
            column[i] = value
    return out


def test_regime_rows_match_the_measurements_bar_by_bar() -> None:
    rng = np.random.default_rng(11)
    r = rng.normal(0, 1.0, 900)
    r[100:180] = 0.0                       # a shut market: chunks without spread, a window of zeros
    r[300:340:2] = 0.0                     # every other bar unchanged
    r[500:540] = np.abs(r[500:540])        # a run of rises: entropy 0, autocorrelation of a one-way market
    r[700:760] = 0.25                      # constant moves: flat halves for the autocorrelation
    fast = confluence.regime_rows(r)
    slow = _regime_loop(r)
    for name, got, want in zip(("hurst", "variance_ratio", "autocorr", "sign_entropy"), fast, slow, strict=True):
        assert np.array_equal(np.isnan(got), np.isnan(want)), name
        ok = ~np.isnan(want)
        assert np.allclose(got[ok], want[ok], rtol=1e-9, atol=1e-12), (name, np.max(np.abs(got[ok] - want[ok])))


@pytest.mark.parametrize("fn", [np.mean, np.std])
def test_rolling_windows_match_the_bar_by_bar_loop(fn) -> None:
    rng = np.random.default_rng(2)
    x = rng.normal(2000, 15, 600)
    x[50] = np.nan                                   # a gap poisons the windows that hold it, as before
    want = np.full(len(x), np.nan)
    for i in range(30, len(x) + 1):
        want[i - 1] = fn(x[i - 30:i])
    got = confluence._rolling(x, 30, fn)
    assert np.array_equal(np.isnan(got), np.isnan(want))
    assert np.allclose(got, want, rtol=1e-12, atol=0, equal_nan=True)
    assert np.isnan(confluence._rolling(x[:10], 30, fn)).all()


def test_the_matrix_still_never_looks_ahead_and_short_series_are_empty() -> None:
    assert all(np.isnan(col).all() for col in confluence.regime_rows(np.zeros(40)))
    base = _m5(700, 9)
    early, later = confluence.matrix(base[:400]), confluence.matrix(base)
    assert np.allclose(early[350], later[350], equal_nan=True)
    assert math.isfinite(float(np.nanmean(later[:, 9])))
