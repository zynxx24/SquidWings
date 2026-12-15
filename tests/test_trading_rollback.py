"""Rollback trials: dates, the sequential replay, profit-only weight saving, the store, and the unseen exam."""

from __future__ import annotations

import os
import time

import numpy as np
import pytest

os.environ.setdefault("TRADING_BRAIN_SIZE", "kecil")

from addons.trading.quant import neural, replay, rollback, tournament
from tests.test_trading_tournament import FEATURES, NAMES, synthetic

HOLD = 4


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(rollback, "WEIGHTS", tmp_path / "weights")
    neural.capacity(refresh=True)
    yield
    neural.capacity(refresh=True)


def spec(ident: int = 0, hidden: tuple[int, ...] = (24, 12), recency: bool = False) -> tournament.Spec:
    return tournament.Spec(ident, 0, hidden, 2e-3, 0.1, 1e-3, 128, recency, 5 + ident)


# ── the replay ───────────────────────────────────────────────────────────────
def test_a_trade_blocks_the_rows_of_its_hold_and_the_total_is_what_the_plans_did():
    res = np.array([[1.0, -1.0], [0.5, 0.5], [0.5, 0.5], [2.0, -2.0], [0.0, 3.0], [9.0, 9.0]])
    take = np.array([True, True, True, True, True, False])
    out = replay.run_sequence(take, np.array([0, 0, 0, 0, 1, 0]), res, hold=3)
    assert out["trades"] == 2 and out["rows"] == [0, 3]
    assert out["sum_r"] == pytest.approx(1.0 + 2.0) and out["win_rate"] == 1.0
    none = replay.run_sequence(np.zeros(6, dtype=bool), np.zeros(6, dtype=int), res, hold=3)
    assert none["trades"] == 0 and none["sum_r"] == 0.0 and none["win_rate"] is None


def test_the_summary_counts_the_deepest_drop_of_the_running_total():
    out = replay.summarise(np.array([1.0, -2.0, -1.0, 4.0, -0.5]))
    assert out["trades"] == 5 and out["sum_r"] == pytest.approx(1.5)
    assert out["max_drawdown_r"] == pytest.approx(3.0)
    assert out["profit_factor"] == pytest.approx(5.0 / 3.5, abs=1e-3)


def test_the_move_after_a_row_is_known_only_once_its_future_has_happened():
    close = np.array([100.0, 101.0, 103.0, 102.0, 106.0])
    out = replay.forward_return(close, np.full(5, 2.0), hold=2)
    assert out[0] == pytest.approx(1.5) and out[1] == pytest.approx(0.5) and out[2] == pytest.approx(1.5)
    assert np.isnan(out[3:]).all()


# ── dates ────────────────────────────────────────────────────────────────────
def test_dates_are_spread_leave_room_to_train_and_never_reach_the_rows_after_until():
    starts = rollback.trial_starts(rows=6000, hold=16, until=5000, k=6)
    assert len(starts) == 6 and starts == sorted(starts) and len(set(starts)) == 6
    window = int(6000 * rollback.WINDOW_SHARE)
    assert starts[0] >= int(6000 * rollback.FIRST_SHARE) and starts[-1] + window + 16 <= 5000
    assert rollback.trial_starts(rows=700, hold=16, until=700, k=6) == []
    assert len(rollback.trial_starts(6000, 16, 5000, k=1)) == 1


def test_a_date_becomes_a_row_and_a_bad_date_is_refused():
    times = np.arange(0, 1000, 10.0)
    assert rollback.row_at(times, 95) == 10 and rollback.row_at(times, 100) == 10 and rollback.row_at(times, 5000) == 100
    assert rollback.parse_moment("2026-06-01") == pytest.approx(1_780_272_000, abs=86400 * 2)
    assert rollback.parse_moment("2026-06-01 14:00") - rollback.parse_moment("2026-06-01") == 14 * 3600
    assert rollback.parse_moment(123.0) == 123.0
    with pytest.raises(ValueError, match="tanggal tidak dikenal"):
        rollback.parse_moment("kemarin")


# ── trials ───────────────────────────────────────────────────────────────────
def data(n: int = 2400):
    x, y, res = synthetic(n, seed=4)
    return x, y.astype(int), res, np.arange(n) * 900.0 + 1_700_000_000


def run_many(**kw):
    x, y, res, times = data()
    args = dict(names=NAMES, mask=np.zeros(FEATURES, dtype=bool), specs={"juara": spec(0)}, hold=HOLD, until=2200, symbol="TEST",
                timeframe="M15", k=4, workers=0, epochs=12, members=2)
    args.update(kw)
    return rollback.run(x, y, res, times, **args)


