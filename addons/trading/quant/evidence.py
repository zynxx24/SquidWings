"""The facts one council round reads, gathered once: the market view, the trader's checklist, the news, the daily picture and the
candle model's forecast. ``council.facts_pool`` hands each seat the part its lens is about.

``follow`` walks a round's virtual buy and sell over the M5 bars. A test trade of the AI trading run is followed by the Rust engine
instead (``rust_trader.follow``); both close at the stop when one bar touches the stop and the target.
"""

from __future__ import annotations

import datetime as dt
import os
from itertools import pairwise
from typing import Any

from addons.trading.quant import (
    candle_view,
    daily,
    market_view,
    memory,
    playbook,
    riskmath,
)
from brain.utils.logger import get_logger

logger = get_logger(__name__)


def candles(bars: list[dict[str, float]], atr: float, count: int = 12, offset: float = 0.0) -> list[dict[str, Any]]:
    """The last bars for a prompt, each opening time in UTC (the bars' clock runs ``offset`` ahead), as ``time_utc`` is."""
    out = []
    recent = bars[-count:]
    by_day = len(recent) > 1 and min(b["t"] - a["t"] for a, b in pairwise(recent)) >= memory.DAY_S
    for b in recent:
        at = dt.datetime.fromtimestamp(b["t"] if by_day else b["t"] - offset, dt.UTC)        # a day is the server's own day
        out.append({"time": at.strftime("%Y-%m-%d" if by_day else "%a %H:%M"), "close": b["c"],
                    "body_atr": round((b["c"] - b["o"]) / atr, 2) if atr else None,
                    "upper_wick_atr": round((b["h"] - max(b["o"], b["c"])) / atr, 2) if atr else None,
                    "lower_wick_atr": round((min(b["o"], b["c"]) - b["l"]) / atr, 2) if atr else None})
    return out


def consider(symbol: str, timeframe: str, bars: list[dict[str, float]], now: float, *, price: float | None = None,
             digits: int = 5, offset: float = 0.0) -> dict[str, Any] | None:
    """The checklist's picture for this bar (levels, clocks, seasonality, cycle), or None when it cannot be made. ``now`` is
    the wall clock; the bars' clock runs ``offset`` ahead of it."""
    try:
        return playbook.considerations(bars, memory.TIMEFRAMES[timeframe], now, price=price, digits=digits,
                                       key=(symbol, timeframe), offset=offset)
    except Exception as exc:  # noqa: BLE001 - the seats that read the checklist sit out; the others still answer
        logger.warning(f"[evidence] {symbol} {timeframe}: checklist: {type(exc).__name__}: {exc}")
        return None


def _daily_block(symbol: str, bars: list[dict[str, float]], now: float, price: float, offset: float = 0.0) -> dict[str, Any]:
    """The D1 brief, or nothing when the symbol has no daily file (or it cannot be read). The daily bars are server days,
    so today is the server's (``now`` on the wall clock plus ``offset``)."""
    try:
        history = daily.load(symbol)
        if not history:
            return {}
        at = now + offset
        today = [b for b in bars if int(b["t"] // 86400) == int(at // 86400)]
        brief = daily.brief(history, at, price=price, day_hi=max((b["h"] for b in today), default=None),
                            day_lo=min((b["l"] for b in today), default=None), key=("brief", symbol, len(history), history[-1]["t"]))
    except Exception as exc:  # noqa: BLE001 - the daily picture is extra evidence; the seats still answer without it
        logger.warning(f"[evidence] {symbol}: daily: {type(exc).__name__}: {exc}")
        return {}
    return {"daily": brief} if brief else {}


def _candle_block(symbol: str, price: float) -> dict[str, Any]:
    """The candle model's forecast, scenarios and exam, when a model was trained for the symbol."""
    if os.getenv("CANDLE_LM_OFF", "").strip() == "1":
        return {}
    block = candle_view.for_llm(symbol, price)
    return {"candle_model": block} if block else {}


def build_context(view: dict[str, Any], *, symbol: str, bid: float, ask: float, now: float, bars: list[dict[str, float]],
                  news: dict[str, Any] | None, considerations: dict[str, Any] | None = None, offset: float = 0.0) -> dict[str, Any]:
    """Every group of facts by name. ``view`` is ``market_view.Market.analyse``; ``now`` is the wall clock (UTC), and the bars'
    clock runs ``offset`` ahead of it."""
    news = news or {}
    calendar = news.get("calendar") or {}
    plans = (("buy", view.get("best_buy")), ("sell", view.get("best_sell")))
    return {
        "market": market_view.compact(view),
        # the model's chances were learned with the spread paid, so no further cost is taken off here
        "plan_math": {side: riskmath.plan_math(plan.get("p_target"), plan.get("p_stop"), plan["stop_atr"], plan["target_atr"])
                      for side, plan in plans if plan},
        **playbook.compact(considerations),
        "news_mood": (news.get("mood") or {}).get("label"), "high_impact_soon": calendar.get("near_high"),
        "next_high_impact": calendar.get("next_high"), "news_brief": news.get("brief", ""),
        **_daily_block(symbol, bars, now, (bid + ask) / 2, offset),
        **_candle_block(symbol, (bid + ask) / 2),
    }


def follow(side: int, entry: float, stop: float, target: float, created: float, until: float, atr: float,
           spread: float, bars: list[dict[str, float]]) -> dict[str, Any] | None:
    """The end of a position on M5 bars after it was opened, or None while it is still running. ``created`` and ``until``
    are on the bars' clock, and so is the ``closed_at`` it returns."""
    start = created // memory.BASE_SECONDS * memory.BASE_SECONDS + memory.BASE_SECONDS
    last = None
    for b in bars:
        if b["t"] < start:
            continue
        if b["t"] >= until:
            break
        last = b
        if side > 0:
            hit_stop, hit_target = b["l"] <= stop, b["h"] >= target
        else:
            hit_stop, hit_target = b["h"] + spread >= stop, b["l"] + spread <= target
        if hit_stop:                                        # both in one bar: the stop counts
            return {"status": "stop", "exit": stop, "closed_at": b["t"] + memory.BASE_SECONDS,
                    "result_atr": round((stop - entry) * side / atr, 3) if atr else None}
        if hit_target:
            return {"status": "target", "exit": target, "closed_at": b["t"] + memory.BASE_SECONDS,
                    "result_atr": round((target - entry) * side / atr, 3) if atr else None}
    if bars and bars[-1]["t"] + memory.BASE_SECONDS >= until and last is not None:
        exit_price = last["c"] if side > 0 else last["c"] + spread
        return {"status": "timeout", "exit": exit_price, "closed_at": until,
                "result_atr": round((exit_price - entry) * side / atr, 3) if atr else None}
    return None


__all__ = ["build_context", "candles", "consider", "follow"]
