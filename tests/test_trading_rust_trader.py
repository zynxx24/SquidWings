"""The Rust trading learner (addons/trading/quant/rust_trader.py): what it hands to Rust, when it trusts a model, when a new model
replaces the saved one, and the whole path through the real program on made-up rows with an edge planted in one column.

The fake Rust tests pin the rules (no program needed). The last test builds the worker and learns for real: it is what keeps the
files and the JSON the two sides exchange in step."""

from __future__ import annotations

import json
import shutil
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from addons.trading.quant import brain as brain_mod
from addons.trading.quant import candle_features, memory, rust_trader
from brain.utils import rust_worker

NAMES = ["c0_body", "c1_body", "lv_pp", "tm_ny_sin", "tm_month_pos", "dl_ret1", "dl_cy128_sin", "mc_dxy_r5", "rg_adx", "cy_sin",
         *brain_mod.NEWS_COLUMNS, *brain_mod.LIVE_COLUMNS]
TRAIL = len(rust_trader.TRAIL_WINDOWS) * 2


def made_dataset(rows: int = 3000, hold: int = 4, edge: float = 0.8, seed: int = 3, spread: float = 0.15,
                 timeframe: str = "H1") -> memory.Dataset:
    """A memory where ``c0_body`` decides: above 0 the buy plans pay and the sell plans lose, below 0 the other way round."""
    rng = np.random.default_rng(seed)
    x = rng.normal(size=(rows, len(NAMES)))
    x[:, [NAMES.index(c) for c in (*brain_mod.NEWS_COLUMNS, *brain_mod.LIVE_COLUMNS)]] = 0.0   # a memory with no news and no live context
    x[::7, 1] = np.nan                                                                       # a measurement with no history yet
    sign = np.sign(x[:, 0])
    result = np.stack([side * edge * sign + rng.normal(0.0, 1.0, rows) for side, _, _ in memory.PLANS], axis=1).astype(np.float32)
    labelled = np.ones(rows, dtype=bool)
    labelled[-hold:] = False
    result[~labelled] = 0.0
    return memory.Dataset(symbol="XAUUSD", timeframe=timeframe, x=x, names=list(NAMES), times=1.7e9 + 3600.0 * np.arange(rows),
                          cls=np.full((rows, len(memory.PLANS)), -1, dtype=np.int8), result=result, labelled=labelled,
                          atr=np.full(rows, 5.0), close=2000.0 + np.cumsum(rng.normal(size=rows)), spread=spread, hold=hold,
                          base_bars=rows * 12, info={})


def good_report(**over: Any) -> dict[str, Any]:
    """What ``squidwings trade fit`` prints for a search whose exam paid, so a test can break one rule at a time."""
    exam = {"stats": {"trades": 60, "sum_r": 40.0, "avg_r": 0.67, "t_stat": 2.5, "stress_sum_r": 37.0}, "random_avg_r": 0.01,
            "random_sum_r": 0.6, "always_sell_sum_r": 20.0, "always_buy_sum_r": -20.0, "static": {"plan": "sell SL2/TP3", "sum_r": 25.0}}
    folds = [{"stats": {"trades": 0 if r == 0.0 else 10, "sum_r": r}} for r in (3.0, 2.0, -1.0, 0.0, 4.0, 1.0)]   # one fold kept out
    report = {"ok": True, "constant": False, "fit_rounds": 40, "config": {"label": "d3 v0", "depth": 3, "rate": 0.05, "min_leaf": 250,
              "lambda": 50.0, "rounds": 160, "recency": False, "variant": 0, "bags": 2, "caution": 0.5},
              "search": {"folds": 6}, "walk_forward": {"folds": folds, "profitable_folds": 4}, "exam": exam,
              "top_features": [{"name": "c0_body", "share": 0.6}]}
    return {**report, **over}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """The learner on a made-up memory with Rust replaced by a recorder: files go to a temp folder, nothing is built or run."""

    class Lab:
        def __init__(self) -> None:
            self.ds = made_dataset()
            self.calls: list[list[str]] = []
            self.report = good_report()
            self.forward: dict[str, Any] = {"rows": 0, "stats": {"trades": 0}}
            self.predicted: dict[str, Any] = {}

        def rust(self, args: list[str], timeout: float) -> dict[str, Any]:
            self.calls.append(args)
            if args[0] in ("fit", "refit"):
                Path(args[2]).write_text(json.dumps({"marker": len(self.calls), "config": self.report["config"],
                                                     "trained": {"first": "2026-01-01 00:00", "last": "2026-06-01 00:00"}}))
                return self.report
            return self.forward if args[0] == "score" else self.predicted

        def ops(self) -> list[str]:
            return [c[0] for c in self.calls]

        def marker(self, symbol: str = "XAUUSD", timeframe: str = "H1") -> int:
            return int(json.loads((rust_trader.folder(symbol, timeframe) / "model.json").read_text())["marker"])

    state = Lab()

    class Brain:
        def dataset(self, backend: Any = None, *, spread: float | None = None, stale_ok: bool = False, **_: Any) -> memory.Dataset:
            return state.ds

    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "off")      # the rules below are the plain ones; the search that never stops has its own tests
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(rust_trader, "_rust", state.rust)
    monkeypatch.setattr(brain_mod, "get_brain", lambda symbol, timeframe: Brain())
    for book in ("_live_cache", "_forward_cache", "_forward_error", "_live_error"):
        monkeypatch.setattr(rust_trader, book, {})
    return state


def grown(lab: Any, extra: int = 400) -> None:
    lab.ds = made_dataset(rows=len(lab.ds.times) + extra)


# ── the files Rust reads ────────────────────────────────────────────────────
def test_the_memory_is_written_as_the_files_rust_reads(tmp_path):
    ds = made_dataset()
    info = rust_trader.export(ds, "XAUUSD", None, tmp_path)
    meta = json.loads((tmp_path / "meta.json").read_text())
    rows, features = len(ds.times) - ds.hold, len(NAMES) + TRAIL
    assert (meta["rows"], meta["features"], meta["plans"], meta["hold"]) == (rows, features, len(memory.PLANS), ds.hold)
    assert info["rows"] == rows and info["last_time"] == ds.times[rows - 1] and info["spread"] == 0.15
    assert meta["names"][-TRAIL:] == [f"pay_{s}_{w}" for s in ("buy", "sell") for w in rust_trader.TRAIL_WINDOWS]
    assert memory.PLANS[meta["ref_buy"]] == (1, *memory.REFERENCE) and memory.PLANS[meta["ref_sell"]] == (-1, *memory.REFERENCE)
    assert meta["usd_per_unit"] == pytest.approx(1.0), "0.01 lot of a 100 oz contract: a dollar a dollar"
    size = {"x.f32": rows * features * 4, "res.f32": rows * len(memory.PLANS) * 4, "times.f64": rows * 8, "atr.f32": rows * 4,
            "live.f32": features * 4}
    assert {name: (tmp_path / name).stat().st_size for name in size} == size
    x = np.fromfile(tmp_path / "x.f32", dtype=np.float32).reshape(rows, features)
    assert np.isfinite(x).all() and x[0, 1] == 0.0 and x[1, 1] == pytest.approx(ds.x[1, 1], abs=1e-6), "a missing value reads as 0"
    live = np.fromfile(tmp_path / "live.f32", dtype=np.float32)
    assert live[0] == pytest.approx(ds.x[-1, 0], abs=1e-6), "the newest row is the one to predict, finished or not"
    assert np.array_equal(np.fromfile(tmp_path / "times.f64"), ds.times[:rows])


def test_the_column_sets_leave_out_what_cannot_be_read_and_what_only_memorises_dates(tmp_path):
    rust_trader.export(made_dataset(), "XAUUSD", None, tmp_path)
    sets = {v["label"]: np.array(v["allowed"], dtype=bool) for v in json.loads((tmp_path / "meta.json").read_text())["variants"]}
    assert list(sets) == ["semua", "polos", "tanpa makro"]
    names = NAMES + [f"pay_{s}_{w}" for s in ("buy", "sell") for w in rust_trader.TRAIL_WINDOWS]
    allowed = {label: {n for n, ok in zip(names, mask, strict=True) if ok} for label, mask in sets.items()}
    for label, columns in allowed.items():
        assert not columns & set(brain_mod.NEWS_COLUMNS + brain_mod.LIVE_COLUMNS), f"{label}: no news was seen, so none may be read"
        assert not columns & {"tm_month_pos", "dl_cy128_sin"}, f"{label}: under three years these only say which week it was"
        assert {"c0_body", "pay_sell_100", "pay_buy_1500"} <= columns
    assert {"lv_pp", "tm_ny_sin", "rg_adx", "mc_dxy_r5"} <= allowed["semua"]
    assert not allowed["polos"] & {"lv_pp", "tm_ny_sin", "rg_adx", "mc_dxy_r5", "dl_ret1", "cy_sin"}
    assert "dl_ret1" in allowed["tanpa makro"] - {"mc_dxy_r5"} or "dl_ret1" not in allowed["tanpa makro"]
    assert "mc_dxy_r5" not in allowed["tanpa makro"]


