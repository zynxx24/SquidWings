"""The fast candle model (Rust quantile trees, addons/trading/quant/candle_boost.py) and how the trading system picks
between it and the GPT sizes.

The Rust tests build the worker and train on made-up bars whose range follows the hour of the day and whose direction
is a coin toss: the band must be learnt, and the GPT's exam (Python) must read the same as the Rust exam."""

from __future__ import annotations

import json
import shutil
from typing import Any

import numpy as np
import pytest

from addons.trading.quant import candle_boost, candle_view, m5store
from brain.utils import rust_worker


def rhythm_bars(n: int, seed: int = 5) -> np.ndarray:
    """M5 bars: busy from 07:00 to 16:00 UTC, quiet otherwise; the close a coin toss."""
    rng = np.random.default_rng(seed)
    t = 1_700_000_000.0 + 300.0 * np.arange(n)
    vol = np.where(((t % 86400) // 3600 >= 7) & ((t % 86400) // 3600 < 16), 3.0, 0.8)
    step = rng.uniform(-1, 1, n) * vol
    close = 2000.0 + np.cumsum(step)
    open_ = np.r_[2000.0, close[:-1]]
    high = np.maximum(open_, close) + rng.uniform(0, 1, n) * vol
    low = np.minimum(open_, close) - rng.uniform(0, 1, n) * vol
    return np.column_stack([t, open_, high, low, close, np.full(n, 100.0)])


# ── without Rust ──────────────────────────────────────────────────────────────
def test_the_forecast_package_turns_atr_guesses_into_prices():
    q = [[-0.5, 0.0, 0.5], [0.1, 0.4, 1.0], [-1.0, -0.4, -0.1]] * 12
    out = candle_boost.package(q, 1_800_000_000, 2000.0, 0.001, {"score": 0.999, "band_edge": True}, {"size": "boost"})
    first = out["candles"][0]
    assert len(out["candles"]) == 12 and out["atr_price"] == 2.0 and out["size"] == "boost"
    assert first["close_p10_p90"] == [pytest.approx(2000 * np.exp(-0.0005), abs=1e-3), pytest.approx(2000 * np.exp(0.0005), abs=1e-3)]
    assert first["low_p10"] < first["low"] <= first["close"] <= first["high"] < first["high_p90"]
    assert first["p_up"] == pytest.approx(0.5) and out["exam"]["band_edge"] is True
    assert candle_boost.p_up(0.1, 0.3, 0.6) > 0.9 and candle_boost.p_up(-0.6, -0.3, -0.1) < 0.1


def test_the_walk_forward_line_counts_the_months_that_held():
    st = {"walk_forward": [
        {"from": "2026-06-01 00:00", "to": "2026-07-01", "band_score": 0.97, "loss": 0.99, "gain_points": [0.1, 0.0]},
        {"from": "2026-07-01", "to": "2026-08-01 00:00", "band_score": 1.01, "loss": 1.002, "gain_points": [0.1, -0.2]}]}
    line = candle_boost.walk_forward_line(st) or ""
    assert "2 periode (2026-06-01 .. 2026-08-01)" in line
    assert "pita lebih akurat di 1 dari 2" in line and "tidak ada candle yang lebih buruk di 1 dari 2" in line
    assert candle_boost.walk_forward_line({}) is None


def test_the_candle_view_is_the_rust_models_and_says_when_there_is_none(monkeypatch, tmp_path):
    monkeypatch.delenv("CANDLE_LM_OFF", raising=False)
    monkeypatch.setattr(candle_boost, "RUNS", tmp_path)
    rows = [{"t": r[0], "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5]} for r in rhythm_bars(1300)]
    assert candle_view.view("XAUUSD", rows)["ok"] is False
    folder = candle_boost.run_dir("XAUUSD")
    folder.mkdir(parents=True)
    (folder / "model.json").write_text("{}", encoding="utf-8")
    seen: dict[str, Any] = {}

    def fake_predict(bars: np.ndarray, symbol: str = "XAUUSD") -> dict[str, Any]:
        seen["bars"] = len(bars)
        return candle_boost.package([[-0.5, 0.0, 0.5], [0.1, 0.4, 1.0], [-1.0, -0.4, -0.1]] * 12, int(bars[-1, 0]), 2000.0,
                                    0.001, {"band_edge": True}, {"size": "boost"})

    monkeypatch.setattr(candle_boost, "predict", fake_predict)
    view = candle_view.view("XAUUSD", rows)
    assert view["ok"] and view["size"] == "boost" and seen["bars"] == 1300
    assert {s["strength"] for s in view["scenarios"] if s["kind"].startswith("reversal")} == {"teruji"}


# ── with Rust ─────────────────────────────────────────────────────────────────
needs_rust = pytest.mark.skipif(shutil.which("cargo") is None and not rust_worker.binary_path().exists(),
                                reason="Rust is not installed here")


@pytest.fixture(scope="module")
def trained(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """One training of the small size on 20,000 made-up bars (one walk-forward month), shared by the tests below."""
    assert rust_worker.build(wait=True), "cargo build failed (see the log)"
    root = tmp_path_factory.mktemp("candle")
    store, runs = root / "store", root / "runs"
    store.mkdir()
    bars = rhythm_bars(20_000)
    (store / "XAUUSD.csv").write_text("\n".join(",".join(repr(float(v)) for v in row) for row in bars) + "\n")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(m5store, "STORE", store)
        mp.setattr(candle_boost, "RUNS", runs)
        st = candle_boost.train("XAUUSD", folds=1, sync=False, profile="cepat")
    yield {"status": st, "bars": bars, "model": runs / "XAUUSD-boost" / "model.json", "runs": runs, "store": store}
    rust_worker.stop()


@needs_rust
def test_rust_learns_the_daily_rhythm_of_the_range_and_says_so_in_each_period(trained):
    st = trained["status"]
    exam = st["exam"]
    assert exam["band_edge"] is True and exam["band_score"] < 0.95, exam["verdict"]
    assert exam["loss"] < 1.0 and exam["score"] <= 1.0
    assert all(c["gain_points"] >= 0 for c in exam["per_candle"]), "where it cannot tell, it says what no brain says"
    assert len(st["walk_forward"]) == 2 and all(p["band_score"] < 1 for p in st["walk_forward"])
    assert trained["model"].exists() and (trained["model"].parent / "log.jsonl").exists()
    assert st["trained"]["bars"] == 20_000 and st["kept"] > 0


@needs_rust
def test_the_forecast_is_twelve_candles_with_ordered_bands(trained, monkeypatch):
    monkeypatch.setattr(candle_boost, "RUNS", trained["runs"])
    bars = trained["bars"]
    out = candle_boost.predict(bars)
    assert out["size"] == "boost" and len(out["candles"]) == 12 and out["exam"]["band_edge"] is True
    guesses = np.array(out["quantiles_atr"]).reshape(36, 3)
    assert bool((np.diff(guesses, axis=-1) >= 0).all())


@needs_rust
def test_a_new_fit_replaces_the_saved_model_only_when_it_does_better(trained, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    shutil.copytree(trained["runs"], runs)
    monkeypatch.setattr(candle_boost, "RUNS", runs)
    monkeypatch.setattr(m5store, "STORE", trained["store"])
    saved = (runs / "XAUUSD-boost" / "model.json").read_bytes()
    same = candle_boost.train("XAUUSD", folds=0, sync=False, profile="cepat")    # the same fit again: not better
    assert same["last_try"]["loss"] == same["last_try"]["saved_loss"] == trained["status"]["exam"]["loss"]
    assert (runs / "XAUUSD-boost" / "model.json").read_bytes() == saved, "the saved model stays"
    assert len(same["walk_forward"]) == 2 and not (runs / "XAUUSD-boost" / "model.candidate.json").exists()
    (runs / "XAUUSD-boost" / "model.json").write_text('{"arch": 0}')           # a design that can no longer be read
    new = candle_boost.train("XAUUSD", folds=0, sync=False, profile="cepat")
    assert "last_try" not in new and new["profile"] == "cepat" and new["replaced_loss"] is None
    assert json.loads((runs / "XAUUSD-boost" / "model.json").read_text())["arch"] == 1
    log = [json.loads(line) for line in (runs / "XAUUSD-boost" / "log.jsonl").read_text().splitlines()]
    assert [row["kept"] for row in log[-2:]] == ["lama", "baru"]


@needs_rust
def test_out_of_fold_guesses_are_made_once_per_model(trained, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    shutil.copytree(trained["runs"], runs)
    monkeypatch.setattr(candle_boost, "RUNS", runs)
    monkeypatch.setattr(m5store, "STORE", trained["store"])
    bars = trained["bars"]
    oof = candle_boost.out_of_fold("XAUUSD")
    meta = json.loads(oof.with_suffix(".json").read_text())
    assert meta["bars"] == len(bars) and meta["blocks"] == 5 and meta["last_time"] == float(bars[-1, 0])
    assert meta["in_sample"]["loss"] > 0 and meta["out_of_fold"]["loss"] > 0
    made = oof.stat().st_mtime_ns
    assert candle_boost.out_of_fold("XAUUSD") == oof and oof.stat().st_mtime_ns == made, "made once per model"


