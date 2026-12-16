"""Fast training while the trading web runs: nothing to press, nothing to wait for, never in the way.

A daemon thread wakes every few minutes, and when the machine is quiet it runs at most ONE due job, at the lowest priority:

    rust       the Rust learner (rust_trader.py): trees picked by walk-forward profit. By default the search never stops: a
               round every quarter hour (the grid, a dozen drawn settings and the setting that trades, on the same dates);
               with ``TRADING_RUST_ALWAYS=off`` a refit when new bars closed and a full search weekly or when the model has
               been losing on rows after its training
    boost      the small Rust trees (``cepat``, about a minute) on the freshly synced M5 store; a new model replaces the
               saved one only when it does better on the same exam
    oof        the out-of-fold guesses of a candle model that has none yet (``candle_boost.out_of_fold``, a few minutes): the
               Rust learner's candle columns are made of them, so it runs first

Which symbols: the one the AI trading run works on, the Rust models already saved on disk, the ones the EA is sending ticks for, and
``TRADING_AUTO_TRAIN_SET`` (``XAUUSD:M15,XAUUSD:H1``). Nothing starts while your own work keeps the cores busy (CPU time that is not niced, read from
/proc/stat; the load average elsewhere) or free memory is short. Switch off with ``TRADING_AUTO_TRAIN=off``. The state is kept in ``status.json`` so the panel shows what ran
and what it found.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections.abc import Callable, Iterable
from functools import partial
from pathlib import Path
from typing import Any

from addons.trading.quant import (
    ai_trading,
    candle_boost,
    candle_features,
    m5store,
    memory,
    rust_trader,
)
from brain.utils.logger import get_logger

logger = get_logger(__name__)
FOLDER = Path(os.getenv("TRADING_AUTOTRAIN_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "autotrain")
FIRST_CHECK_S = 120.0          # let the server settle before the first look
CHECK_EVERY_S = 300.0
NEXT_JOB_S = 30.0              # after a job, the next due one starts soon (still one at a time)
MAX_LOAD_PER_CORE = 0.6
MIN_FREE_MB = 700              # below this much free memory nothing starts
BOOST_EVERY_S = 12 * 3600.0
BOOST_MIN_NEW_BARS = 288       # about a day of M5
BOOST_FOLDS = 2
OOF_RETRY_S = 3600.0           # a failed try at the candle model's out-of-fold guesses waits this long
LOG_KEEP = 40
DEFAULT_SET = (("XAUUSD", "M15"),)

_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()
_running: dict[str, Any] | None = None


def enabled() -> bool:
    return os.getenv("TRADING_AUTO_TRAIN", "on").strip().lower() not in ("off", "0", "false", "no")


# ── what to train ────────────────────────────────────────────────────────────
def configured() -> list[tuple[str, str]]:
    """``TRADING_AUTO_TRAIN_SET`` as (symbol, timeframe) pairs; a malformed entry is ignored."""
    out: list[tuple[str, str]] = []
    for item in os.getenv("TRADING_AUTO_TRAIN_SET", "").split(","):
        symbol, _, tf = item.strip().partition(":")
        if symbol and tf in memory.TIMEFRAMES and (symbol, tf) not in out:
            out.append((symbol.upper(), tf))
    return out


def saved_models() -> list[tuple[str, str]]:
    """The Rust models already on disk: ``<symbol>-<timeframe>/`` folders with a saved exam."""
    found = []
    for path in sorted(rust_trader.FOLDER.glob("*-*/")):
        symbol, _, tf = path.name.rpartition("-")
        if symbol and tf in memory.TIMEFRAMES:
            found.append((symbol, tf))
    return found


def traded() -> list[tuple[str, str]]:
    """The symbol and timeframe AI trading works on, first in line."""
    cfg = ai_trading.load_config()
    return [(cfg["symbol"], cfg["timeframe"])] if cfg["symbol"] and cfg["timeframe"] in memory.TIMEFRAMES else []


def watch(symbols: Iterable[str] = ()) -> list[tuple[str, str]]:
    """Every (symbol, timeframe) to keep trained: the traded one, the saved models, the configured ones, and each live symbol on the
    timeframes already trained for some symbol (so a new symbol the EA sends gets the user's usual timeframes)."""
    pairs = traded() + saved_models() + configured()
    live = [s for s in dict.fromkeys(symbols) if s]
    frames = [tf for tf in memory.TIMEFRAMES if any(t == tf for _, t in pairs)] or [tf for _, tf in DEFAULT_SET]
    pairs += [(s, tf) for s in live for tf in frames]
    if not pairs:
        pairs = list(DEFAULT_SET)
    return list(dict.fromkeys(pairs))


# ── when the machine may be used ─────────────────────────────────────────────
class _CpuLook:
    """The last /proc/stat reading, so the next look measures the time in between."""

    at = 0.0
    busy = 0.0
    total = 0.0
    share = 0.0


def _cpu_jiffies() -> tuple[float, float] | None:
    """(time busy with work that is not niced, all time) of every core since boot; None without /proc/stat."""
    try:
        first = Path("/proc/stat").read_text(encoding="ascii").split("\n", 1)[0].split()
    except OSError:
        return None
    if not first or first[0] != "cpu" or len(first) < 5:
        return None
    user, nice, system, idle, iowait, irq, softirq, steal = ([float(v) for v in first[1:9]] + [0.0] * 8)[:8]
    return user + system + irq + softirq + steal, user + nice + system + idle + iowait + irq + softirq + steal


def foreground_load() -> float | None:
    """The share of all cores busy with work that is not niced (yours, mostly) since the last look, or over half a second
    at the first; None without /proc/stat. A niced tree fit is left out: it gives way to you by itself. A look within two seconds of the last one gets its answer."""
    now = time.monotonic()
    if _CpuLook.at and now - _CpuLook.at < 2.0:
        return _CpuLook.share
    after = _cpu_jiffies()
    if after is None:
        return None
    if _CpuLook.at:
        before = (_CpuLook.busy, _CpuLook.total)
    else:
        time.sleep(0.5)
        before, after = after, _cpu_jiffies() or after
    spent = after[1] - before[1]
    _CpuLook.share = (after[0] - before[0]) / spent if spent > 0 else 0.0
    _CpuLook.at, _CpuLook.busy, _CpuLook.total = now, after[0], after[1]
    return _CpuLook.share


def free_mb() -> int | None:
    """Memory the system can still give (MemAvailable), in MB; None without /proc/meminfo."""
    with contextlib.suppress(OSError, ValueError, IndexError):
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    return None


def busy() -> str | None:
    """Why training must wait now, or None: your own work keeps the cores busy, or memory is short."""
    share = foreground_load()
    if share is not None and share > MAX_LOAD_PER_CORE:
        return f"mesin sibuk dengan pekerjaan lain ({share:.0%} CPU di luar latihan)"
    if share is None:
        with contextlib.suppress(OSError, AttributeError):
            load = os.getloadavg()[0] / (os.cpu_count() or 2)
            if load > MAX_LOAD_PER_CORE:
                return f"mesin sibuk (beban {load:.1f} per core)"
    free = free_mb()
    if free is not None and free < MIN_FREE_MB:
        return f"memori bebas tinggal {free} MB"
    return None


# ── jobs ─────────────────────────────────────────────────────────────────────
def _state_path() -> Path:
    return FOLDER / "status.json"


def read_state() -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        return dict(json.loads(_state_path().read_text(encoding="utf-8")))
    return {"last": {}, "log": []}


def _write_state(state: dict[str, Any]) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(_state_path())


def _store_bars(instrument: str) -> int:
    path = m5store.STORE / f"{instrument}.csv"
    with contextlib.suppress(OSError), open(path, "rb") as fh:
        return sum(chunk.count(b"\n") for chunk in iter(lambda: fh.read(1 << 20), b""))
    return 0


def boost_due(instrument: str, now: float, last: dict[str, Any] | None) -> bool:
    """No model yet, or a day of new bars and half a day since the last try (a model that lost the exam counts as a try)."""
    bars = _store_bars(instrument)
    if bars < 2000:
        return False
    path = candle_boost.model_path(instrument)
    if not path.exists():
        return now - float((last or {}).get("at", 0)) > BOOST_EVERY_S / 12
    tried = max(path.stat().st_mtime, float((last or {}).get("at", 0)))
    trained_bars = int((candle_boost.status(instrument).get("trained") or {}).get("bars") or 0)
    seen = max(trained_bars, int((last or {}).get("bars", 0)))
    return now - tried >= BOOST_EVERY_S and bars - seen >= BOOST_MIN_NEW_BARS


def _run_rust(symbol: str, timeframe: str, backend: Any) -> dict[str, Any]:
    result = rust_trader.update(symbol, timeframe, backend)
    return {"ok": bool(result.get("ok")), "note": str(result.get("note") or ""), "mode": result.get("mode"), "kept": result.get("kept"),
            "trusted": result.get("trusted"), "exam_sum_r": result.get("exam_sum_r")}


def oof_due(instrument: str, now: float, last: dict[str, Any] | None) -> bool:
    """The saved candle model has no out-of-fold guesses of its own yet (the boost job saved a new one), the trader reads candle columns, and no try failed in the last hour. Without the guesses the trader has no candle
    columns at all."""
    if not (rust_trader.enabled() and candle_features.enabled()) or not candle_boost.model_path(instrument).exists():
        return False
    return not candle_boost.oof_ready(instrument) and now - float((last or {}).get("at", 0)) >= OOF_RETRY_S


def _run_oof(instrument: str) -> dict[str, Any]:
    path = candle_boost.out_of_fold(instrument, max(1, (os.cpu_count() or 2) // 2))
    meta = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    bars = int(meta.get("bars") or 0)
    count = f"{bars:,}".replace(",", ".")
    return {"ok": True, "bars": bars, "note": f"{count} bar, {float(meta.get('seconds') or 0):.0f} detik"}


def _run_boost(instrument: str) -> dict[str, Any]:
    result = candle_boost.train(instrument, BOOST_FOLDS, max(1, (os.cpu_count() or 2) // 2), sync=True, profile="cepat")
    return {"ok": True, "ab": result.get("ab"), "bars": _store_bars(instrument)}


def due(now: float, pairs: list[tuple[str, str]], backend: Any, state: dict[str, Any]) -> list[tuple[str, Callable[[], dict[str, Any]]]]:
    """The jobs that are due now, in the order they should run: the candle model's missing guesses (the trader's candle columns),
    the Rust learner, then the candle trees."""
    jobs: list[tuple[str, Callable[[], dict[str, Any]]]] = []
    last = state.get("last", {})
    instruments = list(dict.fromkeys(m5store.instrument(s) for s, _ in pairs))
    for instrument in instruments:
        if oof_due(instrument, now, last.get(f"oof {instrument}")):
            jobs.append((f"oof {instrument}", partial(_run_oof, instrument)))
    for symbol, tf in rust_trader.pairs(pairs):
        if rust_trader.due(symbol, tf, now, float(last.get(f"rust {symbol} {tf}", {}).get("at", 0))):
            jobs.append((f"rust {symbol} {tf}", partial(_run_rust, symbol, tf, backend)))
    for instrument in instruments:
        if boost_due(instrument, now, last.get(f"boost {instrument}")):
            jobs.append((f"boost {instrument}", partial(_run_boost, instrument)))
    return jobs


def tick(now: float | None = None, *, symbols: Iterable[str] = (), backend: Any = None) -> dict[str, Any] | None:
    """Run the first due job if the machine is quiet. Returns what happened, or None when nothing ran."""
    global _running
    now = time.time() if now is None else now
    if not enabled():
        return None
    with _lock:
        state = read_state()
        reason = busy()
        state["waiting"] = reason
        if reason:
            _write_state(state)
            return None
        try:
            jobs = due(now, watch(symbols), backend, state)
        except Exception as exc:  # noqa: BLE001 - a broken model file must not stop the others from training
            state["waiting"] = f"tidak bisa memeriksa: {type(exc).__name__}: {exc}"[:200]
            _write_state(state)
            return None
        if not jobs:
            state["checked_at"] = now
            _write_state(state)
            return None
        name, job = jobs[0]
        _running = {"job": name, "since": now}
    began = time.perf_counter()
    try:
        result = job()
        ok, note = bool(result.get("ok", True)), str(result.get("note") or "")
    except Exception as exc:  # noqa: BLE001 - reported on the panel; the next job still runs
        result, ok, note = {}, False, f"{type(exc).__name__}: {exc}"[:300]
        logger.warning(f"[autotrain] {name}: {note}")
    event = {"at": now, "job": name, "ok": ok, "seconds": round(time.perf_counter() - began, 1), "note": note,
             **{k: v for k, v in result.items() if k not in ("ok", "note")}}
    with _lock:
        _running = None
        state = read_state()
        state.setdefault("last", {})[name] = {k: event[k] for k in ("at", "ok", "seconds", "note")} | {"bars": result.get("bars", 0)}
        state["log"] = [*state.get("log", []), event][-LOG_KEEP:]
        state["checked_at"], state["waiting"] = now, None
        _write_state(state)
    return event


def status() -> dict[str, Any]:
    state = read_state()
    return {"enabled": enabled(), "running": _running, "waiting": state.get("waiting"), "checked_at": state.get("checked_at"),
            "last": state.get("last", {}), "log": state.get("log", [])[-12:], "thread": bool(_thread and _thread.is_alive()),
            "every_s": CHECK_EVERY_S, "switch": "TRADING_AUTO_TRAIN=off mematikan latihan otomatis"}


# ── the thread ───────────────────────────────────────────────────────────────
def _loop(symbols: Callable[[], Iterable[str]], backend: Callable[[], Any]) -> None:
    if _stop.wait(FIRST_CHECK_S):
        return
    while not _stop.is_set():
        event = None
        with contextlib.suppress(Exception):          # the loop outlives any single failure
            event = tick(symbols=list(symbols()), backend=backend())
        if _stop.wait(NEXT_JOB_S if event else CHECK_EVERY_S):
            return


def start(symbols: Callable[[], Iterable[str]] = lambda: (), backend: Callable[[], Any] = lambda: None) -> bool:
    """Start the background trainer once. False when it is off, or already running."""
    global _thread
    if not enabled() or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(symbols, backend), name="trading-autotrain", daemon=True)
    _thread.start()
    return True


def stop() -> None:
    _stop.set()
