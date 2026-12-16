"""Kalman filter, ADX, the day's VWAP and the hidden Markov model the regime columns are made of."""

from __future__ import annotations

import math
import random

import pytest

from addons.trading.quant import features as F
from addons.trading.quant.hmm import GaussianHMM, label_states


def _walk(n: int, seed: int = 1, drift_period: int = 400, vol: float = 0.0006) -> list[dict[str, float]]:
    rng = random.Random(seed)
    bars, px = [], 1.1
    for i in range(n):
        drift = 0.00003 * ((i // drift_period) % 2 * 2 - 1)
        o = px
        c = px + drift + rng.gauss(0, vol)
        bars.append({"t": 1_700_000_000 + i * 300, "o": o, "h": max(o, c) + abs(rng.gauss(0, vol / 2)),
                     "l": min(o, c) - abs(rng.gauss(0, vol / 2)), "c": c, "v": rng.randint(50, 300)})
        px = c
    return bars


# ---------------------------------------------------------------- features


def test_kalman_tracks_a_constant_price():
    level, slope, innov, z = F.kalman([1.2] * 200)
    assert level[-1] == pytest.approx(1.2, abs=1e-6)
    assert abs(slope[-1]) < 1e-6


def test_kalman_slope_is_positive_on_a_rising_price():
    closes = [1.0 + 0.0005 * i + 0.00001 * math.sin(i) for i in range(300)]
    level, slope, _, _ = F.kalman(closes)
    assert slope[-1] > 0
    assert level[-1] == pytest.approx(closes[-1], abs=0.002)


def test_adx_is_high_in_a_straight_trend_and_low_in_a_flat_market():
    up = [{"t": i * 300, "h": 1.0 + 0.001 * i + 0.0002, "l": 1.0 + 0.001 * i - 0.0002, "c": 1.0 + 0.001 * i, "o": 1.0 + 0.001 * i} for i in range(120)]
    assert F.adx(up)[-1] > 40
    flat = [{"t": i * 300, "h": 1.0 + 0.0002, "l": 1.0 - 0.0002, "c": 1.0 + (0.0001 if i % 2 else -0.0001), "o": 1.0} for i in range(120)]
    assert F.adx(flat)[-1] < 30


def test_vwap_resets_each_utc_day():
    day1 = [{"t": 1_700_000_000 + i * 300, "h": 2.0, "l": 2.0, "c": 2.0, "v": 10} for i in range(3)]
    day2_start = (1_700_000_000 // 86400 + 1) * 86400
    day2 = [{"t": day2_start + i * 300, "h": 4.0, "l": 4.0, "c": 4.0, "v": 10} for i in range(3)]
    vw = F.vwap_daily(day1 + day2)
    assert vw[2] == pytest.approx(2.0)
    assert vw[-1] == pytest.approx(4.0)


# ---------------------------------------------------------------- HMM


def test_hmm_separates_two_clear_clusters_and_filters_causally():
    rng = random.Random(3)
    low = [[rng.gauss(0.2, 0.05), rng.gauss(0.2, 0.05)] for _ in range(150)]
    high = [[rng.gauss(2.0, 0.05), rng.gauss(2.0, 0.05)] for _ in range(150)]
    data = low + high
    model = GaussianHMM(2).fit(data, iters=30)
    post = model.filter(data)
    assert all(abs(sum(p) - 1) < 1e-9 for p in post)
    assert max(post[-1]) > 0.9 and max(post[0]) > 0.9
    assert post[0].index(max(post[0])) != post[-1].index(max(post[-1]))


def test_state_labels_pick_highvol_then_trend():
    m = GaussianHMM(3)
    m.mu = [[0.1, 0.1, 0.2, 1.0], [0.9, 0.9, 0.8, 1.1], [0.5, 0.5, 0.3, 2.5]]
    m.var = [[1, 1, 1, 1]] * 3
    lab = label_states(m)
    assert lab == {"trend": 1, "range": 0, "highvol": 2}


# ---------------------------------------------------------------- entry rule


# ---------------------------------------------------------------- risk engine


# ---------------------------------------------------------------- backtest


# ---------------------------------------------------------------- CSV loader


# ---------------------------------------------------------------- live proposal engine


