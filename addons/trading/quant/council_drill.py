"""Latihan dewan: the council and its teacher on moments from the past, to teach the seats on the hard cases (reversals,
big releases, odd data) that quiet live bars bring rarely.

A drill reads a past moment ``at`` (server clock) exactly as a live round would have read it then: only the M5 bars closed
by then, the daily picture of the days closed before it, and the news given with the drill (headlines published before it).
The brain and the candle model sit out, because they were trained on these very days and would know what came next. The
twelve seats and Claude answer as in a live round; the virtual buy and sell are then followed on the bars that came after,
so every drill is scored at once on what the market really did.

Drills are kept apart from the live record (``drills-<symbol>.json``, outside the daily call budget, which guards the
loop that runs by itself), but Claude's teaching from them goes into the symbol's one rule book, under the lock the server
also takes: that is the training. ``council.replay(symbol, council.DRILL, ...)`` asks the seats again on a drill's facts.
"""

from __future__ import annotations

import contextlib
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from addons.trading.quant import analyst, council, daily, memory

DRILL = council.DRILL


def facts_at(symbol: str, timeframe: str, m5: list[dict[str, float]], at: float, *, offset: float, spread: float,
             news: dict[str, Any] | None, digits: int = 2) -> dict[str, Any]:
    """What every seat could read at ``at`` (server clock): the bars closed by then, the daily picture of the days closed
    before it, and ``news`` (shaped like the news desk's snapshot). Raises CouncilError when the past is too short."""
    seconds = memory.TIMEFRAMES[timeframe]
    past = [b for b in m5 if b["t"] + memory.BASE_SECONDS <= at]
    bars = memory.resample(past, seconds, at)
    if len(bars) < council.MIN_BARS or not past:
        raise council.CouncilError(f"Riwayat {symbol} {timeframe} sebelum momen ini baru {len(bars)} bar.")
    atr = council.atr_of(bars)
    if atr <= 0:
        raise council.CouncilError("ATR tidak bisa dihitung dari bar sebelum momen ini.")
    bid = float(past[-1]["c"])
    ask = round(bid + spread, digits)
    now = at - offset
    view = {"ok": False, "reason": "latihan: otak tidak dipakai, ia dilatih dengan hari-hari ini"}
    price = (bid + ask) / 2
    picture = analyst.consider(symbol, timeframe, bars, now, price=price, digits=digits, offset=offset)
    context = analyst.build_context(view, symbol=symbol, timeframe=timeframe, bid=bid, ask=ask, now=now, bars=bars,
                                    news=news, plans=[], considerations=picture, offset=offset)
    context.pop("candle_model", None)
    context.pop("daily", None)                  # read again below from the days that had closed, so nothing is ahead of it
    closed = [d for d in daily.load(symbol) if d["t"] + 86400 <= at]
    today = [b for b in past if int(b["t"] // 86400) == int(at // 86400)]
    if closed:
        with contextlib.suppress(Exception):
            found = daily.brief(closed, at, price=price, day_hi=max((b["h"] for b in today), default=None),
                                day_lo=min((b["l"] for b in today), default=None),
                                key=("drill", symbol, len(closed), closed[-1]["t"]))
            if found:
                context["daily"] = found
    return {"pool": council.facts_pool(context, bars, atr, offset, symbol, now),
            "common": council.common_facts(symbol, timeframe, bid, ask, atr, now),
            "atr": atr, "bid": bid, "ask": ask, "now": now}


def run_drill(scenario: dict[str, Any], m5: list[dict[str, float]], make_trader: Callable[[int], Any], *,
              claude: Callable[[], Any] | None = None, folder: Path | None = None) -> dict[str, Any]:
    """One drill: the seats and Claude on ``scenario`` (symbol, timeframe, at on the server clock, offset, spread, news,
    name, kind), scored on the bars of ``m5`` after it, stored with the drills, Claude's teaching put in the rule book."""
    symbol, timeframe, at = str(scenario["symbol"]), str(scenario["timeframe"]), float(scenario["at"])
    offset, digits = float(scenario.get("offset", 0.0)), int(scenario.get("digits", 2))
    seen = facts_at(symbol, timeframe, m5, at, offset=offset, spread=float(scenario.get("spread", 0.0)),
                    news=scenario.get("news"), digits=digits)
    state = council.load(symbol, DRILL, folder)
    records = council.seat_records(state["rounds"])
    asked: list[tuple[dict[str, Any], dict[str, Any] | None, str]] = []
    reviews: list[str] = []
    for seat in council.SEATS:
        key, own = seat["key"], council.seat_facts(seat, seen["pool"])
        if own is None:
            asked.append((seat, None, "tidak ada data untuk sudut pandang ini"))
            continue
        facts = {**seen["common"], **own, "my_record": records[key]}
        if key == council.CLAUDE_KEY:
            extra, reviews = council.claude_facts(state)
            facts.update(extra)
        elif state["rules"].get(key):
            facts["coach_notes"] = [x["text"] for x in state["rules"][key]]
        asked.append((seat, facts, ""))
    started = time.time()
    votes = council.ask_seats(asked, make_trader, claude=claude or council.make_claude)
    even = {k: 1.0 for k in council.SEAT_KEYS}     # a drill has no learned weights of its own
    counted = council.tally(votes, even)
    now, atr, bid, ask = seen["now"], seen["atr"], seen["bid"], seen["ask"]
    virtual = {name: {"entry": entry, "stop": round(entry - side * council.STOP_ATR * atr, digits),
                      "target": round(entry + side * council.TARGET_ATR * atr, digits), "status": "open"}
               for name, side, entry in (("buy", 1, ask), ("sell", -1, bid))}
    held: dict[str, Any] = {
        "id": uuid.uuid4().hex[:12], "drill": str(scenario.get("name", ""))[:120], "kind": str(scenario.get("kind", ""))[:40],
        "symbol": symbol, "timeframe": timeframe, "bar": at, "asked_at": now, "decided_at": now, "bar_offset": offset,
        "hold_until": now + memory.HOLD_BARS[timeframe] * memory.TIMEFRAMES[timeframe], "bid": bid, "ask": ask,
        "atr": round(atr, 6), "digits": digits, "stop_atr": council.STOP_ATR, "target_atr": council.TARGET_ATR,
        "votes": votes, **counted, "compare": council.compare(votes, counted["decision"], even),
        "calls": sum(int(v.get("calls", 0)) for v in votes),
        "cost_usd": round(sum(council._num(v.get("cost_usd"), 0.0) for v in votes), 6),
        "took_s": round(time.time() - started, 1), "virtual": virtual, "scored": False, "reviews": reviews}
    council._follow(held, [b for b in m5 if b["t"] >= at])
    if all(held["virtual"][k].get("status") != "open" for k in ("buy", "sell")):
        council.score(held)
    kept = {seat["key"]: f for seat, f, _ in asked if f is not None and seat["key"] != council.CLAUDE_KEY}
    held["ran_at"] = time.time()
    with council._file_lock, council.rules_held(symbol, folder):
        state = council.load(symbol, DRILL, folder)
        council._apply_claude(state, held, at=held["ran_at"])
        state["rounds"].append(held)
        council._save(symbol, DRILL, state, folder)
        council._save_rules(symbol, state, folder)
    with contextlib.suppress(OSError):
        council._keep_facts(symbol, DRILL, str(held["id"]), kept, folder)
    return held
