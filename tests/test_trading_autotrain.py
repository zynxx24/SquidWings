"""The background trainer: what it watches, when it waits, one job at a time, and how failures are told."""

from __future__ import annotations

import json
import os
import threading
import time
from types import SimpleNamespace

import pytest

from addons.trading.quant import ai_trading, autotrain, candle_boost, m5store, rust_trader

NOW = 1_800_000_000.0
REAL_OOF, REAL_RUST = autotrain._run_oof, autotrain._run_rust        # the fixture replaces the jobs


@pytest.fixture
def lab(tmp_path, monkeypatch):
    """Empty folders, a quiet machine, and no job due: each test switches on what it looks at."""
    monkeypatch.setattr(autotrain, "FOLDER", tmp_path / "auto")
    monkeypatch.setattr(ai_trading, "FOLDER", tmp_path / "ai")
    monkeypatch.setattr(rust_trader, "FOLDER", tmp_path / "rust")
    monkeypatch.setattr(m5store, "STORE", tmp_path / "m5")
    monkeypatch.setattr(candle_boost, "RUNS", tmp_path / "runs")
    (tmp_path / "m5").mkdir()
    monkeypatch.setenv("TRADING_AUTO_TRAIN", "on")
    monkeypatch.setenv("TRADING_RUST_PNL", "on")
    monkeypatch.delenv("TRADING_AUTO_TRAIN_SET", raising=False)
    monkeypatch.setattr(autotrain, "busy", lambda: None)
    due: set[tuple[str, str]] = set()
    ran: list[str] = []
    fail: set[str] = set()

    def make(kind: str):
        def run(*args):
            ran.append(" ".join([kind, *(a for a in args if isinstance(a, str))]))
            if kind in fail:
                raise RuntimeError("boom")
            return {"ok": True, "note": "", "bars": 7}
        return run

    for kind in ("oof", "rust", "boost"):
        monkeypatch.setattr(autotrain, f"_run_{kind}", make(kind))
    monkeypatch.setattr(rust_trader, "due", lambda s, tf, now, last_try=0.0: "ada bar baru" if (s, tf) in due else None)
    return SimpleNamespace(path=tmp_path, due=due, ran=ran, fail=fail)


def save_model(symbol: str, timeframe: str) -> None:
    (rust_trader.FOLDER / f"{symbol}-{timeframe}").mkdir(parents=True)


def save_candle_model() -> None:
    folder = candle_boost.run_dir("XAUUSD")
    folder.mkdir(parents=True)
    (folder / "model.json").write_text("{}", encoding="utf-8")


# ── what to watch ────────────────────────────────────────────────────────────
def test_the_configured_set_ignores_malformed_entries(lab, monkeypatch):
    monkeypatch.setenv("TRADING_AUTO_TRAIN_SET", "xauusd:M15, EURUSD:H1,BAD,GBPUSD:D9,:M15,XAUUSD:M15")
    assert autotrain.configured() == [("XAUUSD", "M15"), ("EURUSD", "H1")]


def test_the_traded_pair_comes_first_then_the_saved_models_then_live_symbols(lab, monkeypatch):
    assert autotrain.watch() == [("XAUUSD", "M15")], "nothing known yet: the default"
    assert autotrain.watch(["XAUUSD", "EURUSD"]) == [("XAUUSD", "M15"), ("EURUSD", "M15")]
    save_model("XAUUSD", "M15")
    save_model("XAUUSD", "H1")
    save_model("XAUUSD", "D9")
    assert autotrain.saved_models() == [("XAUUSD", "H1"), ("XAUUSD", "M15")], "a folder that is no timeframe is no model"
    monkeypatch.setattr(ai_trading, "load_config", lambda folder=None: {"symbol": "XAUUSD", "timeframes": ["M15"]})
    assert autotrain.watch(["EURUSD"]) == [("XAUUSD", "M15"), ("XAUUSD", "H1"), ("EURUSD", "M15"), ("EURUSD", "H1")]