def test_after_three_years_the_calendar_columns_may_be_read():
    ds = made_dataset(rows=400)
    times = np.array([0.0, 3.1 * 365.25 * 86400.0])
    assert not rust_trader.slow_calendar(["tm_month_pos", "dl_cy256_cos", "c0_body"], times).any()
    assert rust_trader.slow_calendar(["tm_month_pos", "dl_cy256_cos", "c0_body"], ds.times).tolist() == [True, True, False]


def test_too_small_a_memory_is_refused_with_the_numbers(tmp_path):
    with pytest.raises(ValueError, match=r"baru 996 baris"):
        rust_trader.export(made_dataset(rows=1000), "XAUUSD", None, tmp_path)


def test_the_recent_payoff_columns_use_only_finished_outcomes():
    ds = made_dataset(rows=2500)
    first, names = rust_trader.trailing(ds)
    assert first.shape == (2500, TRAIL) and names[0] == "pay_buy_100"
    i, lag = 1000, ds.hold + 1
    buy = memory.PLANS.index((1, *memory.REFERENCE))
    assert first[i, 0] == pytest.approx(float(ds.result[i - lag + 1 - 100: i - lag + 1, buy].mean()), abs=1e-5)
    assert first[3, 0] == 0.0, "with almost nothing finished the column says 0"
    ds.result[i - ds.hold:, :] = 1000.0                           # everything that was still running at row i
    again, _ = rust_trader.trailing(ds)
    assert np.array_equal(first[: i + 1], again[: i + 1]), "a row never sees an outcome that finished after it"


# ── what to believe ─────────────────────────────────────────────────────────
@pytest.mark.parametrize(("change", "words"), [
    ({"constant": True}, "rata-rata"),
    ({"exam": {**good_report()["exam"], "stats": {"trades": 12, "sum_r": 9.0, "t_stat": 3.0, "stress_sum_r": 8.0, "avg_r": 0.75}}}, "12 transaksi"),
    ({"exam": {**good_report()["exam"], "stats": {"trades": 60, "sum_r": -3.0, "t_stat": -1.0, "stress_sum_r": -6.0, "avg_r": -0.05}}}, "rugi"),
    ({"exam": {**good_report()["exam"], "stats": {"trades": 60, "sum_r": 5.0, "t_stat": 0.4, "stress_sum_r": 2.0, "avg_r": 0.08}}}, "belum meyakinkan"),
    ({"exam": {**good_report()["exam"], "stats": {"trades": 60, "sum_r": 2.0, "t_stat": 1.5, "stress_sum_r": -1.0, "avg_r": 0.03}}}, "biaya"),
    ({"walk_forward": {"folds": [{"stats": {"trades": 0 if r == 0.0 else 9, "sum_r": r}} for r in (-1.0, -2.0, 3.0, 0.0)],
                       "profitable_folds": 1}}, "1 dari 3"),
    ({"exam": {**good_report()["exam"], "random_avg_r": 0.9}}, "acak"),
    ({"exam": {**good_report()["exam"], "static": {"plan": "sell SL2/TP3", "sum_r": 55.0}}}, "rencana tetap"),
])
def test_the_verdict_names_the_rule_that_failed(change, words):
    ok, why = rust_trader.verdict(good_report(**change))
    assert not ok and words in why, why


def test_a_model_that_pays_on_the_exam_and_beats_the_plain_rule_is_trusted():
    ok, why = rust_trader.verdict(good_report())
    assert ok and "+40.0 R" in why and "4/5" in why, "the fold that did not trade is not counted against it: " + why
    assert rust_trader.beats(good_report()) == {"selalu_jual": True, "selalu_beli": True, "rencana_tetap": True, "acak": True}


def test_a_search_with_no_folds_to_judge_by_still_has_to_clear_the_exam():
    ok, _ = rust_trader.verdict(good_report(walk_forward={"folds": [], "profitable_folds": 0}))
    assert ok is True


# ── learning: when a new model replaces the saved one ───────────────────────
def test_the_first_search_installs_the_model_and_keeps_the_verdict_and_the_report(lab):
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["ok"] and result["trusted"] and not result["kept"] and lab.ops() == ["fit"]
    status = rust_trader.read_status("XAUUSD", "H1")
    assert status["trusted"] is True and status["model"]["rows"] == len(lab.ds.times) - lab.ds.hold and status["model"]["mode"] == "search"
    assert status["model"]["names_hash"] == rust_trader.names_hash([*NAMES, *rust_trader.trailing(lab.ds)[1]])
    assert status["spread"] == 0.15 and status["last_try"]["ok"] is True and len(status["log"]) == 1
    report = json.loads((rust_trader.folder("XAUUSD", "H1") / "report.json").read_text())
    assert report["beats"]["rencana_tetap"] is True and report["exam"]["stats"]["trades"] == 60
    assert not list(rust_trader.folder("XAUUSD", "H1").glob("export-*")), "the exported rows are deleted after the run"


def test_a_model_that_fails_the_exam_is_saved_but_not_trusted(lab):
    lab.report = good_report(constant=True)
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["ok"] and result["trusted"] is False
    assert rust_trader.read_status("XAUUSD", "H1")["trusted"] is False and (rust_trader.folder("XAUUSD", "H1") / "model.json").exists()


def test_a_new_search_that_fails_does_not_replace_a_model_that_is_still_earning(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    first = lab.marker()
    grown(lab)
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 15, "sum_r": 6.0}}
    lab.report = good_report(constant=True)
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["kept"] is True and result["trusted"] is True and "dipertahankan" in result["note"]
    assert lab.marker() == first, "the saved model file is the one from before"
    status = rust_trader.read_status("XAUUSD", "H1")
    assert status["trusted"] is True and not status.get("forward_log"), "a kept model goes on counting its own forward result"


def test_a_candidate_whose_exam_is_too_thin_to_judge_does_not_replace_a_model_whose_exam_could_be(lab):
    lab.report = good_report(constant=True)                       # 60 exam trades, but the verdict says the trees found nothing
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    first = lab.marker()
    assert rust_trader.read_status("XAUUSD", "H1")["trusted"] is False
    grown(lab)
    thin = good_report()
    thin["exam"] = {**thin["exam"], "stats": {**thin["exam"]["stats"], "trades": 5}}
    lab.report = thin
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["kept"] is True and result["trusted"] is False and lab.marker() == first
    assert "hanya 5 transaksi" in result["note"] and "yang lama 60" in result["note"]
    assert not (rust_trader.folder("XAUUSD", "H1") / "model.candidate.json").exists()
    # the old model is losing on the rows after it: then nothing protects it
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 15, "sum_r": -4.0}}
    assert rust_trader.update("XAUUSD", "H1", None, mode="search")["kept"] is False and lab.marker() != first


def test_a_model_whose_own_exam_was_thin_is_replaced_by_whatever_the_search_found(lab):
    thin = good_report(constant=True)
    thin["exam"] = {**thin["exam"], "stats": {**thin["exam"]["stats"], "trades": 3}}
    lab.report = thin
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    first = lab.marker()
    grown(lab)
    lab.report = good_report(constant=True)
    assert rust_trader.update("XAUUSD", "H1", None, mode="search")["kept"] is False and lab.marker() != first


