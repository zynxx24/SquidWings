"""The fast candle model (Rust quantile trees, addons/trading/quant/candle_boost.py) and how the trading system picks
between it and the GPT sizes.

The Rust tests build the worker and train on made-up bars whose range follows the hour of the day and whose direction
is a coin toss: the band must be learnt, and the GPT's exam (Python) must read the same as the Rust exam."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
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


@pytest.fixture
def runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pytest.importorskip("torch", reason="the GPT needs torch")
    from addons.trading.quant import candle_lm

    monkeypatch.setattr(candle_boost, "RUNS", tmp_path)
    monkeypatch.setattr(candle_lm, "RUNS", tmp_path)
    monkeypatch.delenv("CANDLE_LM_SIZE", raising=False)
    candle_view._grades.clear()
    return tmp_path


def _boost(runs: Path, loss: float) -> None:
    folder = runs / "XAUUSD-boost"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "model.json").write_text("{}")
    (folder / "status.json").write_text(json.dumps({"exam": {"loss": loss, "score": 0.999, "band_score": 0.965},
                                                    "walk_forward": [], "wall_seconds": 41.0, "kept": 76}))


def _gpt(runs: Path, size: str, monkeypatch: pytest.MonkeyPatch, grades: dict[str, tuple[int | None, float]]) -> None:
    (runs / f"XAUUSD-{size}").mkdir(parents=True, exist_ok=True)
    (runs / f"XAUUSD-{size}" / "best.pt").write_bytes(b"x")
    real = candle_view._grade
    monkeypatch.setattr(candle_view, "_grade", lambda path: grades.get(path.parent.name.split("-")[1]) or real(path))


def test_the_rust_model_is_picked_unless_a_gpt_beats_it_by_more_than_its_exam_flatters_it(runs, monkeypatch):
    from addons.trading.quant import candle_lm

    assert candle_view.pick_size("XAUUSD") is None
    _boost(runs, 0.9871)
    assert candle_view.pick_size("XAUUSD") == "boost"
    grades: dict[str, tuple[int | None, float]] = {"base": (candle_lm.ARCH, 0.9871), "xl": (candle_lm.ARCH - 1, 0.5)}
    _gpt(runs, "base", monkeypatch, grades)
    _gpt(runs, "xl", monkeypatch, grades)
    assert candle_view.pick_size("XAUUSD") == "boost", "a tie goes to the Rust model"
    grades["base"] = (candle_lm.ARCH, 0.9862)
    assert candle_view.pick_size("XAUUSD") == "base", "the GPT is not chosen on the exam, so any gain there counts; " \
        "an old design (xl) is never picked, however it scored"
    monkeypatch.setenv("CANDLE_LM_SIZE", "boost")
    assert candle_view.pick_size("XAUUSD") == "boost"


def test_a_gpt_is_set_against_the_rust_model_on_its_own_windows_not_on_an_older_exam(runs):
    import torch

    from addons.trading.quant import candle_lm

    _boost(runs, 0.98715)                                  # Rust's exam, measured when the data ended earlier
    folder = runs / "XAUUSD-base"
    folder.mkdir()
    (folder / "base.json").write_text("{}")                # the run started from the Rust model in use

    def save(loss: float, start_loss: float | None, base: str = "boost") -> None:
        exam = {"loss": loss, "score": 0.999} | ({} if start_loss is None else {"start_loss": start_loss})
        torch.save({"config": {"arch": candle_lm.ARCH}, "exam": exam, "base": base}, folder / "best.pt")
        candle_view._grades.clear()

    save(0.98791, 0.98849)                                 # newer, harder windows: worse than 0.98715, better than Rust there
    assert candle_view.pick_size("XAUUSD") == "base"
    save(0.98900, 0.98849)
    assert candle_view.pick_size("XAUUSD") == "boost", "worse than Rust on the same windows"
    save(0.98849, 0.98849)
    assert candle_view.pick_size("XAUUSD") == "boost", "a tie still goes to the Rust model"
    save(0.98791, None)
    assert candle_view.pick_size("XAUUSD") == "boost", "an older checkpoint keeps the plain exam loss"
    save(0.98791, 0.98849, base="none")
    assert candle_view.pick_size("XAUUSD") == "boost", "a run from no brain was never set against Rust"
    save(0.98791, 0.98849)
    (folder / "base.json").write_text('{"another": "model"}')
    assert candle_view.pick_size("XAUUSD") == "boost", "the run started from another Rust model than the one in use"


def test_status_view_and_training_reach_the_rust_model(runs, monkeypatch):
    _boost(runs, 0.987)
    st = candle_view.training_status("XAUUSD")
    assert st["size"] == "boost" and st["has_model"] and st["band_score"] == 0.965 and st["last"]["seconds"] == 41.0
    seen: dict[str, Any] = {}

    def fake_predict(bars: np.ndarray, symbol: str = "XAUUSD") -> dict[str, Any]:
        seen["bars"] = len(bars)
        return candle_boost.package([[-0.5, 0.0, 0.5], [0.1, 0.4, 1.0], [-1.0, -0.4, -0.1]] * 12, int(bars[-1, 0]), 2000.0,
                                    0.001, {"band_edge": True}, {"size": "boost"})

    monkeypatch.setattr(candle_boost, "predict", fake_predict)
    bars = rhythm_bars(1300)
    rows = [{"t": r[0], "o": r[1], "h": r[2], "l": r[3], "c": r[4], "v": r[5]} for r in bars]
    view = candle_view.view("XAUUSD", rows)
    assert view["ok"] and view["size"] == "boost" and seen["bars"] == 1300
    assert {s["strength"] for s in view["scenarios"] if s["kind"].startswith("reversal")} == {"teruji"}
    started: dict[str, Any] = {}
    monkeypatch.setattr(candle_view, "trainer_pids", lambda: [])
    monkeypatch.setattr(candle_view, "_spawn", lambda args, size, fresh: started.update(args=args) or {"started": True, "size": size})
    assert candle_view.start_training("boost", symbol="XAUUSD")["size"] == "boost"
    assert started["args"][1:4] == ["-m", "addons.trading.quant.candle_boost", "train"]
    assert started["args"][-2:] == ["--profile", "besar"]
    candle_view.start_training("boost-cepat", symbol="XAUUSD")
    assert started["args"][-2:] == ["--profile", "cepat"]
    with pytest.raises(ValueError):
        candle_view.start_training("huge")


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
def test_the_rust_forecast_and_the_gpt_start_are_the_same_guesses(trained, monkeypatch):
    monkeypatch.setattr(candle_boost, "RUNS", trained["runs"])
    bars = trained["bars"]
    out = candle_boost.predict(bars)
    assert out["size"] == "boost" and len(out["candles"]) == 12 and out["exam"]["band_edge"] is True
    base = candle_boost.base_guesses(bars, trained["model"])
    assert base.shape == (len(bars), 36, 3) and bool((np.diff(base, axis=-1) >= 0).all())
    assert np.allclose(base[-1], np.array(out["quantiles_atr"]).reshape(36, 3), atol=1e-4)


@needs_rust
def test_the_gpt_starting_on_the_rust_model_sits_the_same_exam(trained):
    torch = pytest.importorskip("torch", reason="the GPT needs torch")
    from addons.trading.quant import candle_lm

    bars = trained["bars"]
    cfg = candle_lm.make_config("base")
    data = candle_lm.Dataset(bars, cfg, candle_boost.stats(trained["model"]), candle_boost.base_guesses(bars, trained["model"]))
    model = candle_lm.CandleGPT(cfg, data.stats)
    with torch.no_grad():
        exam = candle_lm.evaluate(model, data)
    rust = trained["status"]["exam"]
    assert exam["score"] == pytest.approx(rust["score"], abs=0.002)
    assert exam["band_score"] == pytest.approx(rust["band_score"], abs=0.005)
    assert exam["loss"] == pytest.approx(rust["loss"], abs=0.005)
    assert exam["band_edge"] == rust["band_edge"]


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
def test_out_of_fold_guesses_are_made_once_per_model_and_start_the_gpt(trained, tmp_path, monkeypatch):
    runs = tmp_path / "runs"
    shutil.copytree(trained["runs"], runs)
    monkeypatch.setattr(candle_boost, "RUNS", runs)
    monkeypatch.setattr(m5store, "STORE", trained["store"])
    bars, model = trained["bars"], runs / "XAUUSD-boost" / "model.json"
    oof = candle_boost.out_of_fold("XAUUSD")
    meta = json.loads(oof.with_suffix(".json").read_text())
    assert meta["bars"] == len(bars) and meta["blocks"] == 5 and meta["last_time"] == float(bars[-1, 0])
    assert meta["in_sample"]["loss"] > 0 and meta["out_of_fold"]["loss"] > 0
    made = oof.stat().st_mtime_ns
    assert candle_boost.out_of_fold("XAUUSD") == oof and oof.stat().st_mtime_ns == made, "made once per model"
    plain, stacked = candle_boost.base_guesses(bars, model), candle_boost.base_guesses(bars, model, oof)
    first_exam = len(bars) - max(128, int((len(bars) - candle_boost.WARMUP_BARS) * 0.10))
    assert np.array_equal(stacked[first_exam:], plain[first_exam:]), "bars the model never saw keep its own guess"
    assert not np.allclose(stacked[candle_boost.WARMUP_BARS:first_exam - 128], plain[candle_boost.WARMUP_BARS:first_exam - 128])
    assert bool((np.diff(stacked, axis=-1) >= 0).all())
    with pytest.raises(RuntimeError, match="bukan untuk bar ini"):
        candle_boost.base_guesses(bars[:-500], model, oof)


def test_a_training_run_outlives_a_restart_of_the_web_service(monkeypatch):
    import subprocess
    import sys

    args = [sys.executable, "-m", "addons.trading.quant.candle_lm", "train"]
    monkeypatch.setattr(candle_view.sys, "platform", "linux")
    monkeypatch.setattr(candle_view.shutil, "which", lambda name: "/usr/bin/systemd-run")
    monkeypatch.delenv("INVOCATION_ID", raising=False)
    assert candle_view._own_scope(args) == args, "not under systemd: started as before"
    monkeypatch.setenv("INVOCATION_ID", "abc")
    probes: list[list[str]] = []

    def run(cmd, **kw):
        probes.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(candle_view.subprocess, "run", run)
    monkeypatch.setitem(candle_view._SCOPE_WORKS, "ok", None)
    assert candle_view._own_scope(args) == ["systemd-run", "--user", "--scope", "--quiet", "--collect", *args]
    candle_view._own_scope(args)
    assert len(probes) == 1, "systemd-run is tried once per process"
    monkeypatch.setitem(candle_view._SCOPE_WORKS, "ok", None)
    monkeypatch.setattr(candle_view.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1))
    assert candle_view._own_scope(args) == args, "no user scope here: started as before, never not at all"
