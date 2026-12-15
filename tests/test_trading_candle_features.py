"""The candle AI's forecast as columns for the Rust learner: the unit it measures in, the columns from its guesses, their alignment with the
learner's rows, the cached table that grows by the tail, and the signature that tells the learner its candle model changed. Offline."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from addons.trading.quant import candle_boost, candle_features, m5store

BAR = 300
FIRST = 1_800_000_000
NAME = "XAUUSD"
TARGETS = 36                           # 12 candles x (close, high, low)


@pytest.fixture(autouse=True)
def own_folder(tmp_path, monkeypatch):
    """The table is cached in a file: one folder per test, or a test would find the one before it."""
    monkeypatch.setenv("TRADING_RUST_DIR", str(tmp_path / "rust"))


def make_bars(n: int, first: int = FIRST) -> np.ndarray:
    """[n, 6] t, o, h, l, c, v: a gentle wave, every bar 2 wide (high - low), so its true range is 2 once the previous close is inside."""
    out = np.zeros((n, 6))
    for i in range(n):
        mid = 2000.0 + 5.0 * np.sin(i / 7.0)
        out[i] = (first + BAR * i, mid, mid + 1.0, mid - 1.0, mid, 10.0)
    return out


def as_rows(bars: np.ndarray) -> list[dict[str, float]]:
    return [{"t": float(b[0]), "o": float(b[1]), "h": float(b[2]), "l": float(b[3]), "c": float(b[4]), "v": float(b[5])} for b in bars]


def stamp_guesses(bars: np.ndarray, targets: int = TARGETS) -> np.ndarray:
    """A guess for each bar that carries its own open time, so a test can see which bar a row of the table came from."""
    out = np.zeros((len(bars), targets, 3), dtype=np.float32)
    out[:, :, 0], out[:, :, 1], out[:, :, 2] = -1.0, 0.5, 2.0
    out[:, 6, 1] = ((bars[:, 0] - FIRST) / BAR / 1000.0).astype(np.float32)   # candle 3's close, middle guess = the bar's index / 1000 (cm_mid_3)
    return out


# ── the unit ────────────────────────────────────────────────────────────────────────────────────
def test_the_unit_is_the_mean_true_range_of_the_last_fourteen_bars():
    bars = make_bars(40)
    unit = candle_features.m5_unit(bars)
    assert np.isnan(unit[:13]).all() and not np.isnan(unit[13:]).any()
    prev = np.concatenate([[bars[0, 1]], bars[:-1, 4]])
    tr = np.maximum(bars[:, 2], prev) - np.minimum(bars[:, 3], prev)
    assert unit[13] == pytest.approx(tr[:14].mean()) and unit[30] == pytest.approx(tr[17:31].mean())
    assert unit[13] >= 2.0 - 1e-9, "a range of 2 per bar can never average less"
    assert np.isnan(candle_features.m5_unit(make_bars(5))).all(), "fewer bars than the window: no unit"


def test_a_gap_up_counts_in_the_true_range_through_the_previous_close():
    bars = make_bars(40)
    bars[20, 1:5] = (2100.0, 2101.0, 2099.0, 2100.0)               # the market jumped 100 up between two bars
    unit = candle_features.m5_unit(bars)
    assert unit[20] > unit[19] + 5.0, "the gap shows in the average, not only the bar's own high - low (2 wide)"


# ── the columns ────────────────────────────────────────────────────────────────────────────────
def test_the_columns_come_from_the_guesses_in_a_fixed_order():
    assert candle_features.NAMES[0] == "cm_scale" and len(candle_features.NAMES) == 1 + 3 * 7
    assert candle_features.NAMES[1:8] == tuple(f"cm_{k}_3" for k in candle_features.KINDS)
    guesses = np.zeros((2, TARGETS, 3), dtype=np.float32)
    guesses[:, :, 0], guesses[:, :, 1], guesses[:, :, 2] = -1.0, 0.0, 1.0
    # candle 3 (index 6): the close, high and low guesses (q10, q50, q90) of the third candle
    guesses[0, 6] = (-1.0, 0.5, 2.0)                       # close: middle 0.5, band 3 wide
    guesses[0, 1] = (0.0, 0.2, 1.0)                        # candle 1 high
    guesses[0, 4] = (0.0, 0.4, 3.0)                        # candle 2 high: the highest 90% high of the first three
    guesses[0, 7] = (0.0, 0.1, 2.0)                        # candle 3 high
    guesses[0, 2] = (-0.5, -0.1, 0.0)                      # candle 1 low
    guesses[0, 5] = (-2.5, -0.3, 0.0)                      # candle 2 low: the lowest 10% low
    guesses[0, 8] = (-1.0, -0.2, 0.0)                      # candle 3 low
    cols = candle_features.kinds(guesses)
    assert cols.shape == (2, 21) and cols.dtype == np.float32
    third = {kind: cols[0, 14 + i] for i, kind in enumerate(candle_features.KINDS)}          # the h=12 block starts at 14; h=3 is the first
    first_block = {kind: cols[0, i] for i, kind in enumerate(candle_features.KINDS)}
    assert first_block["up"] == pytest.approx(candle_boost.p_up(-1.0, 0.5, 2.0))
    assert first_block["mid"] == pytest.approx(0.5) and first_block["band"] == pytest.approx(3.0)
    assert first_block["high"] == pytest.approx(3.0) and first_block["low"] == pytest.approx(-2.5)
    assert first_block["high50"] == pytest.approx(0.4) and first_block["low50"] == pytest.approx(-0.3)
    assert third["mid"] == pytest.approx(0.0), "the twelfth candle is still the flat guess"
    assert np.isfinite(cols).all()


def test_a_guess_that_is_not_a_number_becomes_a_zero_column_not_a_poisoned_row():
    guesses = np.zeros((1, TARGETS, 3), dtype=np.float32)
    guesses[:, :, 2] = 1.0
    guesses[0, 0, 1] = np.nan
    assert np.isfinite(candle_features.kinds(guesses)).all()


# ── rows: the learner's rows meet the guesses ────────────────────────────────────────────────
def handmade_table(n: int = 30) -> candle_features.Table:
    t = FIRST + BAR * np.arange(n, dtype=np.float64)
    f = np.zeros((n, 21), dtype=np.float32)
    f[:, 0] = 0.6                                       # cm_up_3
    f[:, 1] = np.arange(n) * 0.1                        # cm_mid_3 (scaled)
    f[:, 3] = 1.5                                       # cm_high_3 (scaled)
    unit = np.full(n, 2.0)
    unit[5] = np.nan
    return candle_features.Table(t, f, unit)


def test_a_row_reads_the_bar_that_closed_when_it_was_decided_and_scales_to_its_own_atr(monkeypatch):
    monkeypatch.setattr(candle_features, "table", lambda *a, **k: handmade_table())
    # row decided at T = bar open + 300 reads the bar that opened at T - 300 (index 9 here); its ATR is 4, the bar's unit 2: scale 0.5
    times = np.array([FIRST + BAR * 9 + BAR], dtype=np.float64)
    out = candle_features.rows(NAME, times, np.array([4.0]))
    names = list(candle_features.NAMES)
    assert out.shape == (1, 22) and out.dtype == np.float32
    assert out[0, names.index("cm_scale")] == pytest.approx(0.5)
    assert out[0, names.index("cm_mid_3")] == pytest.approx(0.9 * 0.5), "price columns are multiplied by unit / atr"
    assert out[0, names.index("cm_high_3")] == pytest.approx(1.5 * 0.5)
    assert out[0, names.index("cm_up_3")] == pytest.approx(0.6), "a chance is not scaled"


def test_a_row_without_a_bar_of_its_own_or_without_an_atr_gets_zeros(monkeypatch):
    monkeypatch.setattr(candle_features, "table", lambda *a, **k: handmade_table())
    times = np.array([FIRST + BAR * 6,                      # bar index 5, whose unit is NaN
                      FIRST + BAR * 500,                    # after the table
                      FIRST - BAR * 40,                     # before it
                      FIRST + BAR * 10 + 17,                # not on a bar boundary
                      FIRST + BAR * 8], dtype=np.float64)   # fine, but its ATR is 0
    out = candle_features.rows(NAME, times, np.array([4.0, 4.0, 4.0, 4.0, 0.0]))
    assert (out == 0.0).all()


def test_rows_survive_an_atr_that_is_not_a_number(monkeypatch):
    monkeypatch.setattr(candle_features, "table", lambda *a, **k: handmade_table())
    out = candle_features.rows(NAME, np.array([FIRST + BAR * 10], dtype=np.float64), np.array([np.nan]))
    assert np.isfinite(out).all() and (out == 0.0).all()


# ── out-of-fold guesses take the place of the model's own for the bars it trained on ──────────────
@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(candle_boost, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(m5store, "STORE", tmp_path / "m5")
    (tmp_path / "m5").mkdir()
    bars = make_bars(400)
    (m5store.STORE / f"{NAME}.csv").write_text("".join(f"{int(t)},{o},{h},{low},{c},{v}\n" for t, o, h, low, c, v in bars), encoding="utf-8")
    candle_boost.run_dir(NAME).mkdir(parents=True)
    return bars


def write_oof(bars: np.ndarray, covered: int, value: float, last_time: float | None = None) -> None:
    """The out-of-fold file of the saved model (``model_mtime_ns`` says which model it was made for, as candle_boost writes it)."""
    folder = candle_boost.run_dir(NAME)
    model = candle_boost.model_path(NAME)
    np.full((covered, TARGETS, 3), value, dtype="<f4").tofile(folder / "oof.f32")
    meta = {"bars": covered, "last_time": bars[covered - 1, 0] if last_time is None else last_time,
            "model_mtime_ns": model.stat().st_mtime_ns if model.exists() else 0}
    (folder / "oof.json").write_text(json.dumps(meta), encoding="utf-8")


def test_the_bars_the_model_trained_on_take_their_out_of_fold_guesses_matched_by_time(store):
    write_oof(store, 300, 9.0)
    window = store[50:]                                        # the table's bars start later than the store's
    own = np.zeros((len(window), TARGETS, 3), dtype=np.float32)
    mixed = candle_features._with_out_of_fold(NAME, own, window)
    covered_here = 300 - 50
    assert (mixed[:covered_here] == 9.0).all() and (mixed[covered_here:] == 0.0).all(), "the newest bars keep the model's own guess"


def test_out_of_fold_guesses_for_another_history_are_refused(store):
    write_oof(store, 300, 9.0, last_time=store[299, 0] + BAR)
    with pytest.raises(RuntimeError, match="riwayat M5 berubah"):
        candle_features._with_out_of_fold(NAME, np.zeros((400, TARGETS, 3), dtype=np.float32), store)


# ── the signature ──────────────────────────────────────────────────────────────────────────────
def test_the_signature_follows_the_candle_model_and_its_out_of_fold_file(store, monkeypatch):
    assert candle_features.signature(NAME) is None, "no model yet"
    folder = candle_boost.run_dir(NAME)
    candle_boost.model_path(NAME).write_text("{}", encoding="utf-8")
    assert candle_features.signature(NAME) is None, "a model without out-of-fold guesses is not enough"
    write_oof(store, 300, 1.0)
    first = candle_features.signature(NAME)
    assert first and candle_features.signature(NAME) == first
    import os

    os.utime(candle_boost.model_path(NAME), ns=(1, 2_000_000_000))
    assert candle_features.signature(NAME) is None, "a new candle model leaves the old out-of-fold file made for the one before"
    write_oof(store, 300, 1.0)
    os.utime(candle_boost.run_dir(NAME) / "oof.f32", ns=(1, 3_000_000_000))
    assert candle_features.signature(NAME) not in (None, first), "the new model and its own guesses are a new signature"
    monkeypatch.setenv("TRADING_RUST_CANDLE", "off")
    assert candle_features.signature(NAME) is None and not candle_features.enabled()
    assert (folder / "oof.f32").exists()


# ── the table: built whole once, grown by the tail, never waiting when it may not ──────────────────
class Counting:
    """Replaces the three things that touch the model and the store, and remembers how it was asked."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, bars: np.ndarray) -> None:
        self.bars, self.calls, self.sig = bars, [], "sig-1"
        monkeypatch.setattr(candle_features, "signature", lambda symbol: self.sig)
        monkeypatch.setattr(candle_features, "_closed_bars", lambda symbol, backend, now: as_rows(self.bars))
        monkeypatch.setattr(candle_features, "_model_guesses", self.guesses)
        monkeypatch.setattr(candle_features, "_with_out_of_fold", lambda symbol, guesses, bars: guesses)

    def guesses(self, path: Path, bars: np.ndarray, timeout: float = 600.0) -> np.ndarray:
        self.calls.append(len(bars))
        return stamp_guesses(bars)

    def grow(self, extra: int) -> None:
        self.bars = make_bars(len(self.bars) + extra)