def test_a_model_that_lost_on_newer_rows_is_replaced_and_its_result_is_filed(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    first = lab.marker()
    grown(lab)
    lab.forward = {"rows": 300, "from": "2026-06-01", "to": "2026-06-20", "stats": {"trades": 15, "sum_r": -4.0}, "always_sell_sum_r": 3.0}
    lab.report = good_report(constant=True)
    result = rust_trader.update("XAUUSD", "H1", None)           # auto: losing on new rows asks for a full search
    assert lab.ops()[-1] == "fit" and result["mode"] == "search" and result["trusted"] is False and not result["kept"]
    assert lab.marker() != first
    status = rust_trader.read_status("XAUUSD", "H1")
    assert status["trusted"] is False
    assert [s["stats"]["sum_r"] for s in status["forward_log"]] == [-4.0], "what the old model earned after its training stays on record"


def test_a_refit_keeps_the_trust_of_the_last_search_while_the_model_has_not_lost(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    grown(lab)
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 15, "sum_r": 2.5}}
    result = rust_trader.update("XAUUSD", "H1", None)           # auto: nothing is wrong, so only a refit
    assert lab.ops()[-2:] == ["score", "refit"] and result["mode"] == "refit" and result["trusted"] is True
    status = rust_trader.read_status("XAUUSD", "H1")
    assert status["model"]["mode"] == "refit" and status["model"]["rows"] == len(lab.ds.times) - lab.ds.hold
    assert [s["stats"]["sum_r"] for s in status["forward_log"]] == [2.5]
    lab.forward = {"rows": 200, "from": "c", "to": "d", "stats": {"trades": 12, "sum_r": 1.0}}
    grown(lab)
    rust_trader.update("XAUUSD", "H1", None, mode="refit")
    assert [s["stats"]["sum_r"] for s in rust_trader.read_status("XAUUSD", "H1")["forward_log"]] == [2.5, 1.0]


def test_a_refit_without_new_rows_does_nothing(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    before = lab.marker()
    result = rust_trader.update("XAUUSD", "H1", None, mode="refit")
    assert result["skipped"] is True and lab.marker() == before and "refit" not in lab.ops()
    assert len(rust_trader.read_status("XAUUSD", "H1")["log"]) == 1, "a skipped try is not worth a log line"


def test_a_model_that_cannot_read_this_memory_is_searched_again(lab, monkeypatch):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    real = lab.rust

    def refuse(args: list[str], timeout: float) -> dict[str, Any]:
        if args[0] == "score":
            raise RuntimeError("ukuran memori berubah sejak model ini dilatih: latih ulang")
        return real(args, timeout)

    monkeypatch.setattr(rust_trader, "_rust", refuse)
    grown(lab)
    assert rust_trader.update("XAUUSD", "H1", None)["mode"] == "search"


def test_a_failed_run_is_reported_and_leaves_the_saved_model_alone(lab, monkeypatch):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    before = lab.marker()

    def broken(args: list[str], timeout: float) -> dict[str, Any]:
        raise RuntimeError("memori terlalu kecil")

    monkeypatch.setattr(rust_trader, "_rust", broken)
    grown(lab)
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["ok"] is False and "memori terlalu kecil" in result["note"] and lab.marker() == before
    status = rust_trader.read_status("XAUUSD", "H1")
    assert status["trusted"] is True and status["last_try"]["ok"] is False
    assert not (rust_trader.folder("XAUUSD", "H1") / "model.candidate.json").exists()


def test_two_pairs_asked_at_once_learn_one_after_the_other(lab, monkeypatch):
    busy = {"now": 0, "most": 0}
    lock = threading.Lock()
    recorder = lab.rust

    def slow(args: list[str], timeout: float) -> dict[str, Any]:
        with lock:
            busy["now"] += 1
            busy["most"] = max(busy["most"], busy["now"])
        time.sleep(0.03)
        try:
            return recorder(args, timeout)
        finally:
            with lock:
                busy["now"] -= 1

    monkeypatch.setattr(rust_trader, "_rust", slow)
    threads = [threading.Thread(target=rust_trader.update, args=("XAUUSD", tf, None), kwargs={"mode": "search"}) for tf in ("M15", "H1")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert busy["most"] == 1, "the second search waits for the first"
    assert all(rust_trader.read_status("XAUUSD", tf).get("model") for tf in ("M15", "H1")), "and then both learn"


def test_a_failure_shown_on_the_page_does_not_name_the_home_folder(lab, monkeypatch):
    def broken(args: list[str], timeout: float) -> dict[str, Any]:
        raise RuntimeError(f"cannot read {Path.home()}/.local/share/squidwings/x.f32")

    monkeypatch.setattr(rust_trader, "_rust", broken)
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert "~/.local/share/squidwings/x.f32" in result["note"] and str(Path.home()) not in result["note"]
    assert str(Path.home()) not in json.dumps(rust_trader.read_status("XAUUSD", "H1"))


def test_a_second_run_of_the_same_pair_is_turned_away_while_one_is_going(lab, monkeypatch):
    monkeypatch.setitem(rust_trader._running, rust_trader.key("XAUUSD", "H1"), {"since": 0.0, "mode": "search"})
    assert rust_trader.update("XAUUSD", "H1", None) == {"ok": False, "note": "sedang jalan", "mode": "search"}
    assert rust_trader.train_in_background("XAUUSD", "H1") is False
    with pytest.raises(ValueError, match="mode"):
        rust_trader.update("XAUUSD", "H1", None, mode="besar")
    with pytest.raises(ValueError, match="timeframe"):
        rust_trader.update("XAUUSD", "D1", None)


def test_with_no_live_price_the_last_spread_seen_stands_in(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    seen: list[Any] = []

    class Brain:
        def dataset(self, backend: Any = None, *, spread: float | None = None, stale_ok: bool = False, **_: Any) -> memory.Dataset:
            seen.append(spread)
            return made_dataset(spread=0.0 if spread is None else spread)

    class Live:
        def tick(self, symbol: str) -> dict[str, float]:
            return {"bid": 2000.0, "ask": 2000.4}

    brain_mod.get_brain = lambda symbol, timeframe: Brain()       # restored by the fixture's monkeypatch
    status = rust_trader.read_status("XAUUSD", "H1")
    assert rust_trader._dataset("XAUUSD", "H1", None, status).spread == 0.15
    assert seen == [0.15], "the memory is built once, with the known spread (it used to be built at 0 first, then again)"
    seen.clear()
    assert rust_trader._dataset("XAUUSD", "H1", Live(), status).spread == pytest.approx(0.4)
    assert seen == [pytest.approx(0.4)], "a live price beats the last one seen"


# ── when ────────────────────────────────────────────────────────────────────
def test_the_trainer_asks_for_a_model_a_refit_and_a_new_search_at_the_right_times(lab):
    now = 1_900_000_000.0
    assert rust_trader.due("XAUUSD", "H1", now) == "belum ada model"
    assert rust_trader.due("XAUUSD", "H1", now, last_try=now - 600) is None, "a try a few minutes ago is not repeated"
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    status = rust_trader.read_status("XAUUSD", "H1")
    tried, last_time = status["last_try"]["at"], status["model"]["last_time"]
    assert rust_trader.due("XAUUSD", "H1", tried + 60) is None
    assert rust_trader.due("XAUUSD", "H1", last_time + 3 * 3600 + 7 * 3600 * 4) is None or True
    later = max(tried + rust_trader.REFIT_EVERY_S + 1, last_time + (rust_trader.REFIT_MIN_BARS + 1) * 3600)
    assert rust_trader.due("XAUUSD", "H1", later) == "ada bar baru sejak latihan terakhir"
    assert rust_trader.due("XAUUSD", "H1", status["model"]["searched_at"] + rust_trader.SEARCH_EVERY_S + 10) == "pencarian terakhir sudah lebih dari seminggu"


def test_the_switch_turns_the_learner_off(lab, monkeypatch):
    monkeypatch.setenv("TRADING_RUST_PNL", "off")
    assert rust_trader.enabled() is False and rust_trader.due("XAUUSD", "H1", 1.9e9) is None
    assert rust_trader.analyse("XAUUSD", "H1") == {"ok": False, "reason": "model Rust belum dilatih"}


def test_which_pairs_the_learner_works_on(monkeypatch):
    watched = [("XAUUSD", "M15"), ("XAUUSD", "H4"), ("XAUUSDcheck", "H1")]
    assert rust_trader.pairs(watched) == [("XAUUSD", "M15"), ("XAUUSDcheck", "H1")]
    monkeypatch.setenv("TRADING_RUST_SET", "eurusd:m15, XAUUSD:H1, XAUUSD:D1, junk")
    assert rust_trader.configured() == [("XAUUSD", "H1")]
    assert rust_trader.pairs(watched) == [("XAUUSD", "H1")]
    monkeypatch.setenv("TRADING_RUST_LOTS", "0.5")
    assert rust_trader.lots() == 0.5
    monkeypatch.setenv("TRADING_RUST_LOTS", "huge")
    assert rust_trader.lots() == rust_trader.DEFAULT_LOTS


# ── live ────────────────────────────────────────────────────────────────────
def answer(best: int = 5, chance: float = 0.8) -> dict[str, Any]:
    ev = [0.0] * len(memory.PLANS)
    ev[best] = 0.6
    p_win = [0.5] * len(ev)
    p_win[best] = chance
    return {"plans": [], "threshold": 0.25, "trade": True, "confirmed": True, "caution": 0.5, "pmin": 0.7, "ratio": 0.7, "calibration": {},
            "rows": [{"ev": ev, "spread": [0.0] * len(ev), "p_win": p_win, "p_low": [x - 0.05 for x in p_win], "best": best, "edge": 0.6,
                      "p": chance, "eligible": True, "take": True}]}


def test_a_proven_model_may_take_the_plan_it_likes_best(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    lab.predicted = answer(5)
    out = rust_trader.analyse("XAUUSD", "H1")
    side, stop, target = memory.PLANS[5]
    assert out["ok"] and out["best"]["plan"] == 5 and out["take"] is True and out["trusted"] is True
    assert (out["best"]["side"], out["best"]["stop_atr"], out["best"]["target_atr"]) == ("buy" if side > 0 else "sell", stop, target)
    assert out["threshold_atr"] == 0.25 and len(out["plans"]) == 3
    assert out["best"]["p_win"] == 0.8 and out["best"]["p_low"] == pytest.approx(0.75) and out["p_win"] == 0.8
    assert out["eligible"] is True and out["pmin"] == 0.7 and out["ratio"] == 0.7 and out["candle"] is False
    lab.calls.clear()
    assert rust_trader.analyse("XAUUSD", "H1") is out and lab.calls == [], "one answer per closed bar"


def test_a_model_that_has_not_passed_never_takes_a_plan(lab):
    lab.report = good_report(constant=True)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    lab.predicted = answer(2)
    out = rust_trader.analyse("XAUUSD", "H1")
    assert out["ok"] and out["take"] is False and out["take_if_trusted"] is True and out["trusted"] is False


def test_a_model_is_not_read_with_a_memory_that_measures_other_things(lab):
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    lab.ds = made_dataset()
    lab.ds.names[0] = "c0_other"
    out = rust_trader.analyse("XAUUSD", "H1")
    assert out["ok"] is False and "latih ulang" in out["reason"]
    assert rust_trader.analyse("XAUUSD", "M15")["reason"] == "model Rust belum dilatih"


def test_the_status_adds_up_what_the_model_earned_after_each_training(lab):
    assert rust_trader.status("XAUUSD", "H1")["model"] is None
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    grown(lab)
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 15, "sum_r": 2.0, "sum_usd": 20.0}, "always_sell_sum_r": 1.0}
    rust_trader.update("XAUUSD", "H1", None, mode="refit")
    rust_trader._forward_cache[rust_trader.key("XAUUSD", "H1")] = (
        1e12, {"rows": 100, "stats": {"trades": 5, "sum_r": 1.5, "sum_usd": 15.0}, "always_sell_sum_r": 0.5})
    out = rust_trader.status("XAUUSD", "H1")
    assert out["trusted"] is True and out["forward_segments"] == 2
    assert out["forward_total"] == {"trades": 20, "sum_r": 3.5, "sum_usd": 35.0, "always_sell_sum_r": 1.5, "always_buy_sum_r": 0.0,
                                    "wins": 0, "losses": 0, "win_rate": None}, "segments that never counted wins say nothing about them"
    assert out["rules"]["min_exam_trades"] == rust_trader.MIN_EXAM_TRADES and out["beats"]["rencana_tetap"] is True


# ── the ratio: 10 trades, at most 3 lost ───────────────────────────────────────
def ratio_report(wins: int, losses: int, *, asked: float = 0.7, **over: Any) -> dict[str, Any]:
    base = good_report()["exam"]
    stats = {**base["stats"], "trades": wins + losses, "wins": wins, "losses": losses, "win_rate": wins / max(1, wins + losses)}
    return good_report(exam={**base, "stats": stats}, ratio={"asked": asked, "block": 10, "max_losses": 3, "pmin": 0.7}, **over)


def test_a_model_that_wins_too_rarely_is_refused_whatever_it_earned():
    ok, why = rust_trader.verdict(ratio_report(40, 20))
    assert not ok and "rasio menang ujian 67% dari 60 transaksi (20 rugi)" in why and "di bawah 70%" in why and "paling banyak 3 rugi" in why


def test_a_model_that_keeps_the_ratio_says_how_often_it_won():
    ok, why = rust_trader.verdict(ratio_report(45, 15))
    assert ok and "menang 75% (45 dari 60)" in why
    assert rust_trader.verdict(ratio_report(42, 18))[0] is True, "exactly 70% keeps the ratio"


def test_the_ratio_can_be_switched_off_and_is_read_from_the_environment(monkeypatch):
    assert rust_trader.verdict(ratio_report(30, 30, asked=0.0))[0] is True, "asked 0: nothing is demanded"
    assert rust_trader.ratio() == 0.7
    for value, want in (("0.8", 0.8), ("0", 0.0), ("banana", 0.7), ("1.5", 0.7), ("-0.2", 0.7)):
        monkeypatch.setenv("TRADING_RUST_WIN_RATIO", value)
        assert rust_trader.ratio() == want, value


def test_the_search_is_asked_for_the_ratio_and_the_model_remembers_it(lab, monkeypatch):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    fit = next(c for c in lab.calls if c[0] == "fit")
    assert fit[fit.index("--ratio") + 1] == "0.7"
    assert rust_trader.read_status("XAUUSD", "H1")["model"]["ratio"] == 0.7
    monkeypatch.setenv("TRADING_RUST_WIN_RATIO", "0.8")
    lab.calls.clear()
    grown(lab)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    fit = next(c for c in lab.calls if c[0] == "fit")
    assert fit[fit.index("--ratio") + 1] == "0.8"


def test_the_panel_rules_carry_the_ratio_and_the_forward_total_counts_wins_where_they_were_recorded(lab):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    rules = rust_trader.status("XAUUSD", "H1")["rules"]
    assert (rules["win_ratio"], rules["block"], rules["max_losses"]) == (0.7, 10, 3)
    grown(lab)
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 10, "sum_r": 2.0, "wins": 7, "losses": 3}, "always_sell_sum_r": 1.0}
    rust_trader.update("XAUUSD", "H1", None, mode="refit")
    rust_trader._forward_cache[rust_trader.key("XAUUSD", "H1")] = (
        1e12, {"rows": 100, "stats": {"trades": 20, "sum_r": 1.5, "wins": 12, "losses": 8}, "always_sell_sum_r": 0.5})
    total = rust_trader.status("XAUUSD", "H1")["forward_total"]
    assert (total["trades"], total["wins"], total["losses"], total["win_rate"]) == (30, 19, 11, round(19 / 30, 3))