def test_a_model_that_learned_the_pattern_makes_money_on_the_weeks_after_each_date_and_its_weights_are_kept():
    out = run_many()
    assert out["ok"] and len(out["starts"]) == 4 and out["chosen"] == "juara"
    summary = out["labels"]["juara"]
    assert summary["dates"] == 4 and summary["profitable"] >= 3 and summary["total_r"] > 0 and summary["passed"]
    assert summary["verdict"].startswith("lolos")
    kept = rollback.saved_weights("TEST", "M15", NAMES)
    assert 3 <= len(kept) <= rollback.KEEP_WEIGHTS and len(kept) == len(out["saved"])
    assert all(m["sum_r"] > 0 for m in kept) and kept == sorted(kept, key=lambda m: -m["sum_r"])
    wave = rollback.load_wave("TEST", "M15", kept[0]["id"])
    assert wave.names == NAMES and np.isfinite(wave.proba_members(data()[0][:3])).all()
    assert all("arrays" not in t for t in out["trials"]["juara"]), "weights are saved, not left in the report"


def test_the_windows_are_after_the_dates_and_the_training_never_sees_them():
    out = run_many()
    for t in out["trials"]["juara"]:
        assert t["from"] > data()[3][t["train_rows"] - 1], "the first traded row is later than every training row"
        assert t["train_rows"] + 2 * HOLD + t["val_rows"] <= t["start"], "a gap of one hold on each side keeps the future out"
        assert t["end"] - t["start"] == out["window"]


def test_rows_after_until_are_never_handed_to_a_trial(monkeypatch):
    seen = []
    real = rollback.run_trial

    def spy(job):
        seen.append(tournament._loaded(job["data"])["x"].shape[0])
        return real(job)

    monkeypatch.setattr(rollback, "run_trial", spy)
    run_many(until=1800, k=3)
    assert seen and set(seen) == {1800}


def test_a_trial_that_lost_throws_its_weights_away(monkeypatch):
    def losing(job):
        return {"trades": 20, "sum_r": -3.0, "avg_r": -0.15, "win_rate": 0.4, "profit_factor": 0.7, "max_drawdown_r": 5.0,
                "t_stat": -1.0, "start": job["start"], "end": job["end"], "from": 1.0, "to": 2.0, "train_rows": 1000,
                "val_rows": 150, "threshold": 0.2, "threshold_profitable": False, "temperature": 1.0, "static_plan": "x",
                "static_sum_r": 1.0, "seconds": 0.1, "profit": False}

    monkeypatch.setattr(rollback, "run_trial", losing)
    out = run_many()
    assert out["saved"] == [] and rollback.saved_weights("TEST", "M15") == []
    assert out["labels"]["juara"]["profitable"] == 0 and not out["labels"]["juara"]["passed"]
    assert out["verdict"].startswith("belum lolos")


def test_too_few_trades_are_not_a_profit(monkeypatch):
    real = rollback.run_trial
    monkeypatch.setattr(rollback, "MIN_TRADES", 10_000)
    out = run_many()
    assert out["saved"] == [] and out["labels"]["juara"]["profitable"] == 0
    assert real is not None


def test_a_failing_date_is_reported_and_does_not_stop_the_others(monkeypatch):
    real = rollback.run_trial
    calls = []

    def flaky(job):
        calls.append(job["start"])
        if len(calls) == 2:
            raise RuntimeError("boom")
        return real(job)

    monkeypatch.setattr(rollback, "run_trial", flaky)
    out = run_many()
    trials = out["trials"]["juara"]
    assert sum(1 for t in trials if "error" in t) == 1 and out["labels"]["juara"]["dates"] == 3


def test_two_settings_on_the_same_dates_and_the_better_one_is_preferred_only_by_a_clear_margin():
    def trials(values):
        return [{"start": 100 * i, "sum_r": v} for i, v in enumerate(values)]

    close = {"juara": trials([1, 2, 1, 2, 1]), "dasar": trials([1.1, 2.0, 0.9, 2.1, 1.0])}
    assert rollback.prefer(close) == "juara", "a tiny, noisy edge does not replace the champion"
    clear = {"juara": trials([1, 2, 1, 2, 1]), "dasar": trials([3, 4, 3.2, 4.1, 3.1])}
    assert rollback.prefer(clear) == "dasar"
    worse = {"juara": trials([3, 4, 3.2, 4.1, 3.1]), "dasar": trials([1, 2, 1, 2, 1])}
    assert rollback.prefer(worse) == "juara"
    assert rollback.prefer({"juara": trials([1, 2])}) == "juara"


def test_settings_compared_on_identical_dates_each_get_every_date():
    out = run_many(specs={"juara": spec(0), "dasar": spec(1, hidden=(16, 8))}, k=3)
    assert set(out["trials"]) == {"juara", "dasar"}
    assert [t["start"] for t in out["trials"]["juara"]] == [t["start"] for t in out["trials"]["dasar"]] == out["starts"]
    assert out["chosen"] in ("juara", "dasar")


def test_too_few_rows_say_so_instead_of_pretending():
    x, y, res, times = data(500)
    out = rollback.run(x, y, res, times, names=NAMES, mask=np.zeros(FEATURES, dtype=bool), specs={"juara": spec()}, hold=HOLD,
                       until=500, k=4, workers=0)
    assert out["ok"] is False and "terlalu sedikit baris" in out["reason"]


