"""The ensemble: the stack's weights, muting, the rehearsal's causality, abstaining, the ledger and rollback voters."""

from __future__ import annotations

import os
import time
from types import SimpleNamespace

import numpy as np
import pytest

os.environ.setdefault("TRADING_BRAIN_SIZE", "kecil")

from addons.trading.quant import ensemble, memory, neural, rollback
from tests.test_trading_tournament import FEATURES, NAMES, synthetic

HOLD = 4
BUY = memory.PLANS.index((1, *memory.REFERENCE))
SELL = memory.PLANS.index((-1, *memory.REFERENCE))


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(memory, "FOLDER", tmp_path / "brain")
    monkeypatch.setattr(rollback, "WEIGHTS", tmp_path / "weights")
    ensemble._scores.clear()
    ensemble._waves.clear()
    neural.capacity(refresh=True)
    yield
    neural.capacity(refresh=True)


def market(n: int = 3000, seed: int = 1):
    """Voters of three kinds: one that knows the next move, one that reads it backwards, one that is noise."""
    rng = np.random.default_rng(seed)
    ret = rng.normal(0, 1, n)
    S = np.column_stack([np.clip(0.55 * np.sign(ret) + rng.normal(0, 0.55, n), -1, 1),
                         np.clip(-0.5 * np.sign(ret) + rng.normal(0, 0.6, n), -1, 1), rng.uniform(-1, 1, n)])
    ret[-HOLD:] = np.nan
    res = np.zeros((n, len(memory.PLANS)), dtype=np.float32)
    res[:, BUY] = np.where(np.nan_to_num(ret) > 0, 1.0, -1.0)       # a fair payoff: a caller with no skill earns nothing
    res[:, SELL] = np.where(np.nan_to_num(ret) < 0, 1.0, -1.0)
    return S, ret, res


def fake_dataset(n: int = 400, columns: dict[str, np.ndarray] | None = None, hold: int = HOLD):
    rng = np.random.default_rng(2)
    columns = columns or {}
    names = list(columns) or ["ret_8"]
    x = np.column_stack([columns.get(k, rng.normal(0, 1, n)) for k in names])
    close = 2000 + np.cumsum(rng.normal(0, 1, n))
    return SimpleNamespace(names=names, x=x, times=np.arange(n) * 900.0 + 1_700_000_000, close=close, atr=np.full(n, 2.0),
                           hold=hold, labelled=np.ones(n, dtype=bool), result=np.zeros((n, len(memory.PLANS))), symbol="T")


# ── the stack ────────────────────────────────────────────────────────────────
def test_the_stack_recovers_who_to_follow_who_to_read_backwards_and_mutes_noise():
    S, ret, _ = market()
    fit = ensemble.fit_rows(S, ret, len(S) - HOLD)
    assert fit is not None and fit["beta"][0] > 0.3 and fit["beta"][1] < -0.2, "follow the first, read the second backwards"
    assert fit["muted"][2] and fit["beta"][2] == 0.0, "the noise voter earned nothing and is muted"
    p = ensemble.probability(S[:200], fit)
    assert ((p > 0.5) == (ret[:200] > 0)).mean() > 0.7


def test_too_few_matured_rows_give_no_weights():
    S, ret, _ = market(200)
    assert ensemble.fit_rows(S, ret, 150) is None


def test_a_voter_with_no_history_has_no_weight_until_it_earns_one():
    S, ret, _ = market()
    silent = np.column_stack([S, np.zeros(len(S))])
    fit = ensemble.fit_rows(silent, ret, len(S) - HOLD)
    assert fit is not None and fit["beta"][3] == 0.0 and fit["muted"][3]


def test_the_rehearsal_never_uses_a_move_that_was_not_known_yet():
    S, ret, _ = market()
    first = ensemble.walk_forward(S, ret, HOLD)
    flipped = ret.copy()
    flipped[1500:] = -flipped[1500:]
    second = ensemble.walk_forward(S, flipped, HOLD)
    cut = 1500 + HOLD
    assert np.allclose(first[:cut], second[:cut], equal_nan=True), "calls before the flip cannot know about it"
    assert not np.allclose(first[cut + 400:], second[cut + 400:], equal_nan=True)