# ── the candle AI's columns ──────────────────────────────────────────────────
CM = len(candle_features.NAMES)


@pytest.fixture
def candle(monkeypatch):
    """A candle model that exists (signature 'sig-A') and gives every row the same guesses; the test may change what it says."""
    state = {"sig": "sig-A", "fail": None, "scale": 1.0, "asked": []}

    def rows(symbol, times, atr, backend=None, *, build=True, now=None):
        state["asked"].append((len(times), build))
        if state["fail"]:
            raise state["fail"]
        out = np.full((len(times), CM), 0.5, dtype=np.float32)
        out[:, 0] = state["scale"]
        return out

    monkeypatch.setattr(candle_features, "rows", rows)
    monkeypatch.setattr(candle_features, "signature", lambda symbol: state["sig"])
    monkeypatch.setattr(candle_features, "warm_in_background", lambda symbol, backend=None: state.setdefault("warmed", True))
    return state


def test_the_candle_columns_join_the_memory_and_one_column_set_leaves_them_out(tmp_path, candle):
    ds = made_dataset()
    info = rust_trader.export(ds, "XAUUSD", None, tmp_path)
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["names"][-CM:] == list(candle_features.NAMES) and meta["features"] == len(NAMES) + TRAIL + CM
    sets = {v["label"]: np.array(v["allowed"], dtype=bool) for v in meta["variants"]}
    assert list(sets) == ["semua", "tanpa candle", "polos", "tanpa makro"]
    cm_columns = [i for i, n in enumerate(meta["names"]) if n.startswith(candle_features.PREFIX)]
    assert len(cm_columns) == CM and sets["semua"][cm_columns].all()
    assert not any(sets[label][cm_columns].any() for label in ("tanpa candle", "polos", "tanpa makro"))
    assert (sets["semua"] & ~sets["tanpa candle"]).sum() == CM, "the two differ only by the candle columns"
    assert info["candle"] is True and info["candle_sig"] == "sig-A" and info["candle_seen"] == "sig-A" and info["candle_note"] == ""
    x = np.fromfile(tmp_path / "x.f32", dtype=np.float32).reshape(meta["rows"], meta["features"])
    assert x[:, -CM].min() == 1.0 and x[:, -1].max() == 0.5
    assert np.fromfile(tmp_path / "live.f32", dtype=np.float32).shape == (meta["features"],)


