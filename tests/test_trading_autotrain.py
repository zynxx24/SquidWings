"""The background trainer: what it watches, when it waits, one job at a time, and how failures are told."""

from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from addons.trading.quant import (
    autotrain,
    candle_boost,
    candle_view,
    ensemble,
    m5store,
    memory,
    pipeline,
)
from addons.trading.quant import brain as brain_mod

NOW = 1_800_000_000.0


class FakeBrain:
    def __init__(self, symbol: str, timeframe: str, *, due: bool = False, ready: bool = False) -> None:
        self.symbol, self.timeframe, self.ready, self._due = symbol, timeframe, ready, due
        self._train_lock = threading.Lock()
        self.trained = 0

    @property
    def training(self) -> bool:
        return self._train_lock.locked()

    def needs_training(self) -> bool:
        return self._due

    def train(self, backend=None) -> dict:
        self.trained += 1
        self._due = False
        return {"state": "ready", "error": "", "engine": "tournament", "exam": {"verdict": "ok"}, "rollback": {"ok": True, "kept": 2}}


@pytest.fixture
def lab(tmp_path, monkeypatch):
    monkeypatch.setattr(autotrain, "FOLDER", tmp_path / "auto")
    monkeypatch.setattr(memory, "FOLDER", tmp_path / "brain")
    monkeypatch.setattr(m5store, "STORE", tmp_path / "m5")
    monkeypatch.setattr(candle_boost, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(pipeline, "FOLDER", tmp_path / "pipeline")
    (tmp_path / "brain").mkdir()
    (tmp_path / "m5").mkdir()
    monkeypatch.setenv("TRADING_AUTO_TRAIN", "on")
    monkeypatch.delenv("TRADING_AUTO_TRAIN_SET", raising=False)
    monkeypatch.setattr(autotrain, "busy", lambda light_job=False: None)
    brains: dict[tuple[str, str], FakeBrain] = {}
    monkeypatch.setattr(brain_mod, "get_brain", lambda s, t, folder=None: brains.setdefault((s, t), FakeBrain(s, t)))
    return SimpleNamespace(path=tmp_path, brains=brains)


def save_brain(symbol: str, tf: str, npz: bool = True) -> None:
    (memory.FOLDER / f"{symbol}-{tf}.json").write_text("{}", encoding="utf-8")
    if npz:
        (memory.FOLDER / f"{symbol}-{tf}.npz").write_bytes(b"x")


# ── what to watch ────────────────────────────────────────────────────────────
def test_the_configured_set_ignores_malformed_entries(lab, monkeypatch):
    monkeypatch.setenv("TRADING_AUTO_TRAIN_SET", "xauusd:M15, EURUSD:H1,BAD,GBPUSD:D9,:M15,XAUUSD:M15")
    assert autotrain.configured() == [("XAUUSD", "M15"), ("EURUSD", "H1")]


def test_saved_brains_are_found_by_their_files_and_other_files_are_not(lab):
    save_brain("XAUUSD", "M15")
    save_brain("EURUSD", "H1")
    save_brain("GBPUSD", "H4", npz=False)               # a failed training leaves only its history
    (memory.FOLDER / "notes-M5.json").write_text("{}", encoding="utf-8")
    (memory.FOLDER / "XAUUSD.json").write_text("{}", encoding="utf-8")
    assert autotrain.saved_brains() == [("EURUSD", "H1"), ("XAUUSD", "M15")]


def test_a_live_symbol_gets_the_timeframes_already_trained_and_with_nothing_trained_the_default_is_used(lab):
    assert autotrain.watch() == [("XAUUSD", "M15")]
    assert autotrain.watch(["XAUUSD", "EURUSD"]) == [("XAUUSD", "M15"), ("EURUSD", "M15")]
    save_brain("XAUUSD", "H1")
    save_brain("XAUUSD", "M15")
    assert autotrain.watch(["EURUSD"]) == [("XAUUSD", "H1"), ("XAUUSD", "M15"), ("EURUSD", "M15"), ("EURUSD", "H1")]


# ── when to wait ─────────────────────────────────────────────────────────────
def test_it_waits_for_a_busy_machine_another_trainer_or_a_running_procedure(lab, monkeypatch):
    monkeypatch.undo()                                                    # the real busy(), not the fixture's
    monkeypatch.setattr(autotrain, "foreground_load", lambda: 0.1)
    monkeypatch.setattr(autotrain, "free_mb", lambda: 4000)
    monkeypatch.setattr(candle_view, "trainer_pids", lambda: [])
    monkeypatch.setattr(pipeline, "status", lambda: {"running": False})
    assert autotrain.busy() is None
    monkeypatch.setattr(autotrain, "foreground_load", lambda: 0.9)       # your own work keeps the cores busy
    assert "sibuk" in autotrain.busy() and "sibuk" in autotrain.busy(light_job=True)
    monkeypatch.setattr(autotrain, "foreground_load", lambda: None)      # no /proc/stat: the load average decides
    monkeypatch.setattr(os, "getloadavg", lambda: (99.0, 9.0, 9.0))
    assert "sibuk" in autotrain.busy()
    monkeypatch.setattr(os, "getloadavg", lambda: (0.1, 0.1, 0.1))
    monkeypatch.setattr(autotrain, "free_mb", lambda: 300)
    assert "memori" in autotrain.busy(light_job=True)
    monkeypatch.setattr(autotrain, "free_mb", lambda: None)              # unknown memory does not block
    monkeypatch.setattr(candle_view, "trainer_pids", lambda: [123])
    assert "candle" in autotrain.busy() and autotrain.busy(light_job=True) is None, "a Rust round takes turns with GPT"
    monkeypatch.setattr(candle_view, "trainer_pids", lambda: [])
    monkeypatch.setattr(pipeline, "status", lambda: {"running": True})
    assert "prosedur" in autotrain.busy() and autotrain.busy(light_job=True) is None


def test_niced_work_does_not_count_as_the_machine_being_busy(monkeypatch):
    """A GPT run at nice 19 fills the cores but gives way to you by itself: only time that is not niced counts."""
    readings = iter([
        (1000.0, 10_000.0),          # first look: busy (not niced), all
        (1010.0, 10_100.0),          # half a second later: 10 of 100 busy with your work, the rest niced or idle
        (1100.0, 11_100.0),          # the next look: 90 of 1000
    ])
    monkeypatch.setattr(autotrain, "_cpu_jiffies", lambda: next(readings))
    monkeypatch.setattr(autotrain._CpuLook, "at", 0.0)
    monkeypatch.setattr(autotrain.time, "sleep", lambda s: None)
    clock = [100.0, 100.5, 400.0, 500.0]
    monkeypatch.setattr(autotrain.time, "monotonic", lambda: clock.pop(0) if len(clock) > 1 else clock[0])
    assert autotrain.foreground_load() == pytest.approx(0.1)
    assert autotrain.foreground_load() == pytest.approx(0.1), "within two seconds the last answer stands"
    assert autotrain.foreground_load() == pytest.approx(0.09)
    monkeypatch.setattr(autotrain, "_cpu_jiffies", lambda: None)
    monkeypatch.setattr(autotrain._CpuLook, "at", 0.0)
    assert autotrain.foreground_load() is None


def test_a_line_of_proc_stat_is_split_into_your_time_and_all_time(tmp_path, monkeypatch):
    fake = tmp_path / "stat"
    fake.write_text("cpu  100 900 50 3000 20 5 5 0 0 0\ncpu0 1 2 3 4 5 6 7 8 0 0\n", encoding="ascii")
    real = autotrain.Path

    monkeypatch.setattr(autotrain, "Path", lambda p: fake if p == "/proc/stat" else real(p))
    assert autotrain._cpu_jiffies() == (160.0, 4080.0), "user + system + irq + softirq + steal, and every column"


def test_the_boost_is_due_with_no_model_or_a_day_of_new_bars_after_half_a_day(lab):
    store = m5store.STORE / "XAUUSD.csv"
    store.write_text("1,1,1,1,1,1\n" * 1500, encoding="utf-8")
    assert not autotrain.boost_due("XAUUSD", NOW, None), "too little data to train on"
    store.write_text("1,1,1,1,1,1\n" * 5000, encoding="utf-8")
    assert autotrain.boost_due("XAUUSD", NOW, None), "no model yet"
    assert not autotrain.boost_due("XAUUSD", NOW, {"at": NOW - 60}), "a failed try is not repeated at once"
    folder = candle_boost.run_dir("XAUUSD")
    folder.mkdir(parents=True)
    (folder / "model.json").write_text("{}", encoding="utf-8")
    (folder / "status.json").write_text(json.dumps({"trained": {"bars": 4900}}), encoding="utf-8")
    os.utime(folder / "model.json", (NOW - 20 * 3600, NOW - 20 * 3600))
    assert not autotrain.boost_due("XAUUSD", NOW, None), "only 100 new bars"
    (folder / "status.json").write_text(json.dumps({"trained": {"bars": 4000}}), encoding="utf-8")
    assert autotrain.boost_due("XAUUSD", NOW, None)
    assert not autotrain.boost_due("XAUUSD", NOW, {"at": NOW - 3600, "bars": 4000}), "tried an hour ago"
    os.utime(folder / "model.json", (NOW - 3600, NOW - 3600))
    assert not autotrain.boost_due("XAUUSD", NOW, None), "a fresh model"


# ── ticks ────────────────────────────────────────────────────────────────────
def patch_jobs(monkeypatch, ran: list[str], fail: set[str] = frozenset()):
    def make(kind):
        def run(*args):
            name = f"{kind} {' '.join(a for a in args if isinstance(a, str))}"
            ran.append(name)
            if kind in fail:
                raise RuntimeError("boom")
            return {"ok": True, "note": "", "bars": 7}
        return run

    monkeypatch.setattr(autotrain, "_run_brain", make("brain"))
    monkeypatch.setattr(autotrain, "_run_ensemble", make("ensemble"))
    monkeypatch.setattr(autotrain, "_run_boost", make("boost"))
    monkeypatch.setattr(autotrain, "_run_rust", make("rust"))
    monkeypatch.setattr(autotrain, "_run_oof", make("oof"))
    monkeypatch.setattr(autotrain, "boost_due", lambda *a, **k: False)


def test_a_tick_runs_one_due_job_and_keeps_what_it_did(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True, ready=True)
    lab.brains[("XAUUSD", "H1")] = FakeBrain("XAUUSD", "H1", due=True)
    save_brain("XAUUSD", "H1")
    save_brain("XAUUSD", "M15")
    event = autotrain.tick(NOW)
    assert ran == ["brain XAUUSD H1"], "one job, the first due brain"
    assert event["job"] == "brain XAUUSD H1" and event["ok"] and event["bars"] == 7
    state = autotrain.status()
    assert state["last"]["brain XAUUSD H1"]["ok"] and state["log"][-1]["job"] == "brain XAUUSD H1" and state["running"] is None


def test_brains_come_before_voter_weights_and_the_trees_come_last(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    monkeypatch.setattr(autotrain, "boost_due", lambda *a, **k: True)
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True, ready=True)
    save_brain("XAUUSD", "M15")
    order = []
    while (event := autotrain.tick(NOW + len(order))) is not None and len(order) < 6:
        order.append(event["job"])
        lab.brains[("XAUUSD", "M15")]._due = False
        if event["job"].startswith("ensemble"):
            monkeypatch.setattr(ensemble, "stale", lambda *a, **k: False)
        if event["job"].startswith("boost"):
            monkeypatch.setattr(autotrain, "boost_due", lambda *a, **k: False)
    assert order == ["brain XAUUSD M15", "ensemble XAUUSD M15", "boost XAUUSD"]


def test_the_rust_learner_runs_first_and_only_for_the_pairs_it_works_on(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    asked: list[tuple[str, str, float]] = []

    def due(symbol: str, timeframe: str, now: float, last_try: float = 0.0) -> str | None:
        asked.append((symbol, timeframe, last_try))
        return "belum ada model" if timeframe == "M15" else None

    monkeypatch.setattr(autotrain.rust_trader, "due", due)
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True, ready=True)
    save_brain("XAUUSD", "M15")
    save_brain("XAUUSD", "H4")                       # a timeframe the learner does not work on
    assert autotrain.tick(NOW)["job"] == "rust XAUUSD M15" and ran == ["rust XAUUSD M15"]
    assert [(s, tf) for s, tf, _ in asked] == [("XAUUSD", "M15")], "H4 is never asked about"
    assert autotrain.tick(NOW + 1)["job"] == "rust XAUUSD M15", "still due: one job at a time, the brain waits its turn"
    last = autotrain.read_state()["last"]["rust XAUUSD M15"]["at"]
    autotrain.tick(NOW + 2)
    assert asked[-1][2] == last, "the time of the last try goes to the rule, which spaces the tries"


def test_a_candle_model_without_its_guesses_gets_them_first_and_a_failed_try_waits(lab, monkeypatch):
    """A new candle model (the boost job, or a procedure that stopped after its fit) has no out-of-fold guesses yet, and without them
    the trader learns without its candle columns. They are made before anything else; a failed try is not repeated at once."""
    ran: list[str] = []
    patch_jobs(monkeypatch, ran, fail={"oof"})
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.setattr(autotrain.rust_trader, "due", lambda *a, **k: None)
    ready = {"XAUUSD": False}
    monkeypatch.setattr(candle_boost, "oof_ready", lambda instrument: ready[instrument])
    brain = lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    save_brain("XAUUSD", "M15")
    assert autotrain.tick(NOW)["job"] == "brain XAUUSD M15", "no candle model: no guesses to make"
    folder = candle_boost.run_dir("XAUUSD")
    folder.mkdir(parents=True)
    (folder / "model.json").write_text("{}", encoding="utf-8")
    event = autotrain.tick(NOW + 1)
    assert event["job"] == "oof XAUUSD" and event["ok"] is False and "boom" in event["note"], "before the brain that is due too"
    assert autotrain.tick(NOW + 60)["job"] == "brain XAUUSD M15", "the failed try waits; the others go on"
    brain._due = False
    assert autotrain.tick(NOW + 120) is None
    assert autotrain.tick(NOW + 1 + autotrain.OOF_RETRY_S)["job"] == "oof XAUUSD"
    ready["XAUUSD"] = True
    assert autotrain.tick(NOW + 2 + 2 * autotrain.OOF_RETRY_S) is None, "made for this model: nothing to do"
    ready["XAUUSD"] = False
    monkeypatch.setenv("TRADING_RUST_CANDLE", "off")
    assert autotrain.tick(NOW + 3 + 3 * autotrain.OOF_RETRY_S) is None, "the trader reads no candle columns: none are made for it"
    assert not autotrain.light("oof XAUUSD"), "a heavy job: it waits for a GPT run or a procedure"


def test_the_guesses_job_makes_them_for_the_saved_model(lab, monkeypatch):
    asked: list[tuple[str, int]] = []
    path = lab.path / "oof.f32"
    path.with_suffix(".json").write_text(json.dumps({"bars": 65347, "seconds": 300.5}), encoding="utf-8")
    monkeypatch.setattr(candle_boost, "out_of_fold", lambda instrument, threads=0: asked.append((instrument, threads)) or path)
    out = autotrain._run_oof("XAUUSD")
    assert out == {"ok": True, "bars": 65347, "note": "65.347 bar, 300 detik"} and asked[0][0] == "XAUUSD" and asked[0][1] >= 1


def test_a_rust_job_reports_what_the_learner_did(lab, monkeypatch):
    monkeypatch.setattr(autotrain.rust_trader, "update", lambda *a, **k: {"ok": True, "mode": "refit", "kept": False, "trusted": True,
                                                                             "note": "lulus", "exam_sum_r": 12.5})
    assert autotrain._run_rust("XAUUSD", "M15", None) == {"ok": True, "note": "lulus", "mode": "refit", "kept": False, "trusted": True,
                                                          "exam_sum_r": 12.5}
    monkeypatch.setattr(autotrain.rust_trader, "update", lambda *a, **k: {"ok": False, "note": "sedang jalan"})
    assert autotrain._run_rust("XAUUSD", "M15", None)["ok"] is False


def test_nothing_due_means_nothing_runs(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    save_brain("XAUUSD", "M15")
    assert autotrain.tick(NOW) is None and ran == []
    assert autotrain.status()["checked_at"] == NOW


def test_a_busy_machine_runs_nothing_and_says_why(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    monkeypatch.setattr(autotrain, "busy", lambda light_job=False: "mesin sibuk (beban 2.0 per core)")
    assert autotrain.tick(NOW) is None and ran == []
    assert "sibuk" in autotrain.status()["waiting"]
    monkeypatch.setattr(autotrain, "busy", lambda light_job=False: None)
    assert autotrain.tick(NOW + 1) is not None and autotrain.status()["waiting"] is None


def test_while_gpt_trains_a_rust_round_takes_its_turn_and_the_heavy_jobs_wait(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    monkeypatch.setattr(autotrain.rust_trader, "due", lambda symbol, timeframe, now, last_try=0.0:
                        "belajar terus: putaran ke-3" if timeframe == "M15" else None)
    monkeypatch.setattr(autotrain, "busy", lambda light_job=False: None if light_job else "pelatih model candle sedang jalan")
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    save_brain("XAUUSD", "M15")
    assert autotrain.tick(NOW)["job"] == "rust XAUUSD M15" and ran == ["rust XAUUSD M15"]
    assert "candle" in autotrain.status()["waiting"] and "berat menunggu" in autotrain.status()["waiting"]
    monkeypatch.setattr(autotrain.rust_trader, "due", lambda *a, **k: None)
    assert autotrain.tick(NOW + 1) is None and ran == ["rust XAUUSD M15"], "the brain still waits for the GPT run"
    assert "candle" in autotrain.status()["waiting"]


def test_a_failing_job_is_reported_and_the_next_tick_goes_on(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran, fail={"brain"})
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    event = autotrain.tick(NOW)
    assert event["ok"] is False and "boom" in event["note"] and autotrain.status()["running"] is None
    assert autotrain.status()["last"]["brain XAUUSD M15"]["ok"] is False
    assert autotrain.tick(NOW + 30)["job"] == "brain XAUUSD M15", "still due: it tries again"


def test_a_broken_brain_does_not_stop_the_check(lab, monkeypatch):
    def broken(symbol, timeframe, folder=None):
        raise OSError("disk")

    monkeypatch.setattr(brain_mod, "get_brain", broken)
    assert autotrain.tick(NOW) is None
    assert "tidak bisa memeriksa" in autotrain.status()["waiting"]


def test_a_brain_that_is_training_is_left_alone(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    brain = lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    brain._train_lock.acquire()
    assert autotrain.tick(NOW) is None and ran == []


def test_the_log_keeps_only_the_latest_events(lab, monkeypatch):
    ran: list[str] = []
    patch_jobs(monkeypatch, ran)
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    for i in range(autotrain.LOG_KEEP + 5):
        lab.brains[("XAUUSD", "M15")]._due = True
        autotrain.tick(NOW + i)
    assert len(autotrain.read_state()["log"]) == autotrain.LOG_KEEP and len(autotrain.status()["log"]) == 12


def test_the_real_jobs_report_what_the_brain_and_the_trees_found(lab, monkeypatch):
    brain = lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    out = autotrain._run_brain("XAUUSD", "M15", None)
    assert out["ok"] and out["engine"] == "tournament" and out["rollback"]["kept"] == 2 and brain.trained == 1
    monkeypatch.setattr(candle_boost, "train", lambda *a, **k: {"ab": {"kept": False}})
    assert autotrain._run_boost("XAUUSD")["ab"] == {"kept": False}


# ── switch and thread ────────────────────────────────────────────────────────
def test_the_switch_turns_everything_off(lab, monkeypatch):
    monkeypatch.setenv("TRADING_AUTO_TRAIN", "off")
    lab.brains[("XAUUSD", "M15")] = FakeBrain("XAUUSD", "M15", due=True)
    assert not autotrain.enabled() and autotrain.tick(NOW) is None and autotrain.start() is False
    assert autotrain.status()["enabled"] is False


def test_the_thread_starts_once_looks_after_its_first_wait_and_stops(lab, monkeypatch):
    ran = threading.Event()
    monkeypatch.setattr(autotrain, "FIRST_CHECK_S", 0.0)
    monkeypatch.setattr(autotrain, "CHECK_EVERY_S", 0.05)
    monkeypatch.setattr(autotrain, "tick", lambda **kw: ran.set() or None)
    seen = []
    assert autotrain.start(symbols=lambda: seen.append(1) or ["XAUUSD"]) is True
    assert autotrain.start() is False, "already running"
    assert ran.wait(5) and seen
    autotrain.stop()
    autotrain._thread.join(5)
    assert not autotrain._thread.is_alive()
    time.sleep(0)