def test_a_table_is_built_once_then_grows_only_by_the_bars_that_came(monkeypatch):
    context = candle_features.CONTEXT_BARS
    n = context + 200                                                     # long enough that the tail's context is shorter than the table
    fake = Counting(monkeypatch, make_bars(n))
    with pytest.raises(candle_features.NotReady, match="belum dibuat"):
        candle_features.table(NAME, build=False)
    assert fake.calls == []
    built = candle_features.table(NAME)
    assert len(built.t) == n and fake.calls == [n]
    assert candle_features.table(NAME, build=False) is not None and fake.calls == [n], "the cache answers without asking the model"
    fake.grow(5)
    grown = candle_features.table(NAME, build=False)
    assert len(grown.t) == n + 5 and fake.calls == [n, context + 5], "only the tail and its context are guessed"
    mid = candle_features.KINDS.index("mid")
    assert grown.t[n + 4] == FIRST + BAR * (n + 4) and grown.t[n] == FIRST + BAR * n
    for index in (10, n - 1, n, n + 4):                                   # each row of the table is the guess of its own bar, old or new
        assert grown.f[index, mid] == pytest.approx(index / 1000.0), index
    assert (np.diff(grown.t) == BAR).all(), "the old rows and the new ones join without a gap or a repeat"
    again = candle_features.table(NAME, build=False)
    assert len(again.t) == n + 5 and fake.calls == [n, context + 5], "nothing new: nothing asked"


