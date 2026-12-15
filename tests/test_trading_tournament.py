"""The tournament: candidates, halving, the group margin, the worker pool and the refit."""

from __future__ import annotations

import os

import numpy as np
import pytest

os.environ.setdefault("TRADING_BRAIN_SIZE", "kecil")     # small networks: the tests check the logic, not the machine's size

from addons.trading.quant import neural, tournament
from addons.trading.quant.memory import PLANS, SL, TIMEOUT, TP

FEATURES = 10
NAMES = [f"f{i}" for i in range(FEATURES)]


def synthetic(n: int = 1400, seed: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Rows where the first two measurements decide which side pays, plus noise: a net can learn it."""
    rng = np.random.default_rng(seed)
    x = rng.standard_normal((n, FEATURES))
    signal = x[:, 0] - 0.5 * x[:, 1]
    y = np.empty((n, len(PLANS)), dtype=np.int8)
    res = np.zeros((n, len(PLANS)), dtype=np.float32)
    for p, (side, sl, tp) in enumerate(PLANS):
        score = side * signal + rng.normal(0, 1.0, n)
        y[:, p] = np.where(score > 0.8, TP, np.where(score < -0.8, SL, TIMEOUT))
        res[:, p] = np.where(y[:, p] == TP, tp, np.where(y[:, p] == SL, -sl, rng.normal(0, 0.2, n)))
    return x, y, res


def variants() -> list[tuple[tuple[str, ...], np.ndarray]]:
    plain = np.zeros(FEATURES, dtype=bool)
    plain[6:] = True                       # the plain set leaves the last four columns out
    return [(("makro",), plain), ((), np.zeros(FEATURES, dtype=bool))]


@pytest.fixture(autouse=True)
def small_machine():
    neural.capacity(refresh=True)
    yield
    neural.capacity(refresh=True)


def test_candidates_start_with_the_two_classic_settings_and_are_the_same_for_a_seed():
    a = tournament.sample_specs(10, 20_000, variants=2, seed=5)
    b = tournament.sample_specs(10, 20_000, variants=2, seed=5)
    assert a == b and len(a) == 10 and [s.ident for s in a] == list(range(10))
    assert a[0].variant == 0 and a[1].variant == 1
    assert (a[0].lr, a[0].dropout, a[0].decay, a[0].batch) == (neural.LEARNING_RATE, neural.DROPOUT, neural.WEIGHT_DECAY, neural.BATCH)
    assert a[0].hidden == neural.hidden_for(20_000)
    assert tournament.sample_specs(10, 20_000, variants=2, seed=6) != a
    assert all(s.variant < 2 for s in a)
    assert [s.variant for s in tournament.sample_specs(4, 500, variants=1, seed=1)] == [0, 0, 0, 0]


def test_hidden_options_include_the_default_and_smaller_sizes_without_repeats():
    options = tournament.hidden_options(20_000)
    assert options[0] == neural.hidden_for(20_000)
    assert len(options) == len(set(options)) and all(min(o) >= 16 for o in options)
    assert any(sum(o) < sum(options[0]) for o in options[1:])


def test_pool_runs_jobs_in_order_and_reports_a_job_that_raised():
    def twice(job: int) -> int:
        if job == 3:
            raise ValueError("bad job")
        return job * 2

    with tournament.Pool(0) as pool:
        out = pool.map(twice, [1, 2, 3, 4])
    assert out[:2] == [2, 4] and out[3] == 8
    assert "ValueError" in out[2]["error"] and "bad job" in out[2]["error"]


def test_the_tournament_drops_the_weak_keeps_the_best_and_the_exam_confirms_it_learned():
    x, y, res = synthetic()
    train, val, test = slice(0, 900), slice(920, 1150), slice(1170, 1400)
    out = tournament.run(x, y, res, train, val, names=NAMES, variants=variants(), members=2, workers=0, candidates=8,
                         rungs=(2, 4), seed=3)
    wave = out["graded"]
    assert len(wave.nets) == 2 and out["candidates"] == 8 and out["dropped"] >= 4
    assert sum(1 for b in out["board"] if b["status"] == "juara") == 1
    assert out["board"][0]["status"] == "juara" or out["board"][0]["status"] == "lolos sampai akhir"
    assert any(any("val_loss" in r for r in b["rungs"]) for b in out["board"])
    assert out["cpu_seconds"] > 0 and out["epochs"] >= 10
    exam = neural.exam(wave, x[test], y[test], res[test], res[train])
    assert exam["skill"] > 0, "the champion predicts rows it never saw better than the base rates"
    assert wave.mask is not None and wave.mask.shape == (FEATURES,)


def test_a_richer_set_must_beat_the_plain_one_by_the_margin(monkeypatch):
    def scripted(gain: float):
        def fake(job):
            spec = job["spec"]
            rng = np.random.default_rng(spec["ident"])
            net = neural.Net.new(FEATURES, len(PLANS) * 3, rng, tuple(spec["hidden"]))
            loss = 0.90 - (gain if spec["variant"] == 1 else 0.0) + 0.001 * spec["ident"] * (1 if spec["ident"] > 1 else 0)
            out = {"ident": spec["ident"], "val_loss": loss, "epochs": 12, "seconds": 0.01}
            if job.get("weights"):
                out["layers"] = list(zip(net.weights, net.biases, strict=True))
            return out

        return fake

    x, y, res = synthetic(600)
    args = dict(names=NAMES, variants=variants(), members=1, workers=0, candidates=6, rungs=(2, 3), seed=1)
    monkeypatch.setattr(tournament, "run_job", scripted(0.001))              # richer set wins by less than the margin
    small = tournament.run(x, y, res, slice(0, 400), slice(420, 560), **args)
    assert small["left_out"] == ("makro",) and small["champion"]["variant"] == 0
    monkeypatch.setattr(tournament, "run_job", scripted(0.02))               # ... and by a lot
    big = tournament.run(x, y, res, slice(0, 400), slice(420, 560), **args)
    assert big["left_out"] == () and big["champion"]["variant"] == 1


def test_the_best_plain_candidate_survives_every_rung_so_the_comparison_always_exists(monkeypatch):
    def fake(job):
        spec = job["spec"]
        net = neural.Net.new(FEATURES, len(PLANS) * 3, np.random.default_rng(1), tuple(spec["hidden"]))
        out = {"ident": spec["ident"], "val_loss": 1.0 + (0.5 if spec["variant"] == 0 else 0.0) - 0.001 * spec["ident"],
               "epochs": 5, "seconds": 0.01}
        if job.get("weights"):
            out["layers"] = list(zip(net.weights, net.biases, strict=True))
        return out

    monkeypatch.setattr(tournament, "run_job", fake)
    x, y, res = synthetic(600)
    out = tournament.run(x, y, res, slice(0, 400), slice(420, 560), names=NAMES, variants=variants(), members=1, workers=0,
                         candidates=9, rungs=(1, 2, 3), seed=2)
    plain_rows = [b for b in out["board"] if b["left_out"] == ["makro"] and len(b["rungs"]) == 3]
    assert plain_rows, "a plain candidate played every rung even though the richer ones were far better"


def test_a_rung_where_nothing_trains_says_so_instead_of_picking_a_winner(monkeypatch):
    monkeypatch.setattr(tournament, "run_job", lambda job: (_ for _ in ()).throw(RuntimeError("boom")))
    x, y, res = synthetic(600)
    with pytest.raises(RuntimeError, match="tidak satu pun"):
        tournament.run(x, y, res, slice(0, 400), slice(420, 560), names=NAMES, variants=variants(), members=1, workers=0,
                       candidates=4, rungs=(1, 2))


def test_a_worker_lowers_its_own_priority_when_it_starts(monkeypatch):
    asked: list[int] = []
    monkeypatch.setattr(tournament, "lower_own_priority", asked.append)
    tournament._init_worker()
    assert asked == [19]


def test_the_data_of_a_run_in_this_process_is_not_kept_afterwards():
    x, y, res = synthetic(500)
    tournament.run(x, y, res, slice(0, 330), slice(350, 470), names=NAMES, variants=variants(), members=1, workers=0,
                   candidates=3, rungs=(1, 2), seed=5)
    assert tournament._data == {}, "the arrays of a finished run must not stay in the server process"
    spec = tournament.sample_specs(2, 500, variants=2, seed=2)[1]
    tournament.refit(x, y, res, names=NAMES, mask=np.zeros(FEATURES, dtype=bool), spec=spec, epochs=2, members=1, workers=0)
    assert tournament._data == {}


def test_worker_processes_train_side_by_side_and_leave_the_environment_as_it_was():
    x, y, res = synthetic(500)
    before = os.environ.get("OMP_NUM_THREADS")
    out = tournament.run(x, y, res, slice(0, 330), slice(350, 470), names=NAMES, variants=variants(), members=2, workers=2,
                         candidates=4, rungs=(1, 2), seed=4)
    assert os.environ.get("OMP_NUM_THREADS") == before
    assert len(out["graded"].nets) == 2 and out["workers"] == 2 and not out["notes"]
    p = out["graded"].proba_members(x[470:480])
    assert p.shape == (2, 10, len(PLANS), 3) and np.isfinite(p).all()


def test_refit_trains_the_champion_again_on_every_row():
    x, y, res = synthetic(500)
    spec = tournament.sample_specs(2, 500, variants=2, seed=2)[1]
    mask = np.zeros(FEATURES, dtype=bool)
    wave = tournament.refit(x, y, res, names=NAMES, mask=mask, spec=spec, epochs=3, members=2, workers=0)
    assert len(wave.nets) == 2 and all(n.epochs == 3 for n in wave.nets)
    assert wave.names == NAMES and wave.mean.shape == (FEATURES,)
    assert np.isfinite(wave.proba_members(x[:5])).all()
