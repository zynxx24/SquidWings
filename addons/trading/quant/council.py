"""Dewan 12 analis: twelve LLM seats vote on every closed bar, each from its own part of the evidence.

Every seat is the trading LLM (``llm_trader``) with a lens: the trend, a reversal, the price levels, the clock, the news, the
macro picture, the quant brain, the candle model, momentum, similar past moments, risk, and a skeptic. A seat reads the facts
of its lens only (``SEATS``), so twelve calls give twelve views rather than one view twelve times. A seat whose own facts are
missing (no candle model, no macro series, a brain that is not trained) is not asked.

The vote: ``net = sum(w * s * c) / sum(w)`` over the seats that answered, with s = +1 buy, -1 sell, 0 wait, c the seat's
confidence and w its weight. The council buys at ``net >= THRESHOLD``, sells at ``net <= -THRESHOLD`` and waits otherwise,
or when fewer than ``QUORUM`` seats answered.

Every round is followed on the M5 bars both ways: a virtual buy at the ask and a virtual sell at the bid, each with the
reference stop and target (``memory.REFERENCE``: 1.5 and 2 ATR) and the timeframe's hold (``memory.HOLD_BARS``). A seat earns
the result of the side it voted (a wait earns 0 R) and so does the council. The weights learn from that (Hedge): a seat's
weight is multiplied by ``exp(ETA * R)`` with R clipped to ``CLIP_R``, the weights are scaled back to a mean of 1, and a fixed
``SHARE`` is pulled to the mean so a seat that lost for a while can come back. A seat that did not answer is left alone.

The record is honest about chance: beside the council stand a coin (the mean of the buy and the sell), always buy and always
sell, on the same rounds. Real orders (auto trade mode "dewan") need the gate: ``GATE_TRADES`` closed council trades, and at
most ``GATE_MAX_LOSSES`` losses among the last ``GATE_TRADES``. There is no backtest on history: the model may know old
prices, so only rounds asked live count.

One round per bar, shared by the loop and the auto trade (``round_for_bar``), and the model calls per day are capped. The
rounds and the weights live in ``FOLDER/rounds-<symbol>-<timeframe>.json`` (the newest ``KEEP``), the settings in
``FOLDER/config.json``. ``TRADING_COUNCIL=off`` keeps the loop from starting.
"""

from __future__ import annotations

import bisect
import contextlib
import datetime as dt
import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import analyst, freedata, memory, riskmath, sessions
from addons.trading.quant import brain as brain_mod
from brain.utils.logger import get_logger

logger = get_logger(__name__)