# ── when to wait ─────────────────────────────────────────────────────────────
def test_it_waits_for_a_busy_machine_or_short_memory(monkeypatch):
    monkeypatch.setattr(autotrain, "foreground_load", lambda: 0.1)
    monkeypatch.setattr(autotrain, "free_mb", lambda: 4000)
    assert autotrain.busy() is None
    monkeypatch.setattr(autotrain, "foreground_load", lambda: 0.9)       # your own work keeps the cores busy
    assert "sibuk" in autotrain.busy()
    monkeypatch.setattr(autotrain, "foreground_load", lambda: None)      # no /proc/stat: the load average decides
    monkeypatch.setattr(os, "getloadavg", lambda: (99.0, 9.0, 9.0))
    assert "sibuk" in autotrain.busy()
    monkeypatch.setattr(os, "getloadavg", lambda: (0.1, 0.1, 0.1))
    monkeypatch.setattr(autotrain, "free_mb", lambda: 300)
    assert "memori" in autotrain.busy()
    monkeypatch.setattr(autotrain, "free_mb", lambda: None)              # unknown memory does not block
    assert autotrain.busy() is None


def test_niced_work_does_not_count_as_the_machine_being_busy(monkeypatch):
    """A tree fit at nice 19 fills the cores but gives way to you by itself: only time that is not niced counts."""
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
def test_a_tick_runs_one_due_job_and_keeps_what_it_did(lab):
    assert autotrain.tick(NOW) is None and lab.ran == [], "nothing due, nothing runs"
    assert autotrain.status()["checked_at"] == NOW
    save_model("XAUUSD", "M15")
    save_model("XAUUSD", "H1")
    lab.due |= {("XAUUSD", "M15"), ("XAUUSD", "H1")}
    event = autotrain.tick(NOW)
    assert lab.ran == ["rust XAUUSD H1"] and event["job"] == "rust XAUUSD H1" and event["ok"] and event["bars"] == 7
    state = autotrain.status()
    assert state["last"]["rust XAUUSD H1"]["ok"] and state["log"][-1]["job"] == "rust XAUUSD H1" and state["running"] is None


def test_the_learner_works_on_its_own_pairs_and_hears_when_it_was_last_tried(lab, monkeypatch):
    asked: list[tuple[str, str, float]] = []
    monkeypatch.setattr(rust_trader, "due", lambda s, tf, now, last_try=0.0: asked.append((s, tf, last_try)) or "ada bar baru")
    save_model("XAUUSD", "M15")
    save_model("XAUUSD", "H4")                                            # a timeframe the learner does not work on
    autotrain.tick(NOW)
    autotrain.tick(NOW + 1)
    assert asked == [("XAUUSD", "M15", 0.0), ("XAUUSD", "M15", NOW)]


def test_the_guesses_come_before_the_learner_and_the_trees_last_and_a_failed_try_waits(lab, monkeypatch):
    """A new candle model has no out-of-fold guesses yet, and without them the trader learns without its candle columns."""
    ready = {"XAUUSD": False}
    boost = {"due": True}
    monkeypatch.setattr(candle_boost, "oof_ready", lambda instrument: ready[instrument])
    monkeypatch.setattr(autotrain, "boost_due", lambda *a, **k: boost["due"])
    save_candle_model()
    lab.due.add(("XAUUSD", "M15"))
    lab.fail.add("oof")
    event = autotrain.tick(NOW)
    assert event["job"] == "oof XAUUSD" and event["ok"] is False and "boom" in event["note"]
    assert autotrain.tick(NOW + 60)["job"] == "rust XAUUSD M15", "the failed try waits; the others go on"
    lab.due.clear()
    assert autotrain.tick(NOW + 90)["job"] == "boost XAUUSD"
    boost["due"] = False
    assert autotrain.tick(NOW + 120) is None
    assert autotrain.tick(NOW + autotrain.OOF_RETRY_S)["job"] == "oof XAUUSD"
    monkeypatch.setenv("TRADING_RUST_CANDLE", "off")
    assert autotrain.tick(NOW + 3 * autotrain.OOF_RETRY_S) is None, "the trader reads no candle columns: none are made for it"
    monkeypatch.delenv("TRADING_RUST_CANDLE")
    ready["XAUUSD"] = True
    assert autotrain.tick(NOW + 3 * autotrain.OOF_RETRY_S) is None, "made for this model: nothing to do"


