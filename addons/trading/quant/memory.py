"""Trading memory: every closed bar, what was known when it closed, and what every possible trade did next.

This is what the Rust learner (``rust_trader``) and the council (``market_view``) read. One row per closed bar of the
chosen timeframe (M15, M30, H1 or H4, built from the EA's M5 bars):

* **What was known** (``feature_matrix``), about 110 numbers:
  - the last three candles' body, wicks and range, in ATR;
  - moves over 1 to 55 bars, distances to EMAs 9 to 200 and their slopes;
  - RSI, stochastic %K and %D, the MACD histogram, Bollinger, and volatility now against before;
  - the 20, 50 and 100-bar highs and lows, the day's open, high and low, and yesterday's;
  - the fourteen measurements of ``confluence`` (momentum, Kalman slope, VWAP, Hurst, variance
    ratio, autocorrelation, entropy...);
  - tick volume, the hour and the weekday, and which sessions are open;
  - high-impact news for the symbol's currencies: hours to the next one, hours since the last,
    how many are near (from the calendar archive, flagged when the archive does not reach back
    that far);
  - the spread and the news mood when a live run recorded them.
  - price levels (``levels``): the place against the daily pivot and the Camarilla band, how much
    of the last swing leg has been retraced and the distance to the nearest Fibonacci level, and
    the room to the nearest confluence zone above and below;
  - the market's clocks (``cycles``): the New York clock, hours into the London and New York
    opens, closeness to the rollover, place in the month, the moon;
  - what the coming hour did on earlier days (drift and width), and the phase and strength of the
    strongest cycle in the last 128 bars.
  - the daily memory (``daily``, ``dl_``, only when a D1 export is in ``data/bars``): the trend, volatility rank,
    channel, variance ratio and the daily HMM regime of the closed days, and how much of the day's range is used.
  - the regime (``regime``, ``rg_``): ADX and its slope, +DI against -DI, the Kalman surprise and the
    pullback before it, the day's VWAP, the slow trend, the hidden state of the three-state HMM
    (trend, sideways, high volatility), and the M5 quant model's own score and entry rule.
* **What happened** (``outcomes``): for each of 24 plans (buy or sell, stop 1, 1.5 or 2 ATR,
  target 1, 1.5, 2 or 3 ATR), entered at the bar's close at the ask (buy) or bid (sell),
  whether the target or the stop was touched first within the hold. The order is read from the
  M5 bars inside, and when both fall in one M5 bar the stop counts, so the memory never
  flatters a plan. A plan that touches neither closes at the end of the hold, and its result
  is kept in ATR.

Rows whose future is not complete yet are kept without an outcome. They are the "now" the model
is asked about, and they get their outcome on a later build.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import math
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import (
    confluence,
    cycles,
    daily,
    freedata,
    levels,
    m5store,
    regime,
    sessions,
    ticks,
)
from brain.utils.logger import get_logger

logger = get_logger(__name__)

BASE_SECONDS = 300
DAY_S, WEEK_S = 86400, 7 * 86400
TIMEFRAMES = {"M15": 900, "M30": 1800, "M45": 2700, "H1": 3600, "H4": 14400, "D1": DAY_S, "W1": WEEK_S}
HOLD_BARS = {"M15": 16, "M30": 12, "M45": 10, "H1": 8, "H4": 6, "D1": 5, "W1": 4}      # how long a plan may run before it is closed
SLOW_HOLD_DAYS = {"D1": 5, "W1": 20}       # the same hold in trading days: these two are built from daily bars, M5 does not reach back far enough
MONDAY = 4 * DAY_S                         # the first Monday after 1970-01-01 (a Thursday): a weekly bar starts on Monday
FLAT_DAY = 0.001                           # a futures day with less range than this share of the price was not recorded properly
SL_GRID = (1.0, 1.5, 2.0)
TP_GRID = (1.0, 1.5, 2.0, 3.0)
PLANS: tuple[tuple[int, float, float], ...] = tuple((side, sl, tp) for side in (1, -1) for sl in SL_GRID for tp in TP_GRID)
REFERENCE = (1.5, 2.0)          # the plan the condition tables describe
TP, SL, TIMEOUT = 0, 1, 2
WARMUP = 120                    # bars before the first row: EMA 100, 100-bar range, regime windows
BASE_KEEP = 200_000             # M5 bars read at most (about two years)
# TRADING_BRAIN_DIR moves the live context (the folder keeps the name it had when the numpy brain lived there)
FOLDER = Path(os.getenv("TRADING_BRAIN_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "brain")
SESSION_KEYS = ("sydney", "tokyo", "london", "newyork")


def plan_name(plan: int) -> str:
    """A plan's short name, such as "buy SL1.5/TP2"."""
    side, sl, tp = PLANS[plan]
    return f"{'buy' if side > 0 else 'sell'} SL{sl:g}/TP{tp:g}"