def test_the_rehearsal_makes_money_with_a_real_signal_and_stays_out_with_noise():
    S, ret, res = market()
    good = ensemble.rehearse(S, ["a", "b", "c"], ret, res, HOLD)
    assert good["ok"] and good["ensemble"]["sum_r"] > 0 and good["trusted"] and good["hit_rate"] > 0.65
    assert good["ensemble"]["sum_r"] > good["always_buy"]["sum_r"] and good["ensemble"]["sum_r"] > good["always_sell"]["sum_r"]
    trusted = [ensemble.rehearse(np.random.default_rng(seed).uniform(-1, 1, S.shape), ["a", "b", "c"], ret, res, HOLD)["trusted"]
               for seed in range(16)]
    assert sum(trusted) <= 5, f"noise passes a one-sided t of 1 about one run in six, not usually: {trusted}"
    short = ensemble.rehearse(S[:200], ["a", "b", "c"], ret[:200], res[:200], HOLD)
    assert short["ok"] is False and "terlalu sedikit" in short["reason"]


# ── the voters ───────────────────────────────────────────────────────────────
def test_rule_voters_follow_the_measurements_there_and_drop_constant_ones():
    n = 300
    rng = np.random.default_rng(3)
    ds = fake_dataset(n, {"ret_8": rng.normal(0, 1, n), "macd_hist": rng.normal(0, 1, n), "rsi14": rng.uniform(-1, 1, n),
                          "stoch14": np.zeros(n)})
    scores = ensemble.rule_scores(ds)
    assert {"momentum", "macd", "rsi_balik"} <= set(scores) and "stoch_balik" not in scores
    assert all(v.min() >= -1 and v.max() <= 1 and np.isfinite(v).all() for v in scores.values())
    assert np.corrcoef(scores["rsi_balik"], ds.x[:, ds.names.index("rsi14")])[0, 1] < -0.9, "read backwards"
    assert ensemble.rule_scores(fake_dataset(50, {"zzz": np.arange(50.0)})) == {}


def test_the_ledger_keeps_one_call_per_bar_and_places_it_on_its_row():
    t0 = 1_700_000_000
    assert ensemble.record("T", "M15", t0, {"brain": 0.4, "trend": 0.1}, 0.62, "buy")
    assert not ensemble.record("T", "M15", t0, {"brain": 0.9}, 0.7, "buy"), "the same bar is kept once"
    assert ensemble.record("T", "M15", t0 + 900, {"brain": -0.3}, 0.4, "sell")
    times = np.array([t0 - 900, t0, t0 + 900, t0 + 1800], dtype=float)
    got = ensemble.ledger_scores("T", "M15", times)
    assert list(got) == ["brain"] and got["brain"].tolist() == [0.0, 0.4, -0.3, 0.0]
    assert ensemble.ledger_scores("T", "H1", times) == {}


def test_the_brain_view_becomes_a_score_and_a_bad_view_is_no_vote():
    view = {"ok": True, "best_buy": {"edge_atr": 0.5}, "best_sell": {"edge_atr": -0.2}}
    assert 0.5 < ensemble.brain_score(view) < 1
    assert ensemble.brain_score({"ok": False}) is None and ensemble.brain_score(None) is None
    assert ensemble.brain_score({"ok": True, "best_buy": {}}) is None


# ── kept rollback weights as voters ─────────────────────────────────────────
def keep_wave(ident: str, x: np.ndarray, start_time: float, end_time: float) -> None:
    xs, ys, rs = synthetic(300)
    wave = neural.prepare(xs, ys, rs, names=NAMES)
    wave.nets = [neural.Net.new(FEATURES, len(memory.PLANS) * 3, np.random.default_rng(5), (8,))]
    meta = {"saved_at": time.time(), "label": "juara", "start": 1, "sum_r": 5.0, "names": NAMES,
            "names_hash": rollback.names_hash(NAMES), "from": start_time, "to": end_time}
    folder = rollback.store_dir("T", "M15")
    folder.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(folder / f"{ident}.npz", **neural.to_arrays(wave))
    import json
    (folder / f"{ident}.json").write_text(json.dumps({**meta, "id": ident}), encoding="utf-8")


def test_a_kept_network_is_a_voter_with_honest_history_but_not_on_the_weeks_it_was_picked_for():
    n = 500
    rng = np.random.default_rng(6)
    ds = fake_dataset(n)
    ds.names, ds.x = NAMES, rng.normal(0, 1, (n, FEATURES))
    t = ds.times
    keep_wave("100-juara-200", ds.x, float(t[200]), float(t[260]))
    columns, infos = ensemble.rollback_scores(ds, "T", "M15")
    (name, col), = columns.items()
    assert name == "rb_100-juara-200" and infos[0]["label"].startswith("Bobot uji mundur")
    assert (col[:200] == 0).all(), "nothing before its date: it was trained on those rows"
    assert (col[200:260 + HOLD] == 0).all(), "its own weeks are left out: it was picked for them"
    assert np.abs(col[260 + HOLD + 1:]).sum() > 0 and np.abs(col).max() <= 1
    assert ensemble.rollback_last(ds, "T", "M15")[name] == pytest.approx(col[-1], abs=1e-4)