def test_a_new_candle_model_makes_the_table_be_built_again(monkeypatch):
    fake = Counting(monkeypatch, make_bars(400))
    candle_features.table(NAME)
    fake.sig = "sig-2"
    with pytest.raises(candle_features.NotReady):
        candle_features.table(NAME, build=False)
    candle_features.table(NAME)
    assert fake.calls == [400, 400]


def test_a_table_that_no_longer_fits_the_bars_is_built_again(monkeypatch):
    fake = Counting(monkeypatch, make_bars(400, first=FIRST))
    candle_features.table(NAME)
    fake.bars = make_bars(420, first=FIRST - 20 * BAR)             # history grew at the front: the cached table starts after the first bar
    with pytest.raises(candle_features.NotReady):
        candle_features.table(NAME, build=False)
    rebuilt = candle_features.table(NAME)
    assert len(rebuilt.t) == 420 and fake.calls == [400, 420]


def test_too_few_bars_or_no_model_is_not_ready_and_never_a_crash(monkeypatch):
    Counting(monkeypatch, make_bars(100))
    with pytest.raises(candle_features.NotReady, match="terlalu sedikit"):
        candle_features.table(NAME)
    monkeypatch.setattr(candle_features, "signature", lambda symbol: None)
    with pytest.raises(candle_features.NotReady, match="belum ada model candle"):
        candle_features.table(NAME)


def test_a_live_row_does_not_wait_for_a_table_someone_else_is_building(monkeypatch):
    Counting(monkeypatch, make_bars(400))
    started, release = threading.Event(), threading.Event()
    seen: dict[str, Any] = {}

    def hold() -> None:
        with candle_features._lock:
            started.set()
            release.wait(5)

    worker = threading.Thread(target=hold)
    worker.start()
    try:
        assert started.wait(5)
        with pytest.raises(candle_features.NotReady, match="sedang dibuat"):
            candle_features.table(NAME, build=False)
        assert candle_features.warm_in_background(NAME) is False, "one build at a time"
        seen["ok"] = True
    finally:
        release.set()
        worker.join()
    assert seen["ok"]


def test_warming_in_the_background_builds_the_table(monkeypatch):
    fake = Counting(monkeypatch, make_bars(400))
    assert candle_features.warm_in_background(NAME) is True
    for _ in range(100):
        if fake.calls:
            break
        threading.Event().wait(0.05)
    for _ in range(100):                                                  # the thread saves the table after the guesses
        try:
            candle_features.table(NAME, build=False)
            break
        except candle_features.NotReady:
            threading.Event().wait(0.05)
    assert fake.calls == [400]
