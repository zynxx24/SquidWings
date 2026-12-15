"""The training procedure: proxy history in front of the real bars, the identical exam, the better model kept, the steps in order."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from addons.trading.quant import candle_boost, candle_view, freedata, m5store, pipeline

NAME = "XAUUSD"
BAR = 300
FIRST = 1_800_000_000
PER_BAR = 12 * 3 * 3                          # floats per bar in the out-of-fold file: 36 targets, 3 quantiles


def rows(first: int, n: int, price: float = 2000.0) -> list[tuple[int, float, float, float, float, float]]:
    return [(first + BAR * i, price + i, price + i + 1, price + i - 1, price + i + 0.5, 10.0 + i) for i in range(n)]


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """A real store of 50 bars, 100 proxy bars before it (and 5 overlapping it), and every folder in tmp."""
    monkeypatch.setattr(candle_boost, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(m5store, "STORE", tmp_path / "m5")
    monkeypatch.setattr(freedata, "ROOT", tmp_path / "free")
    monkeypatch.setattr(pipeline, "FOLDER", tmp_path / "pipeline")
    (tmp_path / "m5").mkdir()
    store = m5store.STORE / f"{NAME}.csv"
    store.write_text("".join(f"{t},{o},{h},{low},{c},{v}\n" for t, o, h, low, c, v in rows(FIRST, 50)), encoding="utf-8")
    freedata.write_bars(freedata.proxy_path(NAME), rows(FIRST - 100 * BAR, 105))
    candle_boost.run_dir(NAME).mkdir(parents=True)
    return SimpleNamespace(path=tmp_path, store=store, runs=candle_boost.run_dir(NAME))


def done(stdout: dict | str = "", code: int = 0, stderr: str = "") -> SimpleNamespace:
    return SimpleNamespace(returncode=code, stdout=stdout if isinstance(stdout, str) else json.dumps(stdout), stderr=stderr)


def fake_rust(monkeypatch, calls: list[list[str]], *, fit_loss: float = 0.98, saved_loss: float = 0.99, fit_code: int = 0):
    monkeypatch.setattr(candle_boost, "_binary", lambda: Path("rust-bin"))

    def run(args, **_kw):
        calls.append([str(a) for a in args])
        cmd = args[2]
        if cmd == "fit":
            if fit_code:
                return done(code=fit_code, stderr="boom")
            Path(args[4]).write_text("{}", encoding="utf-8")
            return done({"exam": {"loss": fit_loss, "score": 0.97, "verdict": "ok"}, "trained": {"bars": 1}, "walk_forward": [],
                         "kept": 5, "models": 10})
        if cmd == "score":
            return done({"loss": saved_loss})
        if cmd == "oof":
            n = len(Path(args[4]).read_text(encoding="utf-8").splitlines())
            np.arange(n * PER_BAR, dtype="<f4").tofile(args[5])
            return done({"bars": n, "horizon": 12})
        raise AssertionError(cmd)

    monkeypatch.setattr(candle_boost.subprocess, "run", run)


# ── proxy history in front of the real bars ──────────────────────────────────
def test_the_fit_file_puts_the_newest_older_proxy_bars_in_front_of_the_real_ones(lab):
    path, n = candle_boost.training_csv(NAME, 30, lab.path)
    times = [int(line.split(",")[0]) for line in path.read_text(encoding="utf-8").splitlines()]
    assert n == 30 and len(times) == 80 and times == sorted(times) and len(set(times)) == 80
    assert times[0] == FIRST - 30 * BAR and times[29] == FIRST - BAR and times[30] == FIRST, "only bars older than the real ones"
    assert candle_boost.training_csv(NAME, 0, lab.path) == (lab.store, 0)
    freedata.proxy_path(NAME).unlink()
    assert candle_boost.training_csv(NAME, 30, lab.path) == (lab.store, 0), "no proxy history: the real bars alone"


# ── the A/B ──────────────────────────────────────────────────────────────────
def test_a_proxy_fit_sits_the_real_exam_and_replaces_the_saved_model_when_it_does_better(lab, monkeypatch):
    calls: list[list[str]] = []
    fake_rust(monkeypatch, calls, fit_loss=0.980, saved_loss=0.990)
    (lab.runs / "model.json").write_text('{"old": true}', encoding="utf-8")
    result = candle_boost.train(NAME, 2, 0, sync=False, profile="cepat", proxy_bars=30)
    fit = next(c for c in calls if c[2] == "fit")
    assert fit[fit.index("--exam-of") + 1] == str(lab.store), "scored on the bars the real store alone is scored on"
    assert Path(fit[3]).name == "train-with-proxy.csv" and not Path(fit[3]).exists(), "the big file is deleted"
    assert result["ab"] == {"candidate_loss": 0.98, "saved_loss": 0.99, "kept": True, "proxy_bars": 30, "profile": "cepat"}
    assert json.loads((lab.runs / "model.json").read_text(encoding="utf-8")) == {}, "the new model took its place"
    assert candle_boost.status(NAME)["proxy_bars"] == 30
    assert not (lab.runs / "model.candidate.json").exists()


def test_a_worse_fit_is_thrown_away_and_the_saved_model_stays(lab, monkeypatch):
    calls: list[list[str]] = []
    fake_rust(monkeypatch, calls, fit_loss=0.995, saved_loss=0.990)
    (lab.runs / "model.json").write_text('{"old": true}', encoding="utf-8")
    (lab.runs / "status.json").write_text(json.dumps({"exam": {"loss": 0.99}, "proxy_bars": 0}), encoding="utf-8")
    result = candle_boost.train(NAME, 2, 0, sync=False, profile="cepat", proxy_bars=30)
    assert result["ab"]["kept"] is False and result["last_try"]["proxy_bars"] == 30
    assert json.loads((lab.runs / "model.json").read_text(encoding="utf-8")) == {"old": True}
    assert candle_boost.status(NAME)["proxy_bars"] == 0 and not (lab.runs / "model.candidate.json").exists()
    assert not (lab.runs / "train-with-proxy.csv").exists()


def test_a_fit_on_the_real_bars_alone_has_no_exam_flag_and_the_first_model_is_kept(lab, monkeypatch):
    calls: list[list[str]] = []
    fake_rust(monkeypatch, calls)
    result = candle_boost.train(NAME, 2, 0, sync=False, profile="cepat")
    fit = next(c for c in calls if c[2] == "fit")
    assert "--exam-of" not in fit and fit[3] == str(lab.store)
    assert result["ab"]["kept"] is True and result["ab"]["saved_loss"] is None, "no saved model to beat"
    json.dumps(result["ab"], allow_nan=False)        # the panel reads it: no Infinity


def test_a_failing_fit_is_reported_and_cleans_up(lab, monkeypatch):
    fake_rust(monkeypatch, [], fit_code=2)
    with pytest.raises(RuntimeError, match="latih Rust gagal"):
        candle_boost.train(NAME, 2, 0, sync=False, profile="cepat", proxy_bars=30)
    assert not (lab.runs / "train-with-proxy.csv").exists()


# ── out-of-fold guesses of a proxy model ─────────────────────────────────────
def test_a_proxy_models_out_of_fold_guesses_keep_only_the_real_bars_in_step_with_the_store(lab, monkeypatch):
    calls: list[list[str]] = []
    fake_rust(monkeypatch, calls)
    (lab.runs / "model.json").write_text("{}", encoding="utf-8")
    (lab.runs / "status.json").write_text(json.dumps({"proxy_bars": 30}), encoding="utf-8")
    out = candle_boost.out_of_fold(NAME)
    got = np.fromfile(out, dtype="<f4").reshape(-1, PER_BAR)
    assert got.shape == (50, PER_BAR) and got[0, 0] == 30 * PER_BAR, "the 30 proxy bars' guesses are cut off the front"
    meta = json.loads(out.with_suffix(".json").read_text(encoding="utf-8"))
    assert meta["bars"] == 50 and meta["last_time"] == FIRST + 49 * BAR and meta["proxy_bars"] == 30
    assert not list(lab.runs.glob("*.all")) and not (lab.runs / "train-with-proxy.csv").exists()
    before = len(calls)
    assert candle_boost.out_of_fold(NAME) == out and len(calls) == before, "made once per model"


def test_a_proxy_model_whose_history_is_gone_cannot_make_guesses(lab, monkeypatch):
    fake_rust(monkeypatch, [])
    (lab.runs / "model.json").write_text("{}", encoding="utf-8")
    (lab.runs / "status.json").write_text(json.dumps({"proxy_bars": 30}), encoding="utf-8")
    freedata.proxy_path(NAME).unlink()
    with pytest.raises(RuntimeError, match="riwayat proxy"):
        candle_boost.out_of_fold(NAME)


def test_the_guesses_are_ready_only_for_the_model_they_were_made_for(lab, monkeypatch):
    fake_rust(monkeypatch, [])
    assert not candle_boost.oof_ready(NAME), "no model, no guesses"
    model = lab.runs / "model.json"
    model.write_text("{}", encoding="utf-8")
    assert not candle_boost.oof_ready(NAME)
    candle_boost.out_of_fold(NAME)
    assert candle_boost.oof_ready(NAME)
    os.utime(model, ns=(model.stat().st_atime_ns, model.stat().st_mtime_ns + 1_000_000))     # a newer model was saved
    assert not candle_boost.oof_ready(NAME), "the guesses of an earlier model are not this model's"


def test_out_of_fold_of_a_real_only_model_is_the_plain_store(lab, monkeypatch):
    calls: list[list[str]] = []
    fake_rust(monkeypatch, calls)
    (lab.runs / "model.json").write_text("{}", encoding="utf-8")
    out = candle_boost.out_of_fold(NAME)
    oof = next(c for c in calls if c[2] == "oof")
    assert oof[4] == str(lab.store) and np.fromfile(out, dtype="<f4").size == 50 * PER_BAR


# ── the procedure ────────────────────────────────────────────────────────────
def recorder(order: list[str], results: dict[str, dict] | None = None):
    def make(name):
        def runner(ctx):
            order.append(name)
            return (results or {}).get(name, {"ran": name})
        return runner
    return {s: make(s) for s in pipeline.STEPS}


def test_a_run_goes_through_its_steps_in_order_and_keeps_the_state_after_each(lab):
    order: list[str] = []
    seen: list[list[str]] = []
    runners = recorder(order)
    base = runners["boost"]
    runners["boost"] = lambda ctx: (seen.append([r["status"] for r in pipeline.status()["steps"]]), base(ctx))[1]
    state = pipeline.run("cepat", runners=runners)
    assert order == ["data", "boost", "verdict"] and state["ok"] is True and state["running"] is False
    assert [s["status"] for s in state["steps"]] == ["selesai"] * 3
    assert seen == [["selesai", "jalan", "menunggu"]], "the state on disk follows the run"
    saved = pipeline.status()
    assert saved["ok"] is True and saved["steps"][0]["result"] == {"ran": "data"} and saved["steps"][0]["seconds"] >= 0


def test_the_full_preset_adds_the_proxy_a_b_the_out_of_fold_guesses_and_the_gpt(lab):
    order: list[str] = []
    state = pipeline.run("penuh", runners=recorder(order), gpt_hours=1.5, proxy_bars=150_000)
    assert order == list(pipeline.STEPS) and state["options"]["proxy_bars"] == 150_000 and state["options"]["profile"] == "besar"
    assert state["options"]["gpt_hours"] == 1.5


def test_the_first_failing_step_stops_the_run_and_says_why(lab):
    order: list[str] = []
    runners = recorder(order)
    runners["boost"] = lambda ctx: (_ for _ in ()).throw(RuntimeError("latih Rust gagal: boom"))
    state = pipeline.run("cepat", runners=runners)
    assert order == ["data"] and state["ok"] is False
    assert [s["status"] for s in state["steps"]] == ["selesai", "gagal", "menunggu"]
    assert "boost gagal" in state["error"] and "boom" in state["error"]
    assert pipeline.status()["ok"] is False


def test_a_step_that_cannot_run_is_skipped_and_not_counted_as_done(lab):
    state = pipeline.run("penuh", runners=recorder([], {"gpt": {"skipped": "torch belum terpasang"}}))
    assert [s["status"] for s in state["steps"]][3] == "dilewati" and state["ok"] is True


def test_stop_ends_the_run_before_the_next_step(lab):
    order: list[str] = []
    runners = recorder(order)
    inner = runners["data"]
    runners["data"] = lambda ctx: (pipeline.stop(), inner(ctx))[1]
    state = pipeline.run("cepat", runners=runners)
    assert order == ["data"] and [s["status"] for s in state["steps"]] == ["selesai", "dibatalkan", "menunggu"] and state["ok"] is False


def test_only_one_run_at_a_time(lab):
    gate, inside = threading.Event(), threading.Event()
    runners = recorder([])
    runners["data"] = lambda ctx: (inside.set(), gate.wait(5), {})[2]
    worker = threading.Thread(target=lambda: pipeline.run("cepat", runners=runners))
    worker.start()
    assert inside.wait(5)
    with pytest.raises(RuntimeError, match="sudah jalan"):
        pipeline.run("cepat", runners=recorder([]))
    with pytest.raises(RuntimeError, match="sudah jalan"):
        pipeline.start("cepat")
    assert pipeline.status()["running"] is True
    gate.set()
    worker.join(10)
    assert pipeline.status()["running"] is False


def test_a_state_left_running_by_a_dead_process_is_not_reported_as_running(lab):
    pipeline.FOLDER.mkdir(parents=True)
    (pipeline.FOLDER / "status.json").write_text(json.dumps({"running": True, "steps": []}), encoding="utf-8")
    state = pipeline.status()
    assert state["running"] is False and "berhenti" in state["error"]


def test_options_are_checked_before_anything_runs(lab):
    for bad in ({"profile": "raksasa"}, {"steps": ("data", "terbang")}, {"gpt_size": "gigantic"}, {"nama_asing": 1}):
        with pytest.raises(ValueError):
            pipeline.options_for("cepat", **bad)
    with pytest.raises(ValueError, match="preset"):
        pipeline.options_for("entah")
    assert pipeline.options_for("cepat", proxy_bars=-5)["proxy_bars"] == 0
    plan = pipeline.plan("penuh")
    assert [s["name"] for s in plan["steps"]] == list(pipeline.STEPS) and plan["options"]["proxy_bars"] == 0, "the proxy is opt-in"
    assert not (pipeline.FOLDER / "status.json").exists(), "a plan runs nothing"


def test_the_boost_step_runs_the_proxy_fit_after_the_real_one_and_reports_which_stayed(lab, monkeypatch):
    calls: list[tuple[str, int]] = []

    def train(instrument, folds, threads, sync, profile, proxy_bars=0):
        calls.append((profile, proxy_bars))
        won = proxy_bars > 0
        (lab.runs / "status.json").write_text(json.dumps({"proxy_bars": proxy_bars if won else 0, "profile": profile}), encoding="utf-8")
        return {"exam": {"loss": 0.98}, "proxy_bars": proxy_bars, "profile": profile, "ab": {"kept": won, "proxy_bars": proxy_bars}}

    monkeypatch.setattr(candle_boost, "train", train)
    ctx = pipeline.Context(NAME, pipeline.options_for("penuh", proxy_bars=30, folds=1))
    out = pipeline.step_boost(ctx)
    assert calls == [("besar", 0), ("besar", 30)]
    assert out["kept"]["proxy_bars"] == 30 and out["proxy"]["ab"]["kept"] is True and out["real"]["ab"]["kept"] is False
    freedata.proxy_path(NAME).unlink()
    calls.clear()
    out = pipeline.step_boost(pipeline.Context(NAME, pipeline.options_for("penuh", proxy_bars=30)))
    assert calls == [("besar", 0)] and "belum ada riwayat proxy" in out["proxy"]["skipped"]


def test_a_proxy_fit_that_fails_leaves_the_real_model_and_the_run_goes_on(lab, monkeypatch):
    """The proxy fit is only a comparison. On 2026-12-15 it ran past the 3600 s limit after the real bars' model had been saved, the
    whole run stopped, and that model never got its out-of-fold guesses: the trader lost its candle columns for hours."""
    def train(instrument, folds, threads, sync, profile, proxy_bars=0):
        if proxy_bars:
            raise subprocess.TimeoutExpired(["squidwings", "candle", "fit"], 3600)
        (lab.runs / "status.json").write_text(json.dumps({"proxy_bars": 0, "profile": profile}), encoding="utf-8")
        return {"exam": {"loss": 0.98}, "proxy_bars": 0, "profile": profile, "ab": {"kept": True, "proxy_bars": 0}}

    monkeypatch.setattr(candle_boost, "train", train)
    out = pipeline.step_boost(pipeline.Context(NAME, pipeline.options_for("penuh", proxy_bars=30, folds=1)))
    assert out["real"]["ab"]["kept"] is True and out["kept"]["proxy_bars"] == 0
    assert out["proxy"]["failed"] == "squidwings candle fit melewati batas waktu 3600 detik"


def test_a_time_limit_is_told_in_words_and_not_as_a_command_line():
    """The page showed the whole command, paths and all, after 'TimeoutExpired: Command'."""
    long = ["/home/x/agent/rust/bin/squidwings", "candle", "fit", "/home/x/agent/data/train-with-proxy.csv", "--profile", "besar"]
    assert pipeline.describe(subprocess.TimeoutExpired(long, 3600)) == "squidwings candle fit melewati batas waktu 3600 detik"
    assert pipeline.describe(subprocess.TimeoutExpired("squidwings candle oof", 90.4)) == "squidwings candle oof melewati batas waktu 90 detik"
    assert pipeline.describe(RuntimeError("boom")) == "RuntimeError: boom"


def test_the_gpt_step_says_when_it_cannot_start(lab, monkeypatch):
    ctx = pipeline.Context(NAME, pipeline.options_for("penuh"))
    monkeypatch.setattr(pipeline.importlib.util, "find_spec", lambda name: None)
    assert "torch" in pipeline.step_gpt(ctx)["skipped"]


def test_the_gpt_step_fails_when_the_trainer_dies_at_once(lab, monkeypatch):
    """On 2026-12-14 the trainer died in its first seconds (the Rust program was being rebuilt) and the step still said done."""
    pytest.importorskip("addons.trading.quant.candle_lm")
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait()
    log = lab.path / "candle_lm.log"
    log.write_text("[candle_lm] mulai\nRuntimeError: worker Rust: belum tersedia\n\n", encoding="utf-8")
    monkeypatch.setattr(candle_view, "LOG", log)
    monkeypatch.setattr(candle_view, "start_training", lambda **_kw: {"started": True, "pid": gone.pid, "size": "fast", "fresh": False})
    monkeypatch.setattr(pipeline, "GPT_GRACE_S", 5.0)
    with pytest.raises(RuntimeError, match="belum tersedia"):
        pipeline.step_gpt(pipeline.Context(NAME, pipeline.options_for("penuh", gpt_size="fast")))


def test_the_gpt_step_reports_a_trainer_that_keeps_running(lab, monkeypatch):
    pytest.importorskip("addons.trading.quant.candle_lm")
    alive = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        monkeypatch.setattr(candle_view, "start_training", lambda **_kw: {"started": True, "pid": alive.pid, "size": "fast", "fresh": False})
        monkeypatch.setattr(pipeline, "GPT_GRACE_S", 1.5)
        out = pipeline.step_gpt(pipeline.Context(NAME, pipeline.options_for("penuh", gpt_size="fast")))
        assert out["started"] is True and out["pid"] == alive.pid and "limits" in out
    finally:
        alive.kill()
        alive.wait()


def test_gpt_sizes_match_the_trainers_sizes():
    candle_lm = pytest.importorskip("addons.trading.quant.candle_lm")
    assert set(pipeline.GPT_SIZES) == set(candle_lm.SIZES)
