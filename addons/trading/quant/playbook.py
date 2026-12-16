"""What a trader checks before a trade, gathered once per bar: the price levels, the market's clocks, and the cycles.

``considerations`` is the full picture (``levels.snapshot`` + ``cycles.snapshot``) and ``compact`` the same in a prompt's worth of
tokens, for the council's seats. Nothing here opens, sizes or blocks a trade.
"""

from __future__ import annotations

import threading
from typing import Any

from addons.trading.quant import cycles, levels

LEVEL_BARS = 1500         # the swings and yesterday's range need this much history at most
_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
_cache_lock = threading.Lock()


def considerations(bars: list[dict[str, float]], seconds: int, now: float, *, price: float | None = None,
                   digits: int = 5, key: tuple[Any, ...] | None = None, offset: float = 0.0) -> dict[str, Any]:
    """Levels, clocks, seasonality and the cycle as of ``now`` (UTC), from the closed bars of one timeframe.

    ``offset`` is how far the bars' clock runs ahead of UTC (MT4 server time, ``memory.clock_offset``). With ``key`` (say the
    symbol and timeframe) the tables are worked out once per closed bar and only the clock and the price-relative parts are
    refreshed in between.
    """
    stamp = (key, len(bars), bars[-1]["t"] if bars else 0, offset) if key is not None else None
    with _cache_lock:
        cached = _cache.get(stamp) if stamp is not None else None
    if cached is not None:
        slow = cached
    else:
        slow = cycles.snapshot(bars, seconds, now, offset)
        if stamp is not None:
            with _cache_lock:
                if len(_cache) > 64:
                    _cache.clear()
                _cache[stamp] = slow
    try:
        lv = levels.snapshot(bars[-LEVEL_BARS:], price=price, digits=digits)
    except Exception as exc:  # noqa: BLE001 - odd bars cost the levels, not the caller
        lv = {"ok": False, "reason": f"error: {exc}"[:160]}
    out: dict[str, Any] = {"ok": True, "as_of": now, "seconds": seconds, "levels": lv, "clock": cycles.clock(now),
                           "seasonality": slow.get("seasonality"), "cycle": slow.get("cycle")}
    if lv.get("fib"):
        out["fib_time"] = cycles.fib_count(int(lv["fib"]["bars_since_swing"]))
    return out


def compact(view: dict[str, Any] | None) -> dict[str, Any]:
    """Two prompt blocks: ``levels`` and ``time``."""
    if not view or not view.get("ok"):
        return {}
    time_block = cycles.compact(view)
    if view.get("fib_time"):
        time_block["fib_time"] = view["fib_time"]
    return {"levels": levels.compact(view.get("levels") or {}), "time": time_block}


__all__ = ["considerations", "compact"]