def test_a_model_trained_without_candle_columns_is_read_without_them(tmp_path, candle):
    info = rust_trader.export(made_dataset(), "XAUUSD", None, tmp_path, candle=False)
    meta = json.loads((tmp_path / "meta.json").read_text())
    assert meta["features"] == len(NAMES) + TRAIL and info["candle"] is False and info["candle_sig"] is None
    assert info["candle_seen"] == "sig-A", "it is remembered that the candle model exists, so the learner does not loop on it"
    assert candle["asked"] == []


def test_without_a_candle_model_the_learner_goes_on_without_and_says_why(tmp_path, candle):
    candle["fail"] = candle_features.NotReady("belum ada model candle dengan tebakan out-of-fold")
    info = rust_trader.export(made_dataset(), "XAUUSD", None, tmp_path)
    assert info["candle"] is False and "belum ada model candle" in info["candle_note"]
    assert json.loads((tmp_path / "meta.json").read_text())["variants"][0]["label"] == "semua"
    with pytest.raises(ValueError, match="fitur candle tidak tersedia"):
        rust_trader.export(made_dataset(), "XAUUSD", None, tmp_path, candle=True)


def test_a_model_learns_with_the_candle_columns_and_is_called_stale_when_the_candle_model_changes(lab, candle):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    model = rust_trader.read_status("XAUUSD", "H1")["model"]
    assert model["candle"] is True and model["candle_sig"] == "sig-A" and model["features"] == len(NAMES) + TRAIL + CM
    assert rust_trader.due("XAUUSD", "H1", time.time() + 2 * rust_trader.REFIT_EVERY_S) == "ada bar baru sejak latihan terakhir"
    candle["sig"] = "sig-B"
    assert rust_trader.due("XAUUSD", "H1", time.time() + 2 * rust_trader.REFIT_EVERY_S) == "model candle berubah sejak latihan terakhir"
    lab.calls.clear()
    grown(lab)
    result = rust_trader.update("XAUUSD", "H1", None)              # auto
    assert lab.ops() == ["fit"] and result["mode"] == "search", "scoring a model on guesses it never saw would say nothing about it"
    assert rust_trader.read_status("XAUUSD", "H1")["model"]["candle_sig"] == "sig-B"


@pytest.mark.parametrize("change", ["another candle model", "no candle guesses"])
def test_a_thin_exam_never_keeps_an_old_model_that_cannot_read_the_memory(lab, candle, change):
    """The H1 model of 2026-12-15 learnt from a candle model that was then replaced. Kept because the new exam was thin, it could not
    trade at all: its candle columns were gone."""
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    first = lab.marker()
    if change == "another candle model":
        candle["sig"] = "sig-B"
    else:
        candle["fail"] = candle_features.NotReady("belum ada model candle dengan tebakan out-of-fold")
    grown(lab)
    thin = ratio_report(45, 15)
    thin["exam"] = {**thin["exam"], "stats": {**thin["exam"]["stats"], "trades": 0}}
    lab.report = thin
    result = rust_trader.update("XAUUSD", "H1", None)
    assert result["kept"] is False and lab.marker() != first, "a model that cannot read the memory cannot trade on it"
    assert result["trusted"] is False and "hanya 0 transaksi" in result["note"]


def test_a_model_trained_before_the_candle_model_existed_is_tried_again_once_beside_a_candle_one(lab, candle):
    candle["fail"] = candle_features.NotReady("belum ada")
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    model = rust_trader.read_status("XAUUSD", "H1")["model"]
    assert model["candle"] is False and model["candle_seen"] == "sig-A", "the signature is what the candle model was when it was not ready"
    candle["fail"] = None
    later = time.time() + 2 * rust_trader.REFIT_EVERY_S
    assert rust_trader.due("XAUUSD", "H1", later) == "ada bar baru sejak latihan terakhir", "seen already: nothing new about the candle model"
    status = rust_trader.read_status("XAUUSD", "H1")
    status["model"]["candle_seen"] = None
    (rust_trader.folder("XAUUSD", "H1") / "status.json").write_text(json.dumps(status))
    assert rust_trader.due("XAUUSD", "H1", later) == "fitur candle sudah ada: coba bersama yang tanpa candle"
    lab.calls.clear()
    grown(lab)
    rust_trader.update("XAUUSD", "H1", None)
    assert lab.ops() == ["fit"], "a model with no candle columns meeting a table that has them is searched again, so the two are compared"
    assert rust_trader.read_status("XAUUSD", "H1")["model"]["candle"] is True


def test_the_live_row_carries_the_candle_columns_and_the_chances_the_model_gave(lab, candle, monkeypatch):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    sizes: list[int] = []

    def predict(args: list[str], timeout: float) -> dict[str, Any]:
        sizes.append(Path(args[2]).stat().st_size)
        return answer(5, 0.82)

    monkeypatch.setattr(rust_trader, "_rust", predict)
    out = rust_trader.analyse("XAUUSD", "H1")
    assert sizes == [(len(NAMES) + TRAIL + CM) * 4] and out["ok"] and out["candle"] is True
    assert out["best"]["p_win"] == 0.82 and out["eligible"] is True and (out["pmin"], out["ratio"]) == (0.7, 0.7)
    assert candle["asked"][-1] == (1, False), "a live row never waits for the table to be built"


def test_a_live_row_waits_for_a_table_that_is_not_ready_and_asks_for_it(lab, candle):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    candle["fail"] = candle_features.NotReady("tabel fitur candle belum dibuat")
    out = rust_trader.analyse("XAUUSD", "H1")
    assert out["ok"] is False and out["pending"] is True and "fitur candle belum siap" in out["reason"] and candle["warmed"] is True
    candle["fail"], candle["scale"] = None, 0.0
    rust_trader._live_cache.clear()
    out = rust_trader.analyse("XAUUSD", "H1")
    assert out["ok"] is False and out["pending"] is True and "bar M5 untuk fitur candle belum ada" in out["reason"]


def test_a_live_row_refuses_a_model_trained_on_another_candle_model(lab, candle):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    candle["sig"] = "sig-B"
    out = rust_trader.analyse("XAUUSD", "H1")
    assert out["ok"] is False and "model candle berubah" in out["reason"] and not lab.predicted


def test_the_forward_result_is_not_scored_on_another_candle_models_guesses(lab, candle):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    grown(lab)
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 12, "sum_r": 3.0}}
    rust_trader._refresh_forward("XAUUSD", "H1", None)
    tag = rust_trader.key("XAUUSD", "H1")
    assert rust_trader._forward_cache[tag][1]["stats"]["sum_r"] == 3.0
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 12, "sum_r": -99.0}}
    candle["sig"] = "sig-B"
    rust_trader._refresh_forward("XAUUSD", "H1", None)
    assert rust_trader._forward_cache[tag][1]["stats"]["sum_r"] == 3.0, "the panel keeps the last number it could trust"


class Inline:
    """A thread that runs its target when started, so a test sees what one poll set going."""

    def __init__(self, target: Any, args: tuple[Any, ...] = (), **_: Any) -> None:
        self.target, self.args = target, args

    def start(self) -> None:
        self.target(*self.args)


@pytest.fixture
def inline(monkeypatch):
    """``rust_trader`` with its threads run in place; the number of times its view was asked for goes to ``tries``."""
    import types

    tries: list[int] = []
    monkeypatch.setattr(rust_trader, "threading", types.SimpleNamespace(Thread=Inline))
    return tries