def test_weights_for_other_measurements_are_not_voters():
    ds = fake_dataset(300)
    ds.names, ds.x = [f"g{i}" for i in range(FEATURES)], np.random.default_rng(1).normal(0, 1, (300, FEATURES))
    keep_wave("1-juara-1", ds.x, 0.0, 1.0)
    assert ensemble.rollback_scores(ds, "T", "M15") == ({}, [])


# ── refresh and view ─────────────────────────────────────────────────────────
def informative_dataset(n: int = 2400):
    rng = np.random.default_rng(4)
    move = rng.normal(0, 1, n)
    atr = np.full(n, 1.0)
    close = np.concatenate([[1000.0], 1000.0 + np.cumsum(move)])[:n]
    fwd = np.full(n, np.nan)
    fwd[:n - HOLD] = (close[HOLD:] - close[:n - HOLD])
    cols = {"ret_8": np.nan_to_num(fwd) * 1.0 + rng.normal(0, 0.8, n), "macd_hist": rng.normal(0, 1, n),
            "rsi14": rng.uniform(-1, 1, n)}
    ds = fake_dataset(n, cols)
    ds.close, ds.atr = close, atr
    ds.result = np.zeros((n, len(memory.PLANS)), dtype=np.float32)
    up = np.nan_to_num(fwd) > 0
    ds.result[:, BUY] = np.where(up, 1.0, -1.0)
    ds.result[:, SELL] = np.where(~up, 1.0, -1.0)
    return ds


def test_refresh_fits_the_weights_and_the_view_calls_the_last_bar_voter_by_voter():
    ds = informative_dataset()
    state = ensemble.refresh(ds, "T", "M15")
    assert state["ok"] and state["rows"] > 1000 and state["rehearsal"]["ok"]
    by_name = {v["name"]: v for v in state["voters"]}
    assert by_name["momentum"]["weight"] > 0 and not by_name["momentum"]["muted"]
    assert ensemble.load_state("T", "M15")["fitted_at"] == state["fitted_at"]
    out = ensemble.view(ds, "T", "M15", keep=False)
    assert out["ok"] and 0 < out["p_up"] < 1 and out["voters"][0]["name"] in by_name
    assert abs(out["voters"][0]["push"]) >= abs(out["voters"][-1]["push"])
    assert out["rehearsal"]["trusted"] is True


def test_the_ensemble_stays_out_when_it_has_no_weights_too_few_voters_or_a_neutral_call_or_a_losing_rehearsal():
    ds = informative_dataset()
    none = ensemble.view(ds, "T", "M15", keep=False)
    assert none["ok"] is False and none["abstain"] and "Segarkan" in none["reason"]
    state = ensemble.refresh(ds, "T", "M15")
    one = {**state, "beta": [state["beta"][0]] + [0.0] * (len(state["beta"]) - 1)}
    assert "suara aktif" in ensemble.view(ds, "T", "M15", state=one, keep=False)["reason"]
    losing = {**state, "rehearsal": {**state["rehearsal"], "trusted": False}}
    reason = ensemble.view(ds, "T", "M15", state=losing, keep=False)
    assert reason["abstain"] and (reason["reason"] != "") and reason["side"] is None
    empty = SimpleNamespace(**{**vars(ds), "times": np.array([]), "x": ds.x[:0]})
    assert ensemble.view(empty, "T", "M15", state=state, keep=False)["abstain"]


def test_a_dataset_with_too_few_rows_says_so():
    ds = fake_dataset(150, {"ret_8": np.random.default_rng(1).normal(0, 1, 150)})
    out = ensemble.refresh(ds, "T", "M15")
    assert out["ok"] is False and "ensemble butuh" in out["reason"]
    assert ensemble.stale(None) and ensemble.stale(out)


def test_old_weights_are_stale_and_so_are_weights_far_behind_the_memory():
    ds = informative_dataset()
    state = ensemble.refresh(ds, "T", "M15")
    assert not ensemble.stale(state, ds)
    assert ensemble.stale({**state, "fitted_at": time.time() - 2 * ensemble.STALE_S}, ds)
    assert ensemble.stale({**state, "last_time": float(ds.times[-1]) - 7 * 3600}, ds)