def test_a_busy_machine_runs_nothing_and_says_why(lab, monkeypatch):
    lab.due.add(("XAUUSD", "M15"))
    monkeypatch.setattr(autotrain, "busy", lambda: "mesin sibuk (beban 2.0 per core)")
    assert autotrain.tick(NOW) is None and lab.ran == [] and "sibuk" in autotrain.status()["waiting"]
    monkeypatch.setattr(autotrain, "busy", lambda: None)
    assert autotrain.tick(NOW + 1) is not None and autotrain.status()["waiting"] is None


def test_a_failing_job_or_check_is_reported_and_the_next_tick_goes_on(lab, monkeypatch):
    lab.due.add(("XAUUSD", "M15"))
    lab.fail.add("rust")
    event = autotrain.tick(NOW)
    assert event["ok"] is False and "boom" in event["note"] and autotrain.status()["last"]["rust XAUUSD M15"]["ok"] is False
    assert autotrain.tick(NOW + 30)["job"] == "rust XAUUSD M15", "still due: it tries again"

    def broken(*a, **k):
        raise OSError("disk")

    monkeypatch.setattr(rust_trader, "due", broken)
    assert autotrain.tick(NOW + 60) is None and "tidak bisa memeriksa" in autotrain.status()["waiting"]


def test_the_log_keeps_only_the_latest_events(lab):
    lab.due.add(("XAUUSD", "M15"))
    for i in range(autotrain.LOG_KEEP + 5):
        autotrain.tick(NOW + i)
    assert len(autotrain.read_state()["log"]) == autotrain.LOG_KEEP and len(autotrain.status()["log"]) == 12


def test_the_guesses_job_makes_them_for_the_saved_model(lab, monkeypatch):
    asked: list[tuple[str, int]] = []
    path = lab.path / "oof.f32"
    path.with_suffix(".json").write_text(json.dumps({"bars": 65347, "seconds": 300.5}), encoding="utf-8")
    monkeypatch.setattr(candle_boost, "out_of_fold", lambda instrument, threads=0: asked.append((instrument, threads)) or path)
    out = REAL_OOF("XAUUSD")
    assert out == {"ok": True, "bars": 65347, "note": "65.347 bar, 300 detik"} and asked[0][0] == "XAUUSD" and asked[0][1] >= 1


def test_a_rust_job_reports_what_the_learner_did(lab, monkeypatch):
    monkeypatch.setattr(rust_trader, "update", lambda *a, **k: {"ok": True, "mode": "refit", "kept": False, "trusted": True,
                                                                             "note": "lulus", "exam_sum_r": 12.5})
    assert REAL_RUST("XAUUSD", "M15", None) == {"ok": True, "note": "lulus", "mode": "refit", "kept": False, "trusted": True,
                                                          "exam_sum_r": 12.5}
    monkeypatch.setattr(rust_trader, "update", lambda *a, **k: {"ok": False, "note": "sedang jalan"})
    assert REAL_RUST("XAUUSD", "M15", None)["ok"] is False


# ── switch and thread ────────────────────────────────────────────────────────
def test_the_switch_turns_everything_off(lab, monkeypatch):
    monkeypatch.setenv("TRADING_AUTO_TRAIN", "off")
    lab.due.add(("XAUUSD", "M15"))
    assert not autotrain.enabled() and autotrain.tick(NOW) is None and autotrain.start() is False and lab.ran == []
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