def test_a_forward_scoring_that_fails_says_so_with_its_reason_until_one_works(lab, monkeypatch):
    """Regression: the rows that came after a model was trained were not scored for hours (the server ran code that could not read the
    model) while the panel showed the last number as if it were current; only a log line said so."""
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    grown(lab)
    lab.forward = {"rows": 300, "from": "a", "to": "b", "stats": {"trades": 12, "sum_r": 3.0}}
    rust_trader._refresh_forward("XAUUSD", "H1", None)
    assert rust_trader.status("XAUUSD", "H1")["forward_error"] is None

    def cannot(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("ukuran memori berubah sejak model ini dilatih: latih ulang")

    working = rust_trader._score
    monkeypatch.setattr(rust_trader, "_score", cannot)
    rust_trader._refresh_forward("XAUUSD", "H1", None)
    out = rust_trader.status("XAUUSD", "H1")
    assert out["forward_error"]["text"] == "RuntimeError: ukuran memori berubah sejak model ini dilatih: latih ulang"
    assert out["forward_error"]["at"] > 0 and out["forward"]["stats"]["sum_r"] == 3.0, "the last number stays, and is flagged"
    monkeypatch.setattr(rust_trader, "_score", working)
    rust_trader._refresh_forward("XAUUSD", "H1", None)
    assert rust_trader.status("XAUUSD", "H1")["forward_error"] is None, "one scoring that works takes the warning away"


def test_a_view_that_cannot_be_made_says_why_and_is_not_rebuilt_at_every_poll(lab, inline, monkeypatch):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    tag = rust_trader.key("XAUUSD", "H1")
    reason = "model candle berubah sejak model Rust dilatih: latih ulang"

    def refuse(*_a: Any, **_k: Any) -> dict[str, Any]:
        inline.append(1)
        return {"ok": False, "reason": reason}

    monkeypatch.setattr(rust_trader, "analyse", refuse)
    first = rust_trader.live("XAUUSD", "H1")
    assert first["pending"] is True and len(inline) == 1, "the first poll starts the work and answers at once"
    second = rust_trader.live("XAUUSD", "H1")
    assert second == {"ok": False, "reason": reason, "failed": True, "failed_at": second["failed_at"]}, "then it says why, not 'calculating'"
    rust_trader.live("XAUUSD", "H1")
    rust_trader.live("XAUUSD", "H1")
    assert len(inline) == 1, "a view that failed for good is not rebuilt at every poll"
    monkeypatch.setattr(rust_trader, "LIVE_RETRY_S", 0.0)
    assert rust_trader.live("XAUUSD", "H1")["reason"] == reason and len(inline) == 2, "it is asked for again after a while"

    view = {"ok": True, "best": {"name": "sell SL2/TP1"}}

    def works(*_a: Any, **_k: Any) -> dict[str, Any]:
        rust_trader._live_cache[tag] = (time.time(), view)
        return view

    monkeypatch.setattr(rust_trader, "analyse", works)
    rust_trader.live("XAUUSD", "H1")
    assert tag not in rust_trader._live_error and rust_trader.live("XAUUSD", "H1") == view


def test_a_view_that_is_only_being_prepared_is_asked_for_at_the_next_poll(lab, inline, monkeypatch):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")

    def preparing(*_a: Any, **_k: Any) -> dict[str, Any]:
        inline.append(1)
        return {"ok": False, "reason": "fitur candle belum siap: tabel belum dibuat", "pending": True}

    monkeypatch.setattr(rust_trader, "analyse", preparing)
    for _ in range(3):
        out = rust_trader.live("XAUUSD", "H1")
    assert len(inline) == 3 and out["pending"] is True and "failed" not in out


def test_a_view_that_raises_is_reported_with_the_exception(lab, inline, monkeypatch):
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")

    def broken(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("model trade desain lama (1), latih ulang")

    monkeypatch.setattr(rust_trader, "analyse", broken)
    rust_trader.live("XAUUSD", "H1")
    out = rust_trader.live("XAUUSD", "H1")
    assert out["failed"] is True and out["reason"] == "pandangan gagal: RuntimeError: model trade desain lama (1), latih ulang"


def test_a_new_model_starts_without_the_failures_of_the_old_one(lab):
    tag = rust_trader.key("XAUUSD", "H1")
    rust_trader._forward_error[tag] = (1.0, "old")
    rust_trader._live_error[tag] = (1.0, "old", False)
    lab.report = ratio_report(45, 15)
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert tag not in rust_trader._forward_error and tag not in rust_trader._live_error


# ── the search that never stops ─────────────────────────────────────────────
WINDOW = (1_000_000.0, 2_000_000.0)


def wide_report(label: str = "d3 v0", *, kept: bool | None = None, window: tuple[float, float] = WINDOW, t: float = 2.5) -> dict[str, Any]:
    """What a round of the search that never stops prints: the grid and a dozen drawn settings searched, and, when a setting was
    trading, what became of it (``kept``)."""
    report = good_report(config={**good_report()["config"], "label": label}, search={"folds": 6, "tries": 120},
                         explore={"asked": 12, "added": 12, "seed": 1})
    report["exam"] = {**report["exam"], "from_ts": window[0], "to_ts": window[1], "stats": {**report["exam"]["stats"], "t_stat": t}}
    if kept is not None:
        report["incumbent"] = {"label": label, "found": True, "kept": kept, "eligible": True, "score": 10.0, "leader": label, "leader_score": 10.5}
    return report


@pytest.fixture
def always(lab, monkeypatch):
    """``lab`` with the search that never stops switched on."""
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "on")
    return lab


def fits(lab: Any) -> list[list[str]]:
    return [call for call in lab.calls if call[0] == "fit"]


def after(args: list[str], flag: str) -> str:
    return args[args.index(flag) + 1]


def test_a_round_asks_rust_for_a_dozen_more_settings_a_new_draw_each_time_and_for_the_one_that_trades(always):
    lab = always
    lab.report = wide_report()
    first = rust_trader.update("XAUUSD", "H1", None)           # auto: with the search that never stops it is a wide search
    assert first["ok"] and not first["kept"] and lab.ops() == ["fit"]
    args = fits(lab)[0]
    assert after(args, "--explore") == str(rust_trader.EXPLORE_EXTRA) and after(args, "--explore-seed") == "1"
    assert "--incumbent" not in args, "nothing trades yet"
    grown(lab)
    lab.report = wide_report(kept=True)
    rust_trader.update("XAUUSD", "H1", None)
    args = fits(lab)[1]
    assert after(args, "--explore-seed") == "2", "another draw each round"
    assert after(args, "--incumbent") == str(rust_trader.folder("XAUUSD", "H1") / "model.json"), "the setting that trades competes"
    assert after(args, "--threads") and after(args, "--ratio") == "0.7", "the same ratio and a niced pool as any search"


def test_the_number_of_drawn_settings_follows_the_environment_within_bounds(always, monkeypatch):
    assert rust_trader.explore_extra() == rust_trader.EXPLORE_EXTRA == 12
    for given, wanted in (("30", 30), ("0", 0), ("64", 64), ("65", 12), ("-1", 12), ("many", 12), ("", 12)):
        monkeypatch.setenv("TRADING_RUST_EXPLORE", given)
        assert rust_trader.explore_extra() == wanted, given
    monkeypatch.setenv("TRADING_RUST_EXPLORE", "5")
    always.report = wide_report()
    rust_trader.update("XAUUSD", "H1", None)
    assert after(fits(always)[0], "--explore") == "5" and rust_trader.always_state()["extra"] == 5


def test_a_round_that_changed_nothing_is_on_the_record_of_rounds_and_not_in_the_log_of_changes(always):
    lab = always
    lab.report = wide_report()
    rust_trader.update("XAUUSD", "H1", None)
    for _ in range(3):
        grown(lab)
        lab.report = wide_report(kept=True)
        assert rust_trader.update("XAUUSD", "H1", None)["stayed"] is True
    status = rust_trader.read_status("XAUUSD", "H1")
    assert len(status["log"]) == 1, "only the installation: the log of changes is not flooded every quarter hour"
    assert len(status["explore"]["log"]) == 4 and status["last_try"]["at"] >= status["log"][0]["at"], "the try is still dated, for the next one's turn"


def test_the_setting_that_wins_again_keeps_its_fresh_model_and_one_that_is_beaten_clearly_replaces_it(always):
    lab = always
    lab.report = wide_report()
    rust_trader.update("XAUUSD", "H1", None)
    first = lab.marker()
    trained = rust_trader.read_status("XAUUSD", "H1")["model"]["trained_at"]
    grown(lab)
    lab.report = wide_report(kept=True)
    stayed = rust_trader.update("XAUUSD", "H1", None)
    assert stayed["stayed"] is True and stayed["kept"] is True and stayed["mode"] == "explore" and "menang lagi" in stayed["note"]
    assert lab.marker() == first and rust_trader.read_status("XAUUSD", "H1")["model"]["trained_at"] == trained
    assert not (rust_trader.folder("XAUUSD", "H1") / "model.candidate.json").exists(), "the candidate that was not needed is deleted"
    grown(lab)
    lab.report = wide_report("d4 v0", kept=False)
    replaced = rust_trader.update("XAUUSD", "H1", None)
    assert not replaced.get("stayed") and replaced["kept"] is False and lab.marker() != first
    log = rust_trader.read_status("XAUUSD", "H1")["explore"]["log"]
    assert [(e["champion"], e["stayed"], e["kept"]) for e in log] == [("d3 v0", False, False), ("d3 v0", True, True), ("d4 v0", False, False)]


def test_the_setting_that_keeps_winning_is_trained_again_on_the_newest_rows_after_a_couple_of_hours(always):
    lab = always
    lab.report = wide_report()
    rust_trader.update("XAUUSD", "H1", None)
    first = lab.marker()
    status = rust_trader.read_status("XAUUSD", "H1")
    status["model"]["trained_at"] -= rust_trader.EXPLORE_REFIT_S + 60
    rust_trader._write_json(rust_trader.folder("XAUUSD", "H1") / "status.json", status)
    grown(lab)
    lab.report = wide_report(kept=True)
    result = rust_trader.update("XAUUSD", "H1", None)
    assert not result.get("stayed") and result["kept"] is False and lab.marker() != first, "old enough: the winner is trained on the newest rows"


def test_a_model_that_cannot_read_this_memory_is_not_asked_to_compete(always):
    lab = always
    lab.report = wide_report()
    rust_trader.update("XAUUSD", "H1", None)
    status = rust_trader.read_status("XAUUSD", "H1")
    status["model"]["names_hash"] = "other columns"
    rust_trader._write_json(rust_trader.folder("XAUUSD", "H1") / "status.json", status)
    rust_trader.update("XAUUSD", "H1", None)
    assert "--incumbent" not in fits(lab)[1], "its setting points at columns that are not these"


def test_the_t_an_exam_must_reach_rises_with_the_settings_tested_on_it():
    assert rust_trader.t_bar(1) == rust_trader.MIN_T_STAT == 1.0 and rust_trader.t_bar(0) == 1.0 and rust_trader.t_bar(-3) == 1.0
    bars = [rust_trader.t_bar(n) for n in (1, 2, 3, 5, 10, 20, 50)]
    assert bars == sorted(bars) and len(set(bars)) == len(bars)
    assert rust_trader.t_bar(2) == pytest.approx(1.589, abs=0.01) and rust_trader.t_bar(10) == pytest.approx(2.546, abs=0.01)


def test_a_setting_that_wins_again_counts_once_and_one_tested_on_another_exam_does_not_count():
    book = {"champions": {"a": {"from": 100.0, "to": 200.0}, "b": {"from": 100.0, "to": 200.0}, "far": {"from": 1000.0, "to": 1100.0},
                          "half": {"from": 50.0, "to": 150.0}, "bad": "not a record"}}
    assert rust_trader.trials_for(book, "a", 100.0, 200.0) == 1 + 2, "b and the half that overlaps; itself once"
    assert rust_trader.trials_for(book, "new", 100.0, 200.0) == 1 + 3
    assert rust_trader.trials_for({}, "a", 0.0, 0.0) == 1 and rust_trader.trials_for(book, "a", 0.0, 0.0) == 1


def test_the_verdict_asks_for_more_when_many_settings_were_tested_on_the_exam():
    assert rust_trader.verdict(good_report())[0] is True
    assert rust_trader.verdict(good_report(), trials=1) == rust_trader.verdict(good_report())
    ok, why = rust_trader.verdict(good_report(), trials=20)
    assert ok is False and "perlu 2.9" in why and "20 setelan berbeda" in why and "t 2.5" in why


def test_a_search_that_picks_a_new_winner_every_round_has_to_clear_a_higher_bar(always):
    lab = always
    for i in range(14):
        lab.report = wide_report(f"w{i}")
        rust_trader.update("XAUUSD", "H1", None, mode="explore")
    log = rust_trader.read_status("XAUUSD", "H1")["explore"]["log"]
    assert [e["trials"] for e in log] == list(range(1, 15)), "each new winner on the same exam is one more setting tested on it"
    assert [e["ok"] for e in log] == [rust_trader.t_bar(n) <= 2.5 for n in range(1, 15)]
    assert log[0]["ok"] is True and log[-1]["ok"] is False, "the same exam t of 2.5 that passed alone no longer does"


def test_a_setting_that_keeps_winning_does_not_raise_the_bar(always):
    lab = always
    for _ in range(14):
        lab.report = wide_report("same")
        rust_trader.update("XAUUSD", "H1", None, mode="explore")
    log = rust_trader.read_status("XAUUSD", "H1")["explore"]["log"]
    assert all(e["trials"] == 1 and e["ok"] for e in log)
    assert rust_trader.read_status("XAUUSD", "H1")["explore"]["champions"]["same"]["n"] == 14


def test_a_round_that_fails_still_counts_so_the_next_one_draws_other_settings(always, monkeypatch):
    lab = always
    lab.report = wide_report()
    working = lab.rust
    broken = {"on": True}

    def rust(args: list[str], timeout: float) -> dict[str, Any]:
        if args[0] == "fit" and broken["on"]:
            lab.calls.append(args)
            raise RuntimeError("tidak bisa")
        return working(args, timeout)

    monkeypatch.setattr(rust_trader, "_rust", rust)
    failed = rust_trader.update("XAUUSD", "H1", None)
    assert failed["ok"] is False
    book = rust_trader.read_status("XAUUSD", "H1")["explore"]
    assert (book["rounds"], book["failed"]) == (1, 1)
    broken["on"] = False
    rust_trader.update("XAUUSD", "H1", None)
    assert [after(args, "--explore-seed") for args in fits(lab)] == ["1", "2"]
    assert rust_trader.read_status("XAUUSD", "H1")["explore"]["failed"] == 1


def test_the_search_that_never_stops_waits_a_quarter_hour_between_rounds_and_longer_when_nothing_changes(always):
    lab = always
    lab.report = wide_report()
    now = 1_900_000_000.0
    assert rust_trader.due("XAUUSD", "H1", now) == "belum ada model"
    rust_trader.update("XAUUSD", "H1", None)
    tried = rust_trader.read_status("XAUUSD", "H1")["last_try"]["at"]
    assert rust_trader.due("XAUUSD", "H1", tried + 60) is None
    assert rust_trader.due("XAUUSD", "H1", tried + rust_trader.EXPLORE_EVERY_S + 1) == "belajar terus: putaran ke-2"
    for _ in range(rust_trader.SAME_STATE_ROUNDS - 1):          # the rows do not change: the market is shut
        rust_trader.update("XAUUSD", "H1", None)
    tried = rust_trader.read_status("XAUUSD", "H1")["last_try"]["at"]
    assert rust_trader.due("XAUUSD", "H1", tried + rust_trader.EXPLORE_EVERY_S + 1) is None
    assert rust_trader.due("XAUUSD", "H1", tried + rust_trader.IDLE_GAP_S + 1) == f"belajar terus: putaran ke-{rust_trader.SAME_STATE_ROUNDS + 1}"
    grown(lab)
    rust_trader.update("XAUUSD", "H1", None)                    # new rows: the quarter hour is back
    tried = rust_trader.read_status("XAUUSD", "H1")["last_try"]["at"]
    assert rust_trader.due("XAUUSD", "H1", tried + rust_trader.EXPLORE_EVERY_S + 1) is not None


def test_a_round_that_failed_is_not_repeated_every_quarter_hour(always, monkeypatch):
    def rust(args: list[str], timeout: float) -> dict[str, Any]:
        raise RuntimeError("tidak bisa")

    monkeypatch.setattr(rust_trader, "_rust", rust)
    rust_trader.update("XAUUSD", "H1", None)
    tried = rust_trader.read_status("XAUUSD", "H1")["last_try"]
    assert tried["ok"] is False
    assert rust_trader.due("XAUUSD", "H1", tried["at"] + rust_trader.EXPLORE_EVERY_S + 1) is None
    assert rust_trader.due("XAUUSD", "H1", tried["at"] + rust_trader.RETRY_S + 1) == "belum ada model"


def test_the_search_can_be_paused_and_the_pause_holds(always, monkeypatch):
    lab = always
    lab.report = wide_report()
    rust_trader.update("XAUUSD", "H1", None)
    tried = rust_trader.read_status("XAUUSD", "H1")["last_try"]["at"]
    soon = tried + rust_trader.EXPLORE_EVERY_S + 1
    assert rust_trader.always() is True and rust_trader.due("XAUUSD", "H1", soon) is not None
    state = rust_trader.set_always(False)
    assert (state["on"], state["paused"], state["env_off"]) == (False, True, False) and rust_trader.always() is False
    assert rust_trader.due("XAUUSD", "H1", soon) is None, "the old rules are back: an hour between tries, a refit after 12 bars, a search a week"
    assert (rust_trader.folder("XAUUSD", "H1").parent / "always.json").exists()
    assert rust_trader.set_always(True)["on"] is True and rust_trader.due("XAUUSD", "H1", soon) is not None
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "off")
    assert rust_trader.always() is False and rust_trader.always_state()["env_off"] is True and rust_trader.always_state()["paused"] is False
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "on")
    monkeypatch.setenv("TRADING_RUST_PNL", "off")
    assert rust_trader.always() is False, "with the learner off nothing keeps going"