def bar_start(t: float, seconds: int) -> float:
    """When the bar holding ``t`` began, on the bars' own clock."""
    shift = MONDAY if seconds == WEEK_S else 0
    return float((t - shift) // seconds * seconds + shift)


def hold_seconds(timeframe: str) -> float:
    """How long a plan may run on the wall clock. Five trading days are a week."""
    return float(WEEK_S if timeframe == "D1" else HOLD_BARS[timeframe] * TIMEFRAMES[timeframe])


def decide_within(timeframe: str) -> float:
    """How long after a bar closed it may still be decided. A day and a week close while the market pauses, and trading starts
    again an hour later."""
    return 3 * 3600.0 if timeframe in SLOW_HOLD_DAYS else 900.0


def resample(bars: list[dict[str, float]], seconds: int, now: float) -> list[dict[str, float]]:
    """Group shorter bars into ``seconds`` bars, keeping only the ones that have closed by ``now``."""
    out: list[dict[str, float]] = []
    for b in bars:
        t = bar_start(float(b["t"]), seconds)
        if out and out[-1]["t"] == t:
            last = out[-1]
            last.update(h=max(last["h"], b["h"]), l=min(last["l"], b["l"]), c=b["c"], v=last["v"] + b.get("v", 0))
        else:
            out.append({"t": t, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": float(b.get("v", 0))})
    while out and out[-1]["t"] + seconds > now:
        out.pop()
    return out


def daily_history(symbol: str, base: list[dict[str, float]]) -> list[dict[str, float]]:
    """Every day known for the symbol, oldest first, today's unfinished one included: the saved D1 file, the days after it built from
    the M5 bars, and for gold the futures' days before it, scaled to meet the first saved day so the seam is no jump."""
    days = {b["t"]: b for b in daily.load(symbol)}
    last = max(days, default=0.0)
    built = resample(base, DAY_S, math.inf)
    days.update({b["t"]: b for b in (built if days else built[1:]) if b["t"] > last})       # the first built day may have begun halfway
    if days and m5store.instrument(symbol) == "XAUUSD":
        first = min(days)
        futures = [{"t": float(t), "o": o, "h": h, "l": low, "c": c, "v": float(v)} for t, o, h, low, c, v in freedata.read_bars(freedata.yahoo_path("gold_fut"))
                   if c > 0 and (h - low) / c >= FLAT_DAY]
        before = [b for b in futures if b["t"] // DAY_S < first // DAY_S]
        seam = next((b for b in futures if b["t"] // DAY_S >= first // DAY_S), None)
        if before and seam is not None and abs(seam["t"] - first) <= 5 * DAY_S:
            scale = days[first]["c"] / seam["c"]
            days.update({b["t"] // DAY_S * DAY_S: {"t": b["t"] // DAY_S * DAY_S, **{k: b[k] * scale for k in "ohlc"}, "v": b["v"]} for b in before})
    return [days[t] for t in sorted(days)]


def closed_bars(symbol: str, timeframe: str, base: list[dict[str, float]], now: float) -> list[dict[str, float]]:
    """The closed bars of a timeframe: from M5, or from every day known for D1 and W1."""
    return resample(daily_history(symbol, base) if timeframe in SLOW_HOLD_DAYS else base, TIMEFRAMES[timeframe], now)


HISTORY_TTL_S = 20.0
_history_cache: dict[tuple[str, int, str], tuple[float, list[dict[str, float]]]] = {}
_history_lock = threading.Lock()
_history_reading: dict[tuple[str, int, str], threading.Lock] = {}


def history_m5(symbol: str, backend: Any = None, folder: Path | None = None) -> list[dict[str, float]]:
    """Every M5 bar known for the symbol: the ones saved on disk since recording began, plus the backend's.

    Kept for ``HISTORY_TTL_S``: the page, the council and the trainer all ask, and a new M5 bar
    only comes every five minutes.
    """
    key = (symbol, id(backend), str(folder))
    with _history_lock:
        reading = _history_reading.setdefault(key, threading.Lock())
    with reading:                      # a second caller waits for the first read instead of reading again
        with _history_lock:
            cached = _history_cache.get(key)
            if cached and _clock() - cached[0] < HISTORY_TTL_S:
                return cached[1]
        bars = _read_history(symbol, backend, folder)
        with _history_lock:
            _history_cache[key] = (_clock(), bars)
            if len(_history_cache) > 32:
                old = next(iter(_history_cache))
                _history_cache.pop(old)
                _history_reading.pop(old, None)
        return bars


def _clock() -> float:
    return time.monotonic()


# ── the broker's clock ──────────────────────────────────────────────────
CLOCK_STEP_S = 1800             # server clocks sit a whole half hour away from UTC
CLOCK_MAX_S = 14 * 3600
CLOCK_FRESH_S = 300             # a quote without its arrival time tells the server time only while it is this new


def clock_offset(backend: Any = None, symbol: str | None = None, now: float | None = None) -> float:
    """Seconds from the wall clock (UTC) to the clock the broker stamps its quotes and bars with.

    MT4 and MT5 stamp both in server time (MetaQuotes-Demo: UTC+2, UTC+3 in the European summer). Compared with a wall-clock
    "now", the newest hours of bars looked unfinished, so every live view read the past. The MT4 bridge notes when each quote
    arrived (``seen``) and the EA sends a quote only when it changes, stamped with the server time of that moment, so
    ``time - seen`` is the offset even on a weekend. A quote without ``seen`` is measured against ``now`` while it is fresh.
    Without either: the rule found when the proxy history was aligned (``freedata.clock_rule``)."""
    now = time.time() if now is None else now
    if backend is not None and symbol:
        with contextlib.suppress(Exception):
            tick = backend.tick(symbol)
            seen = tick.get("seen")
            raw = float(tick["time"]) - (float(seen) if seen else now)
            step = round(raw / CLOCK_STEP_S) * CLOCK_STEP_S
            if abs(step) <= CLOCK_MAX_S and (seen or abs(raw - step) <= CLOCK_FRESH_S):
                return float(step)
    return float(freedata.server_offset(now, freedata.clock_rule()))


def bar_now(backend: Any = None, symbol: str | None = None, now: float | None = None) -> float:
    """``now`` (the wall clock by default) on the broker's clock: the moment to compare bar times with."""
    now = time.time() if now is None else now
    return now + clock_offset(backend, symbol, now)


def store_enabled() -> bool:
    return os.getenv("TRADING_BRAIN_STORE", "on").strip().lower() not in ("off", "0", "false", "no")


def _read_history(symbol: str, backend: Any, folder: Path | None) -> list[dict[str, float]]:
    """The M5 store (every bar the terminal kept, ``m5store``), then the recorded bars, then the live backend: the
    newest source wins a bar. A run with its own ``folder`` (a test, a simulation) reads only that folder."""
    merged: dict[float, dict[str, float]] = {}
    if folder is None and store_enabled():
        for t, o, h, low, c, v in m5store.load(symbol):
            merged[float(t)] = {"t": float(t), "o": o, "h": h, "l": low, "c": c, "v": float(v)}
    merged.update({b["t"]: b for b in ticks.load_saved_series(symbol, "M5", folder)})
    if backend is not None:
        try:
            for b in backend.rates(symbol, "M5", 6000):
                merged[float(b["t"])] = {"t": float(b["t"]), "o": float(b["o"]), "h": float(b["h"]), "l": float(b["l"]),
                                         "c": float(b["c"]), "v": float(b.get("v", 0))}
        except Exception:  # noqa: BLE001 - the saved history alone is still a memory
            pass
    return [merged[t] for t in sorted(merged)][-BASE_KEEP:]


# ── small numeric helpers ────────────────────────────────────────────────────
def _ema(x: np.ndarray, period: int) -> np.ndarray:
    alpha = 2.0 / (period + 1)
    out = np.empty_like(x)
    acc = x[0]
    for i, value in enumerate(x):
        acc = alpha * value + (1 - alpha) * acc
        out[i] = acc
    return out


def _roll(x: np.ndarray, window: int, fn: Any) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if len(x) >= window:
        out[window - 1:] = fn(np.lib.stride_tricks.sliding_window_view(x, window), axis=1)
    return out


def _lag(x: np.ndarray, k: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = x[:-k]
    return out


def wilder_atr(h: np.ndarray, lo: np.ndarray, c: np.ndarray, n: int = 14) -> np.ndarray:
    prev = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h - lo, np.maximum(np.abs(h - prev), np.abs(lo - prev)))
    out = np.empty_like(tr)
    acc = tr[0]
    for i, value in enumerate(tr):
        acc = value if i == 0 else acc + (value - acc) / n
        out[i] = acc
    result: np.ndarray = np.maximum(out, 1e-12)
    return result


# ── what was known ───────────────────────────────────────────────────────────
@dataclass
class NewsIndex:
    """High and medium-impact events for some currencies, and the spans the archive covers."""

    high: np.ndarray
    medium: np.ndarray
    coverage: list[tuple[float, float]]

    @classmethod
    def of(cls, archive: dict[str, Any] | None, currencies: list[str]) -> NewsIndex:
        events = (archive or {}).get("events", [])
        wanted = set(currencies)
        pick = [e for e in events if not wanted or str(e.get("currency", "")).upper() in wanted]
        high = np.array(sorted(float(e["time"]) for e in pick if e.get("impact") == "high"))
        medium = np.array(sorted(float(e["time"]) for e in pick if e.get("impact") == "medium"))
        return cls(high, medium, [(float(a), float(b)) for a, b in (archive or {}).get("coverage", [])])

    def known(self, t: np.ndarray) -> np.ndarray:
        out = np.zeros(len(t), dtype=bool)
        for start, end in self.coverage:
            out |= (t >= start) & (t <= end)
        return out


def _hours_to(times: np.ndarray, t: np.ndarray, *, after: bool, cap: float = 24.0) -> np.ndarray:
    if not len(times):
        return np.full(len(t), cap)
    if after:
        k = np.searchsorted(times, t, side="left")
        nxt = np.where(k < len(times), times[np.minimum(k, len(times) - 1)], np.inf)
        ahead: np.ndarray = np.minimum((nxt - t) / 3600.0, cap)
        return ahead
    k = np.searchsorted(times, t, side="right") - 1
    prv = np.where(k >= 0, times[np.maximum(k, 0)], -np.inf)
    since: np.ndarray = np.minimum((t - prv) / 3600.0, cap)
    return since


def _count_between(times: np.ndarray, start: np.ndarray, end: np.ndarray) -> np.ndarray:
    if not len(times):
        return np.zeros(len(start))
    return (np.searchsorted(times, end, side="right") - np.searchsorted(times, start, side="left")).astype(float)


_session_cache: dict[int, tuple[float, ...]] = {}


def _session_flags(t: float) -> tuple[float, ...]:
    hour = int(t // 3600)
    if hour not in _session_cache:
        open_now = set(sessions.active(hour * 3600.0 + 1800.0))
        _session_cache[hour] = tuple(float(k in open_now) for k in SESSION_KEYS)
        if len(_session_cache) > 200_000:
            _session_cache.clear()
    return _session_cache[hour]


def feature_matrix(bars: list[dict[str, float]], seconds: int, *, news: NewsIndex | None = None,
                   context: dict[int, dict[str, float]] | None = None, spread: float = 0.0,
                   daily_bars: list[dict[str, float]] | None = None, macro: dict[str, np.ndarray] | None = None
                   ) -> tuple[np.ndarray, list[str]]:
    """One row per bar of what was known at its close; columns named by the second value."""
    n = len(bars)
    o = np.array([b["o"] for b in bars], dtype=float)
    h = np.array([b["h"] for b in bars], dtype=float)
    lo = np.array([b["l"] for b in bars], dtype=float)
    c = np.array([b["c"] for b in bars], dtype=float)
    v = np.array([b.get("v", 0.0) for b in bars], dtype=float)
    t_close = np.array([b["t"] for b in bars], dtype=float) + seconds
    atr = wilder_atr(h, lo, c)
    atr100 = _roll(atr, 100, np.mean)
    cols: dict[str, np.ndarray] = {}

    def candle(k: int) -> None:
        oo, hh, ll, cc = (_lag(x, k) if k else x for x in (o, h, lo, c))
        a = _lag(atr, k) if k else atr
        cols[f"c{k}_body"] = (cc - oo) / a
        cols[f"c{k}_upper"] = (hh - np.maximum(oo, cc)) / a
        cols[f"c{k}_lower"] = (np.minimum(oo, cc) - ll) / a
        cols[f"c{k}_range"] = (hh - ll) / a

    for k in (0, 1, 2):
        candle(k)
    for k in (1, 2, 3, 5, 8, 13, 21, 34, 55):
        cols[f"ret_{k}"] = (c - _lag(c, k)) / atr / math.sqrt(k)
    r = np.diff(c, prepend=c[0])
    cols["vol_atr_ratio"] = atr / atr100 - 1
    cols["vol_std_ratio"] = _roll(r, 10, np.std) / np.maximum(_roll(r, 50, np.std), 1e-12) - 1
    cols["vol_range_ratio"] = (h - lo) / np.maximum(_roll(h - lo, 20, np.mean), 1e-12) - 1
    emas = {p: _ema(c, p) for p in (9, 21, 50, 100, 200)}
    for p, e in emas.items():
        cols[f"ema{p}_dist"] = (c - e) / atr
    cols["ema21_slope"] = (emas[21] - _lag(emas[21], 5)) / atr
    cols["ema50_slope"] = (emas[50] - _lag(emas[50], 10)) / atr
    cols["ema9_21"] = (emas[9] - emas[21]) / atr
    cols["ema50_200"] = (emas[50] - emas[200]) / atr
    rsi7, rsi14 = confluence._rsi(c, 7), confluence._rsi(c, 14)
    cols["rsi7"] = (rsi7 - 50) / 50
    cols["rsi14"] = (rsi14 - 50) / 50
    hi14, lo14 = _roll(h, 14, np.max), _roll(lo, 14, np.min)
    cols["stoch14"] = (c - lo14) / np.maximum(hi14 - lo14, 1e-12) * 2 - 1
    cols["stoch_d"] = _roll(cols["stoch14"], 3, np.mean)                  # %D: the three-bar average of %K
    macd = _ema(c, 12) - _ema(c, 26)
    cols["macd_hist"] = (macd - _ema(macd, 9)) / atr
    for w in (20, 50, 100):
        top, bottom = _roll(h, w, np.max), _roll(lo, w, np.min)
        cols[f"hi{w}_dist"] = (c - top) / atr
        cols[f"lo{w}_dist"] = (c - bottom) / atr
    cols["place20"] = (c - _roll(lo, 20, np.min)) / np.maximum(_roll(h, 20, np.max) - _roll(lo, 20, np.min), 1e-12) * 2 - 1
    cols["vol_z"] = np.log1p(v) - _roll(np.log1p(v), 50, np.mean)

    # the day: its open, high and low so far, and yesterday's high, low and close (UTC days)
    day_open, day_hi, day_lo = np.empty(n), np.empty(n), np.empty(n)
    prev_hi, prev_lo, prev_c = np.full(n, np.nan), np.full(n, np.nan), np.full(n, np.nan)
    day = -1
    y_hi = y_lo = y_c = math.nan
    cur_open = cur_hi = cur_lo = 0.0
    for i in range(n):
        d = int(bars[i]["t"] // 86400)
        if d != day:
            if day >= 0:
                y_hi, y_lo, y_c = cur_hi, cur_lo, c[i - 1]
            day, cur_open, cur_hi, cur_lo = d, o[i], h[i], lo[i]
        cur_hi, cur_lo = max(cur_hi, h[i]), min(cur_lo, lo[i])
        day_open[i], day_hi[i], day_lo[i] = cur_open, cur_hi, cur_lo
        prev_hi[i], prev_lo[i], prev_c[i] = y_hi, y_lo, y_c
    cols["day_open_dist"] = (c - day_open) / atr
    cols["day_hi_dist"] = (c - day_hi) / atr
    cols["day_lo_dist"] = (c - day_lo) / atr
    cols["prev_hi_dist"] = (c - prev_hi) / atr
    cols["prev_lo_dist"] = (c - prev_lo) / atr
    cols["prev_close_dist"] = (c - prev_c) / atr

    conf = confluence.matrix(bars)
    for j, name in enumerate(confluence.NAMES):
        cols[f"m_{name}"] = conf[:, j]

    utc = [dt.datetime.fromtimestamp(t, dt.UTC) for t in t_close]
    hour = np.array([u.hour + u.minute / 60 for u in utc])
    dow = np.array([u.weekday() for u in utc], dtype=float)
    cols["hour_sin"], cols["hour_cos"] = np.sin(hour / 24 * 2 * math.pi), np.cos(hour / 24 * 2 * math.pi)
    cols["dow_sin"], cols["dow_cos"] = np.sin(dow / 7 * 2 * math.pi), np.cos(dow / 7 * 2 * math.pi)
    flags = np.array([_session_flags(t) for t in t_close])
    for j, key in enumerate(SESSION_KEYS):
        cols[f"s_{key}"] = flags[:, j]
    cols["s_overlap"] = (flags.sum(axis=1) >= 2).astype(float)

    idx = news or NewsIndex(np.array([]), np.array([]), [])
    known = idx.known(t_close)
    hours_next = _hours_to(idx.high, t_close, after=True)
    hours_prev = _hours_to(idx.high, t_close, after=False)
    cols["news_known"] = known.astype(float)
    cols["news_next_h"] = np.where(known, hours_next / 24, 1.0)
    cols["news_prev_h"] = np.where(known, hours_prev / 24, 1.0)
    cols["news_high_4h"] = np.where(known, _count_between(idx.high, t_close, t_close + 4 * 3600), 0.0)
    cols["news_high_past2h"] = np.where(known, _count_between(idx.high, t_close - 2 * 3600, t_close), 0.0)
    cols["news_medium_4h"] = np.where(known, _count_between(idx.medium, t_close, t_close + 4 * 3600), 0.0)

    ctx = context or {}
    live = np.array([float(int(t) in ctx) for t in t_close])
    cols["live_context"] = live
    cols["spread_atr"] = np.array([ctx.get(int(t), {}).get("spread", spread) for t in t_close]) / atr
    cols["mood"] = np.array([ctx.get(int(t), {}).get("mood", 0.0) for t in t_close])
    cols["fear_greed"] = np.array([ctx.get(int(t), {}).get("fear_greed", 0.0) for t in t_close])

    # levels (lv_), the market's clocks (tm_), seasonality and the cycle (cy_), the regime (rg_): the learner
    # tries its settings with and without each group (``rust_trader.VARIANTS``)
    extra: dict[str, np.ndarray] = {}
    extra.update(levels.feature_columns(bars, atr))
    extra.update(cycles.clock_columns(t_close))
    extra.update(cycles.seasonal_columns(bars, seconds, atr))
    extra.update(cycles.cycle_columns(c))
    extra.update(regime.regime_columns(bars, atr, seconds))     # rg_: ADX, DI, Kalman, HMM state, the quant rule
    if daily_bars:                  # dl_: the D1 history, only the days closed by each bar's close
        extra.update(daily.feature_columns(daily_bars, t_close, c, day_hi, day_lo, key=("fm", len(daily_bars), daily_bars[-1]["t"])))
    if macro:                       # mc_: real yields, dollar, VIX, S&P and gold positioning as they were public then
        extra.update(macro)
    for name, col in extra.items():        # not known yet (no swing confirmed, no full cycle window) reads as neutral
        cols[name] = np.where(np.isfinite(col), col, 0.0)

    names = list(cols)
    with np.errstate(invalid="ignore", divide="ignore"):
        x = np.column_stack([cols[k] for k in names]).astype(float)
    x[~np.isfinite(x)] = np.nan
    return np.clip(x, -8, 8), names


# ── what happened ───────────────────────────────────────────────────────────
def outcomes(bars: list[dict[str, float]], base: list[dict[str, float]], seconds: int, hold: int, spread: float,
             width: int = 0) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """For each bar and plan: TP, SL or TIMEOUT first, the result in ATR, and whether the future is complete. ``width``: how many
    ``base`` bars the hold takes, when they are not M5."""
    n, plans = len(bars), len(PLANS)
    cls = np.full((n, plans), -1, dtype=np.int8)
    res = np.zeros((n, plans), dtype=np.float32)
    done = np.zeros(n, dtype=bool)
    if not n or not base:
        return cls, res, done
    bt = np.array([b["t"] for b in base])
    bh = np.array([b["h"] for b in base])
    bl = np.array([b["l"] for b in base])
    bc = np.array([b["c"] for b in base])
    h = np.array([b["h"] for b in bars])
    lo = np.array([b["l"] for b in bars])
    c = np.array([b["c"] for b in bars])
    atr = wilder_atr(h, lo, c)
    width = width or hold * max(1, seconds // BASE_SECONDS)
    starts = np.searchsorted(bt, np.array([b["t"] for b in bars]) + seconds, side="left")
    done[:] = starts + width <= len(bt)
    rows = np.flatnonzero(done)
    if not len(rows):
        return cls, res, done
    # every bar's path at once: the lowest low and the highest high reached after each M5 bar of the hold
    path = starts[rows, None] + np.arange(width)
    neg_low = -np.minimum.accumulate(bl[path], axis=1)
    high_path = np.maximum.accumulate(bh[path], axis=1)
    last = bc[starts[rows] + width - 1]
    a, close = atr[rows], c[rows]

    def first(reached: np.ndarray) -> np.ndarray:
        """The first M5 bar of the hold where the level was reached (both paths only grow), or ``width``: never."""
        return np.where(reached.any(axis=1), reached.argmax(axis=1), width)

    for p, (side, sl, tp) in enumerate(PLANS):
        if side > 0:
            entry = close + spread                                         # bought at the ask, sold at the bid
            hit_sl = first(neg_low >= (-(entry - sl * a))[:, None])
            hit_tp = first(high_path >= (entry + tp * a)[:, None])
            exit_r = (last - entry) / a
        else:
            entry = close                                                  # sold at the bid, bought back at the ask
            hit_sl = first(high_path >= (entry + sl * a - spread)[:, None])
            hit_tp = first(neg_low >= (-(entry - tp * a - spread))[:, None])
            exit_r = (entry - last - spread) / a
        stop = (hit_sl < width) & (hit_sl <= hit_tp)                       # both in one M5 bar: the stop counts
        target = ~stop & (hit_tp < width)
        cls[rows, p] = np.where(stop, SL, np.where(target, TP, TIMEOUT))
        res[rows, p] = np.where(stop, -sl, np.where(target, tp, exit_r))
    return cls, res, done


# ── live context recorded by the simulation ─────────────────────────────────
_context_lock = threading.Lock()


def _context_path(symbol: str, timeframe: str, folder: Path | None = None) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in symbol)[:32]
    return (folder or FOLDER) / f"{safe}-{timeframe}-context.jsonl"


def record_context(symbol: str, timeframe: str, decided_at: float, *, spread: float, mood: float = 0.0,
                   fear_greed: float | None = None, folder: Path | None = None) -> None:
    """Keep what a live run saw at a bar's close: the spread and the news mood. Training joins it later."""
    seconds = TIMEFRAMES[timeframe]
    row = {"t": int(bar_start(decided_at, seconds)), "spread": round(float(spread), 8), "mood": round(float(mood), 4),
           "fear_greed": round((float(fear_greed) - 50) / 50, 4) if fear_greed is not None else 0.0}
    path = _context_path(symbol, timeframe, folder)
    with _context_lock:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row) + "\n")
        except OSError as exc:      # the bar is still traded; only its spread and mood are missing from later training
            logger.warning(f"[memory] {symbol} {timeframe}: could not keep the live context of a bar: {exc}")


def load_context(symbol: str, timeframe: str, folder: Path | None = None) -> dict[int, dict[str, float]]:
    out: dict[int, dict[str, float]] = {}
    try:
        text = _context_path(symbol, timeframe, folder).read_text(encoding="utf-8")
    except OSError:
        return out
    for line in text.splitlines():
        try:
            row = json.loads(line)
            out[int(row["t"])] = {k: float(row.get(k, 0.0)) for k in ("spread", "mood", "fear_greed")}
        except (ValueError, KeyError, TypeError):
            continue
    return out


# ── the dataset ─────────────────────────────────────────────────────────────
@dataclass
class Dataset:
    symbol: str
    timeframe: str
    x: np.ndarray                     # (rows, features), NaN where a measurement had no history yet
    names: list[str]
    times: np.ndarray                 # the moment each row was decided: its bar's close
    cls: np.ndarray                   # (rows, plans): TP, SL, TIMEOUT, or -1 with no outcome yet
    result: np.ndarray                # (rows, plans): the plan's result in ATR
    labelled: np.ndarray              # (rows,) bool
    atr: np.ndarray
    close: np.ndarray
    spread: float
    hold: int
    base_bars: int
    info: dict[str, Any] = field(default_factory=dict)

    @property
    def rows(self) -> int:
        return len(self.times)


def build(symbol: str, timeframe: str, base: list[dict[str, float]], *, now: float, spread: float,
          archive: dict[str, Any] | None = None, currencies: list[str] | None = None,
          context: dict[int, dict[str, float]] | None = None) -> Dataset:
    """The memory for one symbol and timeframe from its M5 history."""
    if timeframe not in TIMEFRAMES:
        raise ValueError(f"timeframe: {', '.join(TIMEFRAMES)}")
    seconds, hold = TIMEFRAMES[timeframe], HOLD_BARS[timeframe]
    slow = SLOW_HOLD_DAYS.get(timeframe, 0)
    daily_bars = daily.load(symbol)
    if slow:
        base = daily_bars = [b for b in daily_history(symbol, base) if b["t"] + DAY_S <= now]
    bars = resample(base, seconds, now)
    news = NewsIndex.of(archive, currencies or [])
    macro = (freedata.macro_columns(np.array([b["t"] for b in bars], dtype=float) + seconds, symbol)
             if bars and freedata.uses_macro(symbol) else None)
    x, names = feature_matrix(bars, seconds, news=news, context=context, spread=spread, daily_bars=daily_bars, macro=macro)
    cls, res, done = outcomes(bars, base, seconds, hold, spread, slow)
    keep = slice(WARMUP, None)
    h = np.array([b["h"] for b in bars])
    lo = np.array([b["l"] for b in bars])
    c = np.array([b["c"] for b in bars])
    atr = wilder_atr(h, lo, c) if bars else np.array([])
    times = np.array([b["t"] for b in bars], dtype=float) + seconds
    known = news.known(times[keep]) if len(times) else np.array([], dtype=bool)
    return Dataset(symbol, timeframe, x[keep], names, times[keep], cls[keep], res[keep], done[keep], atr[keep], c[keep],
                   spread, hold, len(base),
                   info={"bars": len(bars), "news_events": int(len(news.high) + len(news.medium)),
                         "news_known_rows": int(known.sum()),
                         "live_rows": int(sum(1 for t in times[keep] if int(t) in (context or {})))})


__all__ = ["PLANS", "TIMEFRAMES", "HOLD_BARS", "bar_start", "closed_bars", "daily_history", "decide_within", "hold_seconds", "SL_GRID", "TP_GRID", "TP", "SL", "TIMEOUT", "Dataset", "build", "resample",
           "history_m5", "feature_matrix", "outcomes", "record_context", "load_context", "NewsIndex", "FOLDER", "REFERENCE"]