# ── the store ────────────────────────────────────────────────────────────────
def put(ident: int, sum_r: float, names=NAMES, age_days: float = 0.0):
    wave = neural.prepare(*synthetic(300)[0:1], synthetic(300)[1], synthetic(300)[2], names=names)
    wave.nets = [neural.Net.new(FEATURES, len(neural.PLANS) * 3, np.random.default_rng(ident), (8,))]
    meta = {"saved_at": time.time() - age_days * 86400, "label": "juara", "start": ident, "sum_r": sum_r, "names": names,
            "names_hash": rollback.names_hash(names)}
    return rollback.save_weights("S", "M15", neural.to_arrays(wave), meta)


def test_only_the_most_profitable_recent_compatible_weights_are_kept():
    ids = [put(i, float(i)) for i in range(1, 12)]
    old = put(50, 99.0, age_days=rollback.MAX_AGE_DAYS + 5)
    other = put(51, 98.0, names=[f"g{i}" for i in range(FEATURES)])
    gone = rollback.prune("S", "M15", NAMES)
    kept = {m["id"] for m in rollback.saved_weights("S", "M15")}
    assert len(kept) == rollback.KEEP_WEIGHTS and old in gone and other in gone
    assert kept == set(ids[-rollback.KEEP_WEIGHTS:]), "the lowest totals went"
    assert not list(rollback.store_dir("S", "M15").glob(f"{old}.*"))
    assert [m["sum_r"] for m in rollback.saved_weights("S", "M15", NAMES)] == sorted(
        [m["sum_r"] for m in rollback.saved_weights("S", "M15", NAMES)], reverse=True)


# ── the brain runs the rehearsal after it is saved ──────────────────────────
def test_the_brain_rehearses_after_it_is_saved_and_never_shows_the_exam_rows(tmp_path, monkeypatch):
    from addons.trading.quant import brain as brain_mod
    from tests.test_brain import london_drift

    monkeypatch.setenv("TRADING_ROLLBACK", "on")
    monkeypatch.setenv("TRADING_TRAIN_WORKERS", "0")
    seen: dict = {}

    def fake(ds, mask, specs, **kw):
        seen.update(labels=sorted(specs), until=kw["until_row"], masks=sorted(kw["masks"]), rows=int(ds.labelled.sum()))
        return {"ok": True, "chosen": "juara", "starts": [100, 200], "window": 40, "saved": ["a"], "verdict": "lolos: contoh",
                "labels": {"juara": {"passed": True}}, "trials": {"juara": [{"start": 100, "sum_r": 1.0, "profit": True,
                                                                           "arrays": {"never": "kept"}}]}, "seconds": 0.1}

    monkeypatch.setattr(rollback, "evaluate", fake)
    base = london_drift()
    b = brain_mod.Brain("SYNTH", "M15", folder=tmp_path)
    b.train(base=base, now=base[-1]["t"] + 300, spread=0.2, members=2)
    meta = b._meta
    assert b.state == "ready" and meta["engine"] == "tournament" and meta["tournament"]["champion"]
    assert meta["rollback"]["ok"] and meta["rollback"]["saved"] == ["a"]
    assert "arrays" not in str(meta["rollback"]["trials"]), "no weights in the status"
    assert seen["until"] == int(seen["rows"] * 0.85) and seen["masks"] == seen["labels"] and "juara" in seen["labels"]
    assert (tmp_path / "SYNTH-M15.json").exists() and b.ready


def test_a_failed_rehearsal_is_reported_and_the_brain_stays_usable(tmp_path, monkeypatch):
    from addons.trading.quant import brain as brain_mod
    from tests.test_brain import london_drift

    monkeypatch.setenv("TRADING_ROLLBACK", "on")
    monkeypatch.setenv("TRADING_TRAIN_WORKERS", "0")
    monkeypatch.setattr(rollback, "evaluate", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom")))
    base = london_drift()
    b = brain_mod.Brain("SYNTH", "M15", folder=tmp_path)
    b.train(base=base, now=base[-1]["t"] + 300, spread=0.2, members=2)
    assert b.state == "ready" and b.ready
    assert b._meta["rollback"]["ok"] is False and "boom" in b._meta["rollback"]["reason"]


def test_the_classic_engine_still_trains_and_says_which_engine_it_used(tmp_path, monkeypatch):
    from addons.trading.quant import brain as brain_mod
    from tests.test_brain import london_drift

    monkeypatch.setenv("TRADING_BRAIN_ENGINE", "classic")
    assert brain_mod.default_engine() == "classic"
    base = london_drift(days=30)
    b = brain_mod.Brain("SYNTH", "M15", folder=tmp_path)
    b.train(base=base, now=base[-1]["t"] + 300, spread=0.2, members=2)
    assert b.state == "ready" and b._meta["engine"] == "classic" and b._meta["tournament"] is None and "rollback" not in b._meta
    monkeypatch.delenv("TRADING_BRAIN_ENGINE")
    assert brain_mod.default_engine() == "tournament"