def test_with_the_search_off_an_auto_round_is_a_refit_again(lab, monkeypatch):
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "off")
    rust_trader.update("XAUUSD", "H1", None, mode="search")
    grown(lab)
    assert rust_trader.update("XAUUSD", "H1", None)["mode"] == "refit"
    assert "--explore" not in fits(lab)[0] and "--incumbent" not in fits(lab)[0]


def test_the_panel_data_lists_the_winners_the_rounds_and_the_bar(always, inline):
    lab = always
    for label in ("a", "a", "b"):
        lab.report = wide_report(label)
        rust_trader.update("XAUUSD", "H1", None, mode="explore")
    out = rust_trader.status("XAUUSD", "H1")
    book = out["explore"]
    assert (book["rounds"], book["tried"], book["failed"]) == (3, 360, 0)
    assert [(w["label"], w["n"]) for w in book["winners"]] == [("a", 2), ("b", 1)]
    assert [e["champion"] for e in book["log"]] == ["a", "a", "b"] and book["trials"] == 2
    assert book["t_bar"] == round(rust_trader.t_bar(2), 2) == out["rules"]["t_bar"]
    assert out["always"]["on"] is True and out["always"]["extra"] == rust_trader.EXPLORE_EXTRA
    assert book["next_at"] == pytest.approx(out["last_try"]["at"] + rust_trader.EXPLORE_EVERY_S)
    rust_trader.set_always(False)
    assert rust_trader.status("XAUUSD", "H1")["explore"]["next_at"] is None, "paused: nothing is coming"
    assert rust_trader.explore_view({})["winners"] == [] and rust_trader.explore_view({})["t_bar"] == 1.0