FOLDER = Path(os.getenv("TRADING_COUNCIL_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "council")
KEEP = 500
ETA = 0.1                 # how fast a weight follows its seat's results
SHARE = 0.02              # the share of every weight pulled back to the mean after each scored round
CLIP_R = 2.0
THRESHOLD = 0.2           # the net vote a side needs
QUORUM = 8                # the seats that must answer for the council to take a side
WORKERS = 6               # model calls at once: four at once answered no slower than one alone (measured 2026-12-15)
SEAT_TIMEOUT_S = 150.0    # the least time a seat's model gets: a thinking model took 21 to 101 s per answer, more than
                          # the 25 s the per-bar simulation allows
STOP_ATR, TARGET_ATR = memory.REFERENCE
GATE_TRADES, GATE_MAX_LOSSES = 10, 3
MIN_BARS = 60
POLL_S = 15.0
GRACE_S = 10.0            # after a bar closes, so the EA has sent its last M5 bar
LATE_S = 600.0            # a bar that closed longer ago than this is passed (the loop started in the middle of a bar)
QUIET_S = 600.0           # no new quote for this long: the market is closed or the EA is not sending
RETRY_S = 60.0
CALLS_MIN, CALLS_MAX = 12, 2000
DEFAULTS: dict[str, Any] = {"enabled": False, "symbol": "", "timeframe": "H1", "max_calls_day": 360}
SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
SIDES = {"buy": 1, "sell": -1, "none": 0}
SIDE_WORDS = {"buy": "beli", "sell": "jual", "none": "tunggu"}

SEATS: tuple[dict[str, Any], ...] = (
    {"key": "tren", "label": "Tren", "facts": ("candles_long", "daily", "momentum"),
     "lens": "Trend follower. Trade with the bigger trend: the daily trend and the last 24 bars. Wait when the trend is flat "
             "or the two disagree."},
    {"key": "balik", "label": "Pembalikan", "facts": ("candles", "levels", "daily"),
     "lens": "Reversal trader. Look for a stretched move into a strong level with a rejection wick or a failed break. Fade "
             "only with that evidence: a strong trend without it is not a reversal."},
    {"key": "level", "label": "Level harga", "facts": ("levels", "candles_short"),
     "lens": "Support and resistance: pivots, Fibonacci, yesterday's range, round numbers and where they meet. Take the "
             "side with room to the next level of at least the target; wait in the middle of nothing."},
    {"key": "waktu", "label": "Waktu dan sesi", "facts": ("time", "candles_short"),
     "lens": "The clock: what this hour, weekday and session did before (only the tests that passed count), the phase of "
             "the day and the next market events. Wait when the clock says nothing."},
    {"key": "berita", "label": "Berita", "facts": ("news",),
     "lens": "News and the calendar: the mood of the news for this symbol and the high-impact releases ahead. Never take "
             "a side right before a high-impact release."},
    {"key": "makro", "label": "Makro", "facts": ("macro", "daily"),
     "lens": "Macro: real yields, breakevens, the dollar, VIX, stocks and futures positioning. For gold, rising real yields "
             "and a rising dollar weigh on it, fear (VIX up, stocks down) supports it."},
    {"key": "kuant", "label": "Kuant", "facts": ("brain", "plan_math"),
     "lens": "Quant: the neural brain's chances and expected value for each plan, and its exam on days it never saw. "
             "Trust its numbers only when the exam passed; otherwise wait."},
    {"key": "candle", "label": "Model candle", "facts": ("candle_model",),
     "lens": "The candle model's forecast of the next hour of M5 candles. Take a side from it only when its exam says the "
             "direction has an edge; otherwise wait."},
    {"key": "momentum", "label": "Momentum", "facts": ("momentum", "candles"),
     "lens": "Momentum: the move over several spans in ATR, RSI and the distance from the averages. Ride strong momentum "
             "that is not stretched yet; wait when it fades."},
    {"key": "sejarah", "label": "Sejarah mirip", "facts": ("history",),
     "lens": "History: what happened after the most similar past moments, and how the reference plan went in this "
             "session, hour, weekday and regime. Take the side the past clearly favoured; wait when it is mixed."},
    {"key": "risiko", "label": "Manajer risiko", "facts": ("levels", "plan_math", "risk_news"),
     "lens": "Risk manager: is the stop worth the target now, with the room to the next levels, the spread and news risk? "
             "Take a side only when the risk is clearly acceptable and the facts favour that side."},
    {"key": "skeptis", "label": "Pembantah", "facts": ("candles_short", "brain_best", "news_mood", "daily"),
     "lens": "Skeptic: find the strongest case against the obvious trade. Take the side that survives your own "
             "objections; wait when neither does."},
)
SEAT_KEYS = tuple(s["key"] for s in SEATS)

SYSTEM = (
    "You are one of twelve analysts on a trading council for one symbol on intraday bars. Each analyst reads only the "
    "evidence of its own lens, so judge from your facts alone and answer none when they show no edge. Every vote is "
    "followed the same way: a position opened now at the ask (buy) or the bid (sell) with the stop and target in 'exits' "
    "(in ATR), closed at whichever is touched first or at the end of the hold. It only pays when it is right more often "
    "than exits.break_even_win_rate. A none neither wins nor loses. 'my_record' is how your own votes ended, and your "
    "weight on the council follows it: keep what won, change what lost. Confidence is your chance that the target comes "
    "before the stop. Answer with JSON only: "
    '{"side": "buy" | "sell" | "none", "confidence": 0.0-1.0, "why": "at most 20 words in plain Indonesian, no dashes"}'
)

MACRO_NAMES = {"mc_ry10_d5": "real_yield_10y_change_5d_pts", "mc_ry10_d20": "real_yield_10y_change_20d_pts",
               "mc_be10_d5": "breakeven_10y_change_5d_pts", "mc_dxy_r5": "dollar_index_5d_pct",
               "mc_dxy_r20": "dollar_index_20d_pct", "mc_vix_z": "vix_vs_last_year_z", "mc_spx_r5": "sp500_5d_pct",
               "mc_cot_net": "cot_managed_money_net_rank_3y", "mc_cot_d4": "cot_net_change_4w_x10"}


class CouncilError(ValueError):
    """Why the council cannot sit now, in words for the panel."""


def system_for(seat: dict[str, Any]) -> str:
    return f"{SYSTEM} Your seat: {seat['key']}. Your lens: {seat['lens']}"


# ── settings ─────────────────────────────────────────────────────────────────
def _config_path(folder: Path | None) -> Path:
    return (folder or FOLDER) / "config.json"


def _write(path: Path, data: Any) -> None:
    """Write JSON whole or not at all: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, default=float), encoding="utf-8")
    tmp.replace(path)


def load_config(folder: Path | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        raw = json.loads(_config_path(folder).read_text(encoding="utf-8"))
        data = raw if isinstance(raw, dict) else {}
    return {**DEFAULTS, **{k: v for k, v in data.items() if k in DEFAULTS}}


def save_config(body: dict[str, Any], folder: Path | None = None) -> dict[str, Any]:
    """Change the settings named in ``body``. Raises CouncilError on a value it cannot take."""
    current = load_config(folder)
    if "symbol" in body:
        symbol = str(body["symbol"] or "").strip()
        if symbol and not SYMBOL_RE.match(symbol):
            raise CouncilError("Simbol tidak valid: huruf, angka, titik, garis bawah, atau tanda minus, paling panjang 32.")
        current["symbol"] = symbol
    if "timeframe" in body:
        if body["timeframe"] not in memory.TIMEFRAMES:
            raise CouncilError(f"Timeframe dewan: {', '.join(memory.TIMEFRAMES)}.")
        current["timeframe"] = body["timeframe"]
    if "max_calls_day" in body:
        try:
            calls = int(body["max_calls_day"])
        except (TypeError, ValueError) as exc:
            raise CouncilError(f"Panggilan per hari harus angka {CALLS_MIN} sampai {CALLS_MAX}.") from exc
        if not CALLS_MIN <= calls <= CALLS_MAX:
            raise CouncilError(f"Panggilan per hari harus angka {CALLS_MIN} sampai {CALLS_MAX}.")
        current["max_calls_day"] = calls
    if "enabled" in body:
        current["enabled"] = bool(body["enabled"])
    if current["enabled"] and not current["symbol"]:
        raise CouncilError("Pilih simbol dulu sebelum menyalakan dewan.")
    try:
        _write(_config_path(folder), current)
    except OSError as exc:
        raise CouncilError(f"Setelan dewan tidak bisa disimpan: {exc}") from exc
    return current


# ── the rounds on disk ───────────────────────────────────────────────────────
_file_lock = threading.Lock()
_guard = threading.Lock()
_round_locks: dict[tuple[str, str], threading.Lock] = {}


def _round_lock(symbol: str, timeframe: str) -> threading.Lock:
    """One round at a time per symbol and timeframe, so the loop and the auto trade never ask the same bar twice."""
    with _guard:
        if len(_round_locks) > 64:          # symbols come and go; only the ones sitting now must keep their lock
            for key in [k for k, lk in _round_locks.items() if not lk.locked()]:
                del _round_locks[key]
        return _round_locks.setdefault((symbol, timeframe), threading.Lock())


def _rounds_path(symbol: str, timeframe: str, folder: Path | None) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in symbol)[:32]
    return (folder or FOLDER) / f"rounds-{safe}-{timeframe}.json"


def _num(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def load(symbol: str, timeframe: str, folder: Path | None = None) -> dict[str, Any]:
    """The weights and the rounds of one symbol and timeframe (a fresh council when there is no file yet)."""
    raw: Any = {}
    with contextlib.suppress(OSError, ValueError):
        raw = json.loads(_rounds_path(symbol, timeframe, folder).read_text(encoding="utf-8"))
    raw = raw if isinstance(raw, dict) else {}
    weights = raw.get("weights") if isinstance(raw.get("weights"), dict) else {}
    rounds = raw.get("rounds") if isinstance(raw.get("rounds"), list) else []
    return {"weights": {k: _num(weights.get(k), 1.0) for k in SEAT_KEYS}, "rounds": [r for r in rounds if isinstance(r, dict)]}


def _save(symbol: str, timeframe: str, state: dict[str, Any], folder: Path | None) -> None:
    _write(_rounds_path(symbol, timeframe, folder), {"weights": state["weights"], "rounds": state["rounds"][-KEEP:]})


def find(symbol: str, timeframe: str, bar: float, folder: Path | None = None) -> dict[str, Any] | None:
    """The round already held on the bar that closed at ``bar`` (on the bars' clock), or None."""
    return next((r for r in reversed(load(symbol, timeframe, folder)["rounds"]) if _num(r.get("bar"), -1.0) == bar), None)


def calls_today(now: float | None = None, folder: Path | None = None) -> int:
    """Model calls spent today (UTC) by every council on this machine."""
    day = int((time.time() if now is None else now) // 86400)
    used = 0
    for path in (folder or FOLDER).glob("rounds-*.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for r in raw.get("rounds", []) if isinstance(raw, dict) else []:
            if isinstance(r, dict) and int(_num(r.get("asked_at"), 0.0) // 86400) == day:
                used += int(_num(r.get("calls"), 0.0))
    return used


def _budget_problem(now: float, limit: int, folder: Path | None) -> str:
    used = calls_today(now, folder)
    if used + len(SEATS) <= limit:
        return ""
    return (f"Anggaran panggilan hari ini habis: {used} dari {limit} terpakai, satu ronde {len(SEATS)} panggilan. "
            "Naikkan batasnya di kartu Dewan atau tunggu hari berikutnya (UTC).")


# ── the facts each seat reads ────────────────────────────────────────────────
def _filled(value: Any) -> bool:
    return value is not None and value != "" and value != {} and value != []


def _only(**facts: Any) -> dict[str, Any]:
    return {k: v for k, v in facts.items() if _filled(v)}


def atr_of(bars: list[dict[str, float]], n: int = 14) -> float:
    """The average true range of the last ``n`` bars, 0 when there are too few."""
    if len(bars) < n + 1:
        return 0.0
    ranges = [max(b["h"], p["c"]) - min(b["l"], p["c"]) for p, b in zip(bars[-n - 1:-1], bars[-n:], strict=True)]
    return float(sum(ranges) / n)


def _ema(values: np.ndarray, span: int) -> float:
    alpha, out = 2.0 / (span + 1), float(values[0])
    for v in values[1:]:
        out = alpha * float(v) + (1 - alpha) * out
    return out


def momentum(bars: list[dict[str, float]], atr: float) -> dict[str, Any]:
    """How far and how steadily the price moved: the moves over 1 to 24 bars in ATR, RSI 14, the gaps to EMA 20 and 50."""
    closes = np.array([b["c"] for b in bars[-200:]], dtype=float)
    if len(closes) < 51 or atr <= 0:
        return {}
    steps = np.diff(closes[-15:])
    gain, loss = float(steps[steps > 0].sum()) / 14, float(-steps[steps < 0].sum()) / 14
    rsi = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
    return {"move_atr": {f"{k}_bars": round(float(closes[-1] - closes[-1 - k]) / atr, 2) for k in (1, 3, 6, 12, 24)},
            "rsi14": round(rsi, 1), "above_ema20_atr": round((closes[-1] - _ema(closes, 20)) / atr, 2),
            "above_ema50_atr": round((closes[-1] - _ema(closes, 50)) / atr, 2),
            "up_bars_of_last_12": int((np.diff(closes[-13:]) > 0).sum())}


def macro_block(symbol: str, now: float) -> dict[str, Any]:
    """The macro columns the models train on, as named numbers (gold and silver only); empty without the series."""
    if not freedata.uses_macro(symbol):
        return {}
    try:
        found = freedata.macro()
        if not found.ready:
            return {}
        columns = found.columns(np.array([now], dtype=float))
    except Exception:  # noqa: BLE001 - the macro seat sits the round out
        return {}
    return {name: round(float(columns[key][0]), 3) for key, name in MACRO_NAMES.items()
            if key in columns and math.isfinite(float(columns[key][0]))}


def facts_pool(context: dict[str, Any], bars: list[dict[str, float]], atr: float, offset: float, symbol: str,
               now: float) -> dict[str, dict[str, Any]]:
    """Every group of facts a seat may read, from the analyst's context (``analyst.build_context``) and the bars."""
    brain = context.get("brain") or {}
    ok = bool(brain.get("ok"))
    exam = brain.get("exam") or {}
    news = {k: context.get(k) for k in ("news_mood", "high_impact_soon", "next_high_impact", "news_brief")}
    return {
        "candles_long": {"last_candles": analyst.candles(bars, atr, count=24, offset=offset)},
        "candles": {"last_candles": analyst.candles(bars, atr, count=12, offset=offset)},
        "candles_short": {"last_candles": analyst.candles(bars, atr, count=6, offset=offset)},
        "daily": _only(daily=context.get("daily")),
        "momentum": _only(momentum=momentum(bars, atr)),
        "levels": _only(levels=context.get("levels")),
        "time": _only(time=context.get("time")),
        "news": _only(**news) if _filled(news["news_mood"]) or _filled(news["news_brief"]) else {},
        "risk_news": _only(high_impact_soon=news["high_impact_soon"], next_high_impact=news["next_high_impact"]),
        "news_mood": _only(news_mood=news["news_mood"]),
        "macro": _only(macro=macro_block(symbol, now)),
        "brain": _only(brain={k: brain.get(k) for k in ("exam", "brain_would_trade", "entry_threshold_atr", "plans_ranked",
                                                       "best_buy", "best_sell", "p_target_calibration")}) if ok else {},
        "brain_best": _only(brain={"best_buy": brain.get("best_buy"), "best_sell": brain.get("best_sell"),
                                   "exam_passed": exam.get("passed")}) if ok else {},
        "plan_math": _only(plan_math=context.get("plan_math")),
        "history": _only(**{k: brain.get(k) for k in ("similar_past", "similar_count", "conditions_now", "regime_now",
                                                      "unusual_now")}) if ok else {},
        "candle_model": _only(candle_model=context.get("candle_model")),
    }


def seat_facts(seat: dict[str, Any], pool: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """The facts of the seat's lens, or None when its first group, the one the lens is about, is missing."""
    first, *rest = seat["facts"]
    if not pool.get(first):
        return None
    out = dict(pool[first])
    for name in rest:
        out.update(pool.get(name) or {})
    return out


def common_facts(symbol: str, timeframe: str, bid: float, ask: float, atr: float, now: float) -> dict[str, Any]:
    """What every seat reads: the symbol, the time, the price, the ATR, and how a vote is followed."""
    spread = ask - bid
    cost = spread / (STOP_ATR * atr) if atr > 0 else 0.0
    return {"symbol": symbol, "timeframe": timeframe, "time_utc": dt.datetime.fromtimestamp(now, dt.UTC).isoformat(timespec="minutes"),
            "session": sessions.label(now), "bid": bid, "ask": ask, "spread": round(spread, 8), "atr": round(atr, 6),
            "spread_vs_atr": round(spread / atr, 4) if atr > 0 else None,
            "exits": {"stop_atr": STOP_ATR, "target_atr": TARGET_ATR, "hold_bars": memory.HOLD_BARS[timeframe],
                      "break_even_win_rate": round((1 + cost) / (1 + TARGET_ATR / STOP_ATR), 3)}}


# ── asking ───────────────────────────────────────────────────────────────────
def _close(trader: Any) -> None:
    with contextlib.suppress(Exception):
        if trader is not None:
            trader.close()


def _failure(text: str, trader: Any) -> str:
    """A seat's failure in words for the card. A timeout says how long the seat waited."""
    if text.startswith("TimeoutError"):
        waited = _num(getattr(trader, "timeout_s", 0.0), 0.0)
        return f"tidak menjawab dalam {waited:.0f} detik" if waited > 0 else "tidak menjawab tepat waktu"
    return text[:200] or "jawaban tidak terbaca"


def ask_seats(asked: list[tuple[dict[str, Any], dict[str, Any] | None]], make_trader: Callable[[int], Any]) -> list[dict[str, Any]]:
    """Each seat's vote, ``WORKERS`` calls at a time, one model client per seat. A seat that fails gives no vote; when no
    model can be had at all, CouncilError says why before any call is made."""
    traders: list[Any] = []
    try:
        for _, facts in asked:
            traders.append(make_trader(1) if facts is not None else None)
    except Exception as exc:
        for trader in traders:
            _close(trader)
        raise CouncilError(f"Model LLM tidak tersedia: {getattr(exc, 'detail', None) or exc}") from exc

    def one(item: tuple[tuple[dict[str, Any], dict[str, Any] | None], Any]) -> dict[str, Any]:
        (seat, facts), trader = item
        if facts is None:
            return {"seat": seat["key"], "side": None, "error": "tidak ada data untuk sudut pandang ini", "calls": 0}
        try:
            answer = trader.decide(facts, system=system_for(seat))
            failed = "" if answer is not None else (getattr(trader, "last_error", "") or getattr(trader, "why_unavailable", "")
                                                     or "tidak menjawab")
        except Exception as exc:  # noqa: BLE001 - one seat's failure costs its vote, not the round
            answer, failed = None, f"{type(exc).__name__}: {exc}"
        spent = {"calls": int(_num(getattr(trader, "calls", 1), 1.0)), "cost_usd": round(_num(getattr(trader, "cost_usd", 0.0), 0.0), 6),
                 "model": str(getattr(trader, "model", "") or "")}
        if answer is None or answer.get("side") not in SIDES:
            return {"seat": seat["key"], "side": None, "error": _failure(str(failed or ""), trader), **spent}
        return {"seat": seat["key"], "side": answer["side"], "confidence": round(_num(answer.get("confidence"), 0.5), 3),
                "why": str(answer.get("why", ""))[:200], "latency_ms": answer.get("latency_ms"), **spent}

    try:
        with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="council-seat") as pool:
            return list(pool.map(one, zip(asked, traders, strict=True)))
    finally:
        for trader in traders:
            _close(trader)


def tally(votes: list[dict[str, Any]], weights: dict[str, float]) -> dict[str, Any]:
    """The council's call from the votes: the weighted net, and buy or sell only past the threshold with a quorum."""
    answered = [v for v in votes if v.get("side") in SIDES]
    counts = {side: sum(1 for v in answered if v["side"] == side) for side in SIDES}
    total = sum(weights.get(v["seat"], 1.0) for v in answered)
    net = (sum(weights.get(v["seat"], 1.0) * SIDES[v["side"]] * _num(v.get("confidence"), 0.0) for v in answered) / total
           if total > 0 else 0.0)
    split = f"{counts['buy']} beli, {counts['sell']} jual, {counts['none']} tunggu"
    if len(answered) < QUORUM:
        return {"decision": "none", "net": round(net, 4), "answered": len(answered), "counts": counts,
                "why": f"kuorum tidak tercapai: {len(answered)} dari {len(SEATS)} kursi menjawab, perlu {QUORUM}"}
    decision = "buy" if net >= THRESHOLD else "sell" if net <= -THRESHOLD else "none"
    why = f"suara bersih {net:+.2f} ({split})" + ("" if decision != "none" else f", di bawah ambang {THRESHOLD:.2f}")
    return {"decision": decision, "net": round(net, 4), "answered": len(answered), "counts": counts, "why": why}


def seat_records(rounds: list[dict[str, Any]], last: int = 5) -> dict[str, dict[str, Any]]:
    """Each seat's own record for its prompt: its scored votes, the trades among them, and its last results."""
    out: dict[str, dict[str, Any]] = {}
    scored = [r for r in rounds if r.get("scored")]
    for key in SEAT_KEYS:
        mine = [v for r in scored for v in r.get("votes", []) if v.get("seat") == key and v.get("r") is not None]
        stats = _stats([float(v["r"]) for v in mine if v.get("side") in ("buy", "sell")])
        out[key] = {"votes": len(mine), "waits": sum(1 for v in mine if v.get("side") == "none"),
                    **{k: v for k, v in stats.items() if k != "sum_r"},
                    "last": [{"side": v["side"], "r": v["r"]} for v in mine[-last:]]}
    return out


def _stats(rs: list[float]) -> dict[str, Any]:
    if not rs:
        return {"trades": 0, "wins": 0, "losses": 0, "avg_r": None, "sum_r": 0.0, "t_stat": None}
    return {"trades": len(rs), "wins": sum(1 for x in rs if x > 0), "losses": sum(1 for x in rs if x < 0),
            "avg_r": round(sum(rs) / len(rs), 3), "sum_r": round(sum(rs), 3), "t_stat": riskmath.mean_test(rs).get("t_stat")}


def sit(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *, now: float, offset: float, bar: float,
        news: Callable[[], dict[str, Any] | None] | None = None, brain: Any = None, folder: Path | None = None) -> dict[str, Any]:
    """Hold one round now: read the market once, ask the twelve seats, count the votes. The virtual buy and sell enter at
    the quote read once the votes are in, as an order would after a round of slow answers. Not stored here."""
    started = time.time()
    seconds = memory.TIMEFRAMES[timeframe]
    tick = backend.tick(symbol)
    bid, ask = float(tick["bid"]), float(tick["ask"])
    digits = 5
    with contextlib.suppress(Exception):
        digits = int(backend.symbol_spec(symbol).get("digits", 5))
    base = memory.history_m5(symbol, backend)
    bars = memory.resample(base, seconds, now + offset)
    if len(bars) < MIN_BARS:
        raise CouncilError(f"Riwayat {symbol} {timeframe} baru {len(bars)} bar, dewan butuh {MIN_BARS}.")
    brain = brain or brain_mod.get_brain(symbol, timeframe)
    try:
        view = brain.analyse(backend, now=now + offset, base=base, spread=ask - bid)
    except Exception as exc:  # noqa: BLE001 - the seats that read the brain sit this round out
        view = {"ok": False, "reason": f"error: {exc}"[:200]}
    atr = _num(view.get("atr"), 0.0) if view.get("ok") else 0.0
    atr = atr if atr > 0 else atr_of(bars)
    if atr <= 0:
        raise CouncilError("ATR tidak bisa dihitung dari bar terakhir.")
    news_view = None
    if news is not None:
        with contextlib.suppress(Exception):
            news_view = news()
    picture = analyst.consider(symbol, timeframe, bars, now, price=(bid + ask) / 2, digits=digits, offset=offset)
    context = analyst.build_context(view, symbol=symbol, timeframe=timeframe, bid=bid, ask=ask, now=now, bars=bars,
                                    news=news_view, plans=[], considerations=picture, offset=offset)
    state = load(symbol, timeframe, folder)
    weights, records = state["weights"], seat_records(state["rounds"])
    pool, common = facts_pool(context, bars, atr, offset, symbol, now), common_facts(symbol, timeframe, bid, ask, atr, now)
    asked: list[tuple[dict[str, Any], dict[str, Any] | None]] = []
    for seat in SEATS:
        own = seat_facts(seat, pool)
        asked.append((seat, None if own is None else {**common, **own, "my_record": records[seat["key"]],
                                                     "my_weight": round(weights[seat["key"]], 3)}))
    votes = ask_seats(asked, make_trader)
    decided_at = now + (time.time() - started)          # ``now`` may be a test's clock: the round's own time is added
    with contextlib.suppress(Exception):
        tick = backend.tick(symbol)
        bid, ask = float(tick["bid"]), float(tick["ask"])
    virtual = {name: {"entry": entry, "stop": round(entry - side * STOP_ATR * atr, digits),
                      "target": round(entry + side * TARGET_ATR * atr, digits), "status": "open"}
               for name, side, entry in (("buy", 1, ask), ("sell", -1, bid))}
    return {"id": uuid.uuid4().hex[:12], "symbol": symbol, "timeframe": timeframe, "bar": bar, "asked_at": now,
            "decided_at": round(decided_at, 3), "bar_offset": offset,
            "hold_until": decided_at + memory.HOLD_BARS[timeframe] * seconds, "bid": bid, "ask": ask,
            "atr": round(atr, 6), "digits": digits, "stop_atr": STOP_ATR, "target_atr": TARGET_ATR,
            "brain_ok": bool(view.get("ok")), "votes": votes, "weights": {k: round(w, 4) for k, w in weights.items()},
            **tally(votes, weights), "calls": sum(int(v.get("calls", 0)) for v in votes),
            "cost_usd": round(sum(_num(v.get("cost_usd"), 0.0) for v in votes), 6),
            "model": next((v["model"] for v in votes if v.get("model")), ""), "took_s": round(time.time() - started, 1),
            "virtual": virtual, "scored": False}


def round_for_bar(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *,
                  news: Callable[[], dict[str, Any] | None] | None = None, now: float | None = None, brain: Any = None,
                  folder: Path | None = None, max_calls_day: int | None = None) -> dict[str, Any]:
    """The council's round on the bar that closed last: the one already held when the loop or the auto trade asked this bar
    before, else a new one, stored. ``now`` is the wall clock. Raises CouncilError with a reason the panel can show."""
    if timeframe not in memory.TIMEFRAMES:
        raise CouncilError(f"Timeframe dewan: {', '.join(memory.TIMEFRAMES)}.")
    now = time.time() if now is None else now
    offset = memory.clock_offset(backend, symbol, now)
    seconds = memory.TIMEFRAMES[timeframe]
    bar = float((now + offset) // seconds * seconds)
    with _round_lock(symbol, timeframe):
        found = find(symbol, timeframe, bar, folder)
        if found is not None:
            return found
        limit = int(max_calls_day if max_calls_day is not None else load_config(folder)["max_calls_day"])
        problem = _budget_problem(now, limit, folder)
        if problem:
            raise CouncilError(problem)
        held = sit(backend, symbol, timeframe, make_trader, now=now, offset=offset, bar=bar, news=news, brain=brain, folder=folder)
        with _file_lock:
            state = load(symbol, timeframe, folder)
            state["rounds"].append(held)
            _save(symbol, timeframe, state, folder)
        return held


# ── scoring and learning ─────────────────────────────────────────────────────
def hedge(weights: dict[str, float], earned: dict[str, float]) -> dict[str, float]:
    """The weights after one round: ``exp(ETA * R)`` for each seat that answered, back to a mean of 1, then ``SHARE`` of
    every weight pulled to the mean."""
    out = {k: _num(weights.get(k), 1.0) for k in SEAT_KEYS}
    for key, r in earned.items():
        if key in out:
            out[key] *= math.exp(ETA * max(-CLIP_R, min(CLIP_R, r)))
    total = sum(out.values())
    scale = len(out) / total if total > 0 else 1.0
    return {k: round((1 - SHARE) * v * scale + SHARE, 6) for k, v in out.items()}


def _entered(held: dict[str, Any]) -> float:
    """When the round's virtual trades entered, on the wall clock: once the votes were in."""
    return _num(held.get("decided_at"), float(held["asked_at"]))


def _follow(held: dict[str, Any], bars: list[dict[str, float]]) -> bool:
    """Move the round's virtual buy and sell on to their end where the bars have it. True when one ended."""
    offset = _num(held.get("bar_offset"), 0.0)
    made, until = _entered(held) + offset, float(held["hold_until"]) + offset
    spread = max(0.0, float(held["ask"]) - float(held["bid"]))
    stop_atr = _num(held.get("stop_atr"), STOP_ATR)
    ended = False
    for name, side in (("buy", 1), ("sell", -1)):
        v = held["virtual"][name]
        if v.get("status") != "open":
            continue
        end = analyst.follow(side, v["entry"], v["stop"], v["target"], made, until, float(held["atr"]), spread, bars)
        if end:
            r = end["result_atr"] / stop_atr if end.get("result_atr") is not None else 0.0
            v.update(status=end["status"], exit=end["exit"], closed_at=end["closed_at"] - offset, r=round(r, 3))
            ended = True
    return ended


def score(held: dict[str, Any], weights: dict[str, float]) -> dict[str, float]:
    """Give every vote of a round whose buy and sell both ended its result, and return the weights that learned from them."""
    result = {k: _num(held["virtual"][k].get("r"), 0.0) for k in ("buy", "sell")}
    earned: dict[str, float] = {}
    for v in held.get("votes", []):
        if v.get("side") in ("buy", "sell"):
            v["r"] = result[v["side"]]
        elif v.get("side") == "none":
            v["r"] = 0.0
        else:
            continue
        earned[v["seat"]] = v["r"]
    held["council_r"] = result[held["decision"]] if held.get("decision") in ("buy", "sell") else None
    held["scored"] = True
    return hedge(weights, earned)


def update(symbol: str, timeframe: str, bars: list[dict[str, float]], folder: Path | None = None) -> dict[str, Any]:
    """Follow the open rounds on the M5 bars, score the ones that ended, and keep the weights. Returns the state."""
    with _file_lock:
        state = load(symbol, timeframe, folder)
        waiting = [r for r in state["rounds"] if not r.get("scored")]
        if not waiting or not bars:
            return state
        first = min(_entered(r) + _num(r.get("bar_offset"), 0.0) for r in waiting)
        times = [b["t"] for b in bars]
        tail = bars[max(0, bisect.bisect_left(times, first - memory.BASE_SECONDS)):]
        changed = False
        for held in waiting:
            changed = _follow(held, tail) or changed
            if all(held["virtual"][k].get("status") != "open" for k in ("buy", "sell")):
                state["weights"] = score(held, state["weights"])
                changed = True
        if changed:
            _save(symbol, timeframe, state, folder)
        return state


def record(state: dict[str, Any]) -> dict[str, Any]:
    """The council's honest record: its trades, the gate, the same rounds read as a coin, always buy and always sell,
    and every seat's own results."""
    scored = [r for r in state["rounds"] if r.get("scored")]
    trades = [r for r in scored if r.get("decision") in ("buy", "sell") and r.get("council_r") is not None]
    rs = [float(r["council_r"]) for r in trades]
    losses = sum(1 for x in rs[-GATE_TRADES:] if x < 0)
    passed = len(rs) >= GATE_TRADES and losses <= GATE_MAX_LOSSES
    why = (f"baru {len(rs)} dari {GATE_TRADES} transaksi simulasi selesai" if len(rs) < GATE_TRADES else
           f"lolos: {losses} rugi di {GATE_TRADES} transaksi terakhir, batasnya {GATE_MAX_LOSSES}" if passed else
           f"{losses} rugi di {GATE_TRADES} transaksi terakhir, batasnya {GATE_MAX_LOSSES}")

    def baseline(rounds: list[dict[str, Any]]) -> dict[str, Any]:
        if not rounds:
            return {"rounds": 0}
        buy = [_num(r["virtual"]["buy"].get("r"), 0.0) for r in rounds]
        sell = [_num(r["virtual"]["sell"].get("r"), 0.0) for r in rounds]
        return {"rounds": len(rounds), "coin": round(sum(b + s for b, s in zip(buy, sell, strict=True)) / 2 / len(rounds), 3),
                "always_buy": round(sum(buy) / len(rounds), 3), "always_sell": round(sum(sell) / len(rounds), 3)}

    seats = []
    for seat in SEATS:
        mine = [v for r in scored for v in r.get("votes", []) if v.get("seat") == seat["key"]]
        taken = [float(v["r"]) for v in mine if v.get("side") in ("buy", "sell") and v.get("r") is not None]
        seats.append({"key": seat["key"], "label": seat["label"], "weight": round(state["weights"][seat["key"]], 3),
                      **_stats(taken), "waits": sum(1 for v in mine if v.get("side") == "none"),
                      "silent": sum(1 for v in mine if v.get("side") is None)})
    return {"council": _stats(rs), "gate": {"passed": passed, "trades": len(rs), "needed": GATE_TRADES, "losses_last": losses,
                                            "max_losses": GATE_MAX_LOSSES, "why": why},
            "baseline_all": baseline(scored), "baseline_same": baseline(trades), "seats": seats,
            "rounds": len(state["rounds"]), "scored": len(scored)}


def gate(symbol: str, timeframe: str, folder: Path | None = None) -> dict[str, Any]:
    """Whether the council's simulated record allows real orders (``GATE_TRADES`` trades, at most ``GATE_MAX_LOSSES`` lost)."""
    found: dict[str, Any] = record(load(symbol, timeframe, folder))["gate"]
    return found


# ── what the panel reads ─────────────────────────────────────────────────────
_loop_state: dict[str, Any] = {"note": "", "error": "", "at": 0.0}


def _brief(held: dict[str, Any]) -> dict[str, Any]:
    v = held.get("virtual") or {}
    return {k: held.get(k) for k in ("id", "bar", "asked_at", "decided_at", "took_s", "decision", "net", "answered",
                                     "council_r", "scored", "calls", "cost_usd", "why", "bar_offset")} | {
        "buy_r": (v.get("buy") or {}).get("r"), "sell_r": (v.get("sell") or {}).get("r")}


def status(symbol: str, timeframe: str, *, limit: int = 12, folder: Path | None = None, now: float | None = None) -> dict[str, Any]:
    """Everything the card shows: the settings, the last round with its votes, the recent rounds, the record and the gate,
    the calls spent today, and what the loop did last."""
    state = load(symbol, timeframe, folder)
    cfg = load_config(folder)
    rounds = state["rounds"]
    lock = _round_locks.get((symbol, timeframe))
    return {"symbol": symbol, "timeframe": timeframe, "config": cfg,
            "watching": bool(cfg["enabled"] and cfg["symbol"] == symbol and cfg["timeframe"] == timeframe),
            "seats": [{"key": s["key"], "label": s["label"]} for s in SEATS], "weights": state["weights"],
            "last": rounds[-1] if rounds else None, "rounds": [_brief(r) for r in reversed(rounds[-limit:])],
            "record": record(state), "calls_today": calls_today(now, folder), "max_calls_day": cfg["max_calls_day"],
            "sitting": bool(lock is not None and lock.locked()), "loop": dict(_loop_state), "threshold": THRESHOLD,
            "quorum": QUORUM, "exits": {"stop_atr": STOP_ATR, "target_atr": TARGET_ATR, "hold_bars": memory.HOLD_BARS[timeframe]}}


def ask_now(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *,
            news: Callable[[], dict[str, Any] | None] | None = None, now: float | None = None, folder: Path | None = None) -> dict[str, Any]:
    """Hold a round on the bar that closed last, in the background, and return at once. Raises CouncilError when this bar
    was decided already, a round is sitting, or the day's calls are spent."""
    if timeframe not in memory.TIMEFRAMES:
        raise CouncilError(f"Timeframe dewan: {', '.join(memory.TIMEFRAMES)}.")
    now = time.time() if now is None else now
    seconds = memory.TIMEFRAMES[timeframe]
    bar = float(memory.bar_now(backend, symbol, now) // seconds * seconds)
    if find(symbol, timeframe, bar, folder) is not None:
        raise CouncilError("Bar ini sudah diputuskan dewan. Ronde berikutnya setelah bar ini tutup.")
    if _round_lock(symbol, timeframe).locked():
        raise CouncilError("Dewan sedang bersidang. Hasilnya muncul sebentar lagi.")
    problem = _budget_problem(now, int(load_config(folder)["max_calls_day"]), folder)
    if problem:
        raise CouncilError(problem)
    _sit_in_background(backend, symbol, timeframe, make_trader, bar=bar, news=news, now=now, folder=folder, said="ronde dari tombol")
    return {"started": True, "bar": bar}


# The last round each (symbol, timeframe) started in the background: its bar, its thread, and why it failed.
_background: dict[tuple[str, str], dict[str, Any]] = {}


def _sit_in_background(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *, bar: float,
                       news: Callable[[], dict[str, Any] | None] | None, now: float, folder: Path | None, said: str) -> None:
    entry: dict[str, Any] = {"bar": bar, "error": ""}

    def work() -> None:
        try:
            held = round_for_bar(backend, symbol, timeframe, make_trader, news=news, now=now, folder=folder)
            _loop_state.update(note=f"{said}: {SIDE_WORDS.get(held['decision'], held['decision'])}", error="", at=time.time())
        except Exception as exc:  # noqa: BLE001 - said on the card, and to the auto trade waiting for this bar
            with _guard:
                entry["error"] = str(exc)[:300] or type(exc).__name__
            _loop_state.update(error=str(exc)[:300], at=time.time())

    entry["thread"] = threading.Thread(target=work, name="trading-council-ask", daemon=True)
    with _guard:
        _background[(symbol, timeframe)] = entry
    entry["thread"].start()


def round_when_ready(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *,
                     news: Callable[[], dict[str, Any] | None] | None = None, now: float | None = None,
                     folder: Path | None = None) -> dict[str, Any]:
    """For the auto trade, which has a position to manage and must not wait minutes for slow seats: the round on the bar
    that closed last once it is stored. Until then ``{"sitting": True}``, starting the round in the background when no one
    has (the loop may be off), or ``{"error": ...}`` when this bar's round could not be held."""
    if timeframe not in memory.TIMEFRAMES:
        return {"error": f"Timeframe dewan: {', '.join(memory.TIMEFRAMES)}."}
    now = time.time() if now is None else now
    seconds = memory.TIMEFRAMES[timeframe]
    bar = float(memory.bar_now(backend, symbol, now) // seconds * seconds)
    found = find(symbol, timeframe, bar, folder)
    if found is not None:
        return found
    if _round_lock(symbol, timeframe).locked():
        return {"sitting": True}
    with _guard:
        tried = dict(_background.get((symbol, timeframe)) or {})
    if tried.get("bar") == bar:
        return {"error": tried["error"]} if tried.get("error") else {"sitting": True}
    _sit_in_background(backend, symbol, timeframe, make_trader, bar=bar, news=news, now=now, folder=folder,
                       said="ronde untuk auto trade")
    return {"sitting": True}


# ── the loop ─────────────────────────────────────────────────────────────────
_thread: threading.Thread | None = None
_stop = threading.Event()


def enabled() -> bool:
    return os.getenv("TRADING_COUNCIL", "on").strip().lower() not in ("off", "0", "false", "no")


def step(backend: Any, make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None], *,
         now: float | None = None, folder: Path | None = None) -> str:
    """One look of the loop: score the rounds that ended, then hold a round when the watched bar has just closed. Returns
    what it did, in words for the card."""
    cfg = load_config(folder)
    if not cfg["symbol"]:
        return "mati"
    if backend is None:
        return "terminal belum terhubung"
    symbol, timeframe = cfg["symbol"], cfg["timeframe"]
    now = time.time() if now is None else now
    update(symbol, timeframe, memory.history_m5(symbol, backend), folder)
    if not cfg["enabled"]:
        return "mati"
    seen = _num(backend.tick(symbol).get("seen"), 0.0)
    if seen and now - seen > QUIET_S:
        return "pasar tutup: tidak ada harga baru"
    seconds = memory.TIMEFRAMES[timeframe]
    at = memory.bar_now(backend, symbol, now)
    bar = float(at // seconds * seconds)
    if find(symbol, timeframe, bar, folder) is not None:
        return "bar ini sudah diputuskan, menunggu bar berikutnya"
    if at - bar < GRACE_S:
        return "menunggu bar tutup"
    if at - bar > LATE_S:
        return "dinyalakan di tengah bar: menunggu bar berikutnya tutup"
    held = round_for_bar(backend, symbol, timeframe, make_trader, news=lambda: news_for(symbol), now=now, folder=folder,
                         max_calls_day=int(cfg["max_calls_day"]))
    return f"ronde selesai: {SIDE_WORDS.get(held['decision'], held['decision'])}"


def _loop(backend: Callable[[], Any], make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None]) -> None:
    while not _stop.wait(POLL_S):
        try:
            note = step(backend(), make_trader, news_for)
            _loop_state.update(note=note, error="", at=time.time())
        except Exception as exc:  # noqa: BLE001 - the loop outlives any single failure; the card shows it
            if not isinstance(exc, CouncilError):
                logger.warning(f"[council] {type(exc).__name__}: {exc}")
            _loop_state.update(error=str(exc)[:300], at=time.time())
            _stop.wait(RETRY_S)


def start(backend: Callable[[], Any], make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None]) -> bool:
    """Start the loop once. False when it is switched off or already running. It asks nothing until the card turns it on."""
    global _thread
    if not enabled() or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(backend, make_trader, news_for), name="trading-council", daemon=True)
    _thread.start()
    return True


def stop() -> None:
    _stop.set()


__all__ = ["SEATS", "CouncilError", "round_for_bar", "round_when_ready", "update", "record", "gate", "status", "ask_now", "step",
           "start", "stop", "load_config", "save_config", "tally", "hedge"]
