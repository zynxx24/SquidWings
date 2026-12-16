"""The candle AI's forecast of the next hour, as columns the Rust trading learner may read.

The candle model (``candle_boost``, 108 small trees) guesses for every M5 bar the 10%, 50% and 90% of the next 12 candles' close, high and
low, in ATR. Its middle guess has no edge on direction (its exam says so) but its band is better than guessing: how far price may go in the
next hour. A plan's stop and target depend on exactly that, so the learner is offered the band, and a setting without these columns
("tanpa candle") is tried beside it. The walk-forward money decides which reads better, not the idea.

A row of the trading memory is decided when its bar closes, so it reads the guess made at the close of the M5 bar that closed at that moment.
The price columns are scaled to the row's own ATR (a plan's stop and target are multiples of it); ``cm_scale`` is the M5 ATR over that ATR.

The bars the candle model trained on take its out-of-fold guesses (``candle_boost.out_of_fold``: each bar guessed by trees that did not see it),
as good as the ones it gives new bars; the newest bars take the model's own guesses. The table is cached beside the learner's models and grows
by the tail when bars come, so a live row costs one small forecast. A candle model that changes (``signature``) makes the learner's model
stale: it was trained on the other model's guesses.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from addons.trading.quant import candle_boost, m5store, memory

M5_SECONDS = 300
HORIZONS = (3, 6, 12)                   # candles ahead: 15 minutes, half an hour, an hour
KINDS = ("up", "mid", "band", "high", "low", "high50", "low50")
SCALED = frozenset(KINDS) - {"up"}      # in ATR (the rest is a chance)
NAMES: tuple[str, ...] = ("cm_scale", *(f"cm_{kind}_{h}" for h in HORIZONS for kind in KINDS))
PREFIX = "cm_"
ATR_BARS = 14                           # features.rs ATR_N: the unit the candle model measures its guesses in
CONTEXT_BARS = candle_boost.WARMUP_BARS + 100
_lock = threading.Lock()


class NotReady(RuntimeError):  # noqa: N818 - a state, not an error class of its own kind
    """The table of guesses is missing or behind, and the caller may not wait for it to be built."""


class Table(NamedTuple):
    t: np.ndarray        # open time of every bar in the table
    f: np.ndarray        # [bars, len(HORIZONS) * len(KINDS)], the guesses in the ATR of their own M5 bar
    unit: np.ndarray     # that ATR in price units


def enabled() -> bool:
    return os.getenv("TRADING_RUST_CANDLE", "on").strip().lower() not in ("off", "0", "false", "no")


def folder() -> Path:
    return Path(os.getenv("TRADING_RUST_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "rust_trader")


def signature(symbol: str) -> str | None:
    """Which candle model and which out-of-fold guesses the columns come from; None when there are none, when the guesses were made for
    another model than the saved one (a newer model needs its own: ``candle_boost.out_of_fold``), or when the switch is off."""
    if not enabled():
        return None
    instrument = m5store.instrument(symbol)
    model, oof = candle_boost.model_path(instrument), candle_boost.run_dir(instrument) / "oof.f32"
    try:
        made_for = int(json.loads(oof.with_suffix(".json").read_text(encoding="utf-8"))["model_mtime_ns"])
        stamp = model.stat().st_mtime_ns
        return f"{stamp}-{oof.stat().st_mtime_ns}" if made_for == stamp else None      # None: the guesses belong to an earlier model
    except (OSError, ValueError, KeyError):
        return None


# ── from guesses to columns ──────────────────────────────────────────────────
def m5_unit(bars: np.ndarray) -> np.ndarray:
    """The ATR the candle model measures in, in price units: the mean true range of the last 14 bars, this one included
    (features.rs: the first bar's previous close is its open); NaN before there are 14."""
    n = len(bars)
    out = np.full(n, np.nan)
    if n < ATR_BARS:
        return out
    prev = np.concatenate([[bars[0, 1]], bars[:-1, 4]])
    tr = np.maximum(bars[:, 2], prev) - np.minimum(bars[:, 3], prev)
    total = np.concatenate([[0.0], np.cumsum(tr)])
    out[ATR_BARS - 1:] = (total[ATR_BARS:] - total[:-ATR_BARS]) / ATR_BARS
    return out


def kinds(guesses: np.ndarray) -> np.ndarray:
    """[bars, len(HORIZONS) * len(KINDS)] from the model's guesses ([bars, candles * 3, 3]: close, high, low of each candle, in ATR).

    Per horizon h: the chance the h-th close is above the last one, its middle and its 10-90% width, the highest 90% high and the lowest
    10% low of the first h candles, and the highest and lowest middle guesses of those candles."""
    out = np.zeros((len(guesses), len(HORIZONS) * len(KINDS)), dtype=np.float32)
    for i, h in enumerate(HORIZONS):
        close = guesses[:, 3 * (h - 1), :]
        high, low = guesses[:, 1:3 * h:3, :], guesses[:, 2:3 * h:3, :]
        up = np.fromiter((candle_boost.p_up(a, b, c) for a, b, c in close), dtype=np.float32, count=len(close))
        cols = (up, close[:, 1], close[:, 2] - close[:, 0], high[:, :, 2].max(axis=1), low[:, :, 0].min(axis=1),
                high[:, :, 1].max(axis=1), low[:, :, 1].min(axis=1))
        out[:, i * len(KINDS):(i + 1) * len(KINDS)] = np.column_stack(cols)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


def _model_guesses(path: Path, bars: np.ndarray, timeout: float = 600.0) -> np.ndarray:
    """The model's own guess for every bar, float32 [bars, targets, 3] (the Rust worker, one call)."""
    import tempfile

    with tempfile.TemporaryDirectory(prefix="candle-cm-") as tmp:
        out = Path(tmp) / "all.f32"
        found = candle_boost.guesses(path, bars, out, timeout=timeout)
        return np.fromfile(out, dtype="<f4").reshape(len(bars), int(found["horizon"]) * 3, 3)


def _with_out_of_fold(symbol: str, guesses: np.ndarray, bars: np.ndarray) -> np.ndarray:
    """The bars the model trained on take their out-of-fold guesses, matched by time (the store may have grown since)."""
    instrument = m5store.instrument(symbol)
    oof = candle_boost.run_dir(instrument) / "oof.f32"
    meta = json.loads(oof.with_suffix(".json").read_text(encoding="utf-8"))
    covered = int(meta["bars"])
    stored = np.array(m5store.load(symbol), dtype=np.float64).reshape(-1, 6)
    if covered > len(stored) or float(stored[covered - 1, 0]) != float(meta["last_time"]):
        raise RuntimeError("riwayat M5 berubah sejak tebakan out-of-fold dibuat: latihan otomatis membuatnya lagi")
    held = np.fromfile(oof, dtype="<f4").reshape(covered, guesses.shape[1], 3)
    pos = np.searchsorted(bars[:, 0], stored[:covered, 0])
    hit = (pos < len(bars)) & (bars[np.minimum(pos, len(bars) - 1), 0] == stored[:covered, 0])
    guesses[pos[hit]] = held[hit]
    return guesses


# ── the table ────────────────────────────────────────────────────────────────
def _closed_bars(symbol: str, backend: Any, now: float) -> list[dict[str, float]]:
    """Every M5 bar the memory was built from, less the one still forming."""
    rows = memory.history_m5(symbol, backend)
    cut = len(rows)
    while cut and rows[cut - 1]["t"] + M5_SECONDS > now:
        cut -= 1
    return rows[:cut]


def _array(rows: list[dict[str, float]]) -> np.ndarray:
    return np.array([[b["t"], b["o"], b["h"], b["l"], b["c"], b.get("v", 0.0)] for b in rows], dtype=np.float64).reshape(-1, 6)


def _cache_path(symbol: str) -> Path:
    return folder() / f"candle-features-{m5store.instrument(symbol)}.npz"


def _load(symbol: str, sig: str) -> Table | None:
    with contextlib.suppress(OSError, ValueError, KeyError), np.load(_cache_path(symbol), allow_pickle=False) as saved:
        if str(saved["sig"]) == sig:
            return Table(saved["t"], saved["f"], saved["unit"])
    return None


def _save(symbol: str, sig: str, table: Table) -> None:
    path = _cache_path(symbol)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp.npz")
    np.savez(tmp, t=table.t, f=table.f, unit=table.unit, sig=np.array(sig))
    tmp.replace(path)


def _resume_at(cached: Table, rows: list[dict[str, float]]) -> int | None:
    """Where in ``rows`` the bars after the cached table begin; None when the table does not fit these bars (the history grew at the
    front, or the table's last bar is not among them)."""
    if not len(cached.t) or rows[0]["t"] < cached.t[0]:
        return None
    times = np.fromiter((b["t"] for b in rows), dtype=np.float64, count=len(rows))
    at = int(np.searchsorted(times, cached.t[-1]))
    return at + 1 if at < len(times) and times[at] == cached.t[-1] else None


def table(symbol: str, backend: Any = None, *, build: bool = True, now: float | None = None) -> Table:
    """The guesses of every closed M5 bar. A cached table grows by the bars that came since; one that is missing (or that the bars no longer
    fit) is built whole, which takes a while: with ``build`` False that raises ``NotReady`` instead, and so does a build someone else is
    running (a live row must not wait for it)."""
    sig = signature(symbol)
    if sig is None:
        raise NotReady("belum ada model candle dengan tebakan out-of-fold")
    rows = _closed_bars(symbol, backend, memory.bar_now(backend, symbol) if now is None else now)
    if len(rows) < candle_boost.WARMUP_BARS + 2:
        raise NotReady("bar M5 terlalu sedikit")
    path = candle_boost.model_path(m5store.instrument(symbol))
    if not _lock.acquire(blocking=build):
        raise NotReady("tabel fitur candle sedang dibuat")
    try:
        cached = _load(symbol, sig)
        resume = _resume_at(cached, rows) if cached is not None else None
        if cached is not None and resume is not None:
            if resume >= len(rows):
                return cached
            lo = max(0, resume - CONTEXT_BARS)
            tail = _array(rows[lo:])
            fresh = kinds(_model_guesses(path, tail, 120.0))[resume - lo:]
            grown = Table(np.concatenate([cached.t, tail[resume - lo:, 0]]), np.vstack([cached.f, fresh]),
                          np.concatenate([cached.unit, m5_unit(tail)[resume - lo:]]))
            _save(symbol, sig, grown)
            return grown
        if not build:
            raise NotReady("tabel fitur candle belum dibuat")
        bars = _array(rows)
        built = Table(bars[:, 0].copy(), kinds(_with_out_of_fold(symbol, _model_guesses(path, bars), bars)), m5_unit(bars))
        _save(symbol, sig, built)
        return built
    finally:
        _lock.release()


def rows(symbol: str, times: np.ndarray, atr: np.ndarray, backend: Any = None, *, build: bool = True,
         now: float | None = None) -> np.ndarray:
    """``NAMES`` for rows decided at ``times`` (the closing time of each row's bar), scaled to ``atr`` (each row's ATR in price units).
    A row with no M5 bar of its own gets zeros. Raises ``NotReady`` when the table cannot be had."""
    found = table(symbol, backend, build=build, now=now)
    times, atr = np.asarray(times, dtype=np.float64), np.asarray(atr, dtype=np.float64)
    wanted = times - M5_SECONDS
    at = np.searchsorted(found.t, wanted)
    safe = np.minimum(at, len(found.t) - 1)
    hit = (at < len(found.t)) & (found.t[safe] == wanted) & np.isfinite(found.unit[safe]) & (atr > 0)
    scale = np.where(hit, found.unit[safe] / np.where(atr > 0, atr, 1.0), 0.0)
    out = np.zeros((len(times), len(NAMES)), dtype=np.float32)
    out[:, 0] = scale
    raw = np.where(hit[:, None], found.f[safe], 0.0)
    for j, name in enumerate(NAMES[1:]):
        out[:, j + 1] = raw[:, j] * (scale if name.split("_")[1] in SCALED else 1.0)
    return np.nan_to_num(out, nan=0.0, posinf=0.0, neginf=0.0)


def warm_in_background(symbol: str, backend: Any = None) -> bool:
    """Build or extend the table on a thread (the live path may not wait for a whole table); False when one is already being built."""
    if not _lock.acquire(blocking=False):
        return False
    _lock.release()

    def work() -> None:
        with contextlib.suppress(Exception):
            table(symbol, backend, build=True)

    threading.Thread(target=work, name="candle-features", daemon=True).start()
    return True


__all__ = ["HORIZONS", "KINDS", "NAMES", "NotReady", "PREFIX", "enabled", "kinds", "m5_unit", "rows", "signature", "table",
           "warm_in_background"]