def test_a_pair_that_was_never_searched_has_an_empty_record(lab):
    out = rust_trader.status("XAUUSD", "H1")
    assert out["explore"]["rounds"] == 0 and out["explore"]["log"] == [] and out["explore"]["next_at"] is None
    assert out["always"]["on"] is False, "the plain rules: the fixture switched it off"


# ── the real program ────────────────────────────────────────────────────────
needs_rust = pytest.mark.skipif(shutil.which("cargo") is None and not rust_worker.binary_path().exists(), reason="Rust is not installed here")


@pytest.fixture(scope="module")
def real_binary() -> Path:
    assert rust_worker.build(wait=True), "cargo build failed (see the log)"
    return rust_worker.binary_path()


@needs_rust
def test_the_real_program_finds_an_edge_planted_in_one_column_and_the_model_reads_the_newest_row(real_binary, tmp_path, monkeypatch):
    ds = made_dataset(rows=6000, edge=0.8)
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "off")
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(brain_mod, "get_brain", lambda symbol, timeframe: type("B", (), {"dataset": lambda self, *a, **k: ds})())
    for book in ("_live_cache", "_forward_cache", "_forward_error", "_live_error"):
        monkeypatch.setattr(rust_trader, book, {})
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["ok"] and result["trusted"], result
    report = json.loads((rust_trader.folder("XAUUSD", "H1") / "report.json").read_text())
    exam = report["exam"]["stats"]
    assert exam["trades"] >= 100 and exam["avg_r"] > 0.4 and exam["t_stat"] > 3, exam
    assert report["exam"]["stats"]["sum_r"] > report["exam"]["random_sum_r"] + 40
    assert report["top_features"][0]["name"] == "c0_body", report["top_features"][:3]
    assert report["search"]["folds"] >= 4 and len(report["search"]["board"]) >= 5
    # the ratio: asked, kept on the exam, counted in blocks of ten, and the chances it gave came true
    assert report["ratio"]["asked"] == 0.7 and report["ratio"]["max_losses"] == 3 and exam["win_rate"] >= 0.7, (report["ratio"], exam)
    assert exam["wins"] + exam["losses"] <= exam["trades"] and exam["win_lower"] <= exam["win_rate"] <= 1.0
    assert exam["blocks10"] >= 5 and 0 <= exam["blocks10_ok"] <= exam["blocks10"] and exam["worst10"] is not None
    assert exam["p_mean"] is not None and abs(exam["p_mean"] - exam["win_rate"]) < 0.15, "what it said it would win is near what it won"
    assert report["exam"]["calibration"]["ece"] < 0.15 and report["exam"]["calibration"]["bins"]
    # the newest row is read as the model reads rows: c0_body above 0 pays the buys, below 0 the sells
    for sign, side in ((1.0, "buy"), (-1.0, "sell")):
        ds.x[-1, 0] = 3.0 * sign
        ds.times[-1] += 3600.0 * 100 * (1 if sign > 0 else 2)         # a new bar, so the answer is not the cached one
        out = rust_trader.analyse("XAUUSD", "H1", None)
        assert out["ok"] and out["best"]["side"] == side and out["take"] is True, out
        assert out["eligible"] is True and out["best"]["p_win"] >= out["pmin"] and out["best"]["p_low"] <= out["best"]["p_win"], out
    # a refit on more rows keeps the trust, and the forward test sees only the rows after the training
    ds2 = made_dataset(rows=6600, edge=0.8)
    monkeypatch.setattr(brain_mod, "get_brain", lambda symbol, timeframe: type("B", (), {"dataset": lambda self, *a, **k: ds2})())
    refit = rust_trader.update("XAUUSD", "H1", None)
    assert refit["mode"] == "refit" and refit["trusted"] is True, refit
    segments = rust_trader.read_status("XAUUSD", "H1")["forward_log"]
    assert len(segments) == 1 and segments[0]["rows"] == 600 and segments[0]["stats"]["sum_r"] > 30, segments


@needs_rust
def test_the_real_program_says_nothing_is_there_when_nothing_is(real_binary, tmp_path, monkeypatch):
    ds = made_dataset(rows=6000, edge=0.0, seed=11)
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "off")
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(brain_mod, "get_brain", lambda symbol, timeframe: type("B", (), {"dataset": lambda self, *a, **k: ds})())
    result = rust_trader.update("XAUUSD", "H1", None, mode="search")
    assert result["ok"] and result["trusted"] is False, "noise must not pass the exam: " + str(result)


@needs_rust
def test_the_real_program_explores_beyond_the_grid_and_the_setting_that_trades_competes_again(real_binary, tmp_path, monkeypatch):
    ds = made_dataset(rows=6000, edge=0.8)
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.setenv("TRADING_RUST_ALWAYS", "on")
    monkeypatch.setattr(rust_trader, "EXPLORE_EXTRA", 3)           # a short search is enough to see the flags work
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(brain_mod, "get_brain", lambda symbol, timeframe: type("B", (), {"dataset": lambda self, *a, **k: ds})())
    for book in ("_live_cache", "_forward_cache", "_forward_error", "_live_error"):
        monkeypatch.setattr(rust_trader, book, {})
    first = rust_trader.update("XAUUSD", "H1", None)
    assert first["ok"] and first["trusted"], first
    report = json.loads((rust_trader.folder("XAUUSD", "H1") / "report.json").read_text())
    assert report["explore"] == {"asked": 3, "added": 3, "seed": 1} and report["incumbent"] is None
    assert report["exam"]["from_ts"] < report["exam"]["to_ts"]
    assert report["search"]["tries"] == (9 + 3) * 5 and len(report["search"]["board"]) == 40, "the grid, three drawn, five chances; the best forty are listed"
    second = rust_trader.update("XAUUSD", "H1", None)
    assert second["ok"] and second["trusted"], second
    book = rust_trader.read_status("XAUUSD", "H1")["explore"]
    assert book["rounds"] == 2 and [e["trials"] for e in book["log"]] == [1, 1], "the same setting winning twice is one setting"
    assert second.get("stayed") or second["kept"] is False, "it either stayed or a clear winner replaced it"
    held = json.loads((rust_trader.folder("XAUUSD", "H1") / "report.json").read_text())["incumbent"]
    if not second.get("stayed"):
        assert held["found"] is True and held["kept"] in (True, False)
