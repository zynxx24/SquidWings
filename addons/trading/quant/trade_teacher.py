"""Claude's reading of an ended test trade, by 5W1H, set beside the council's: did both name the same cause?

Every ended trade is read twice, apart from each other: by the twelve seats, each with its own lens (``trade_court``), and by Claude,
who sees every lens at once and answers what, who, when, where, why and how, then the cause and the effect. A cause is one of
``CAUSES``, so two readings are compared as they stand and not by how alike their words look.

``compare`` sets Claude beside the council: the council's cause is the one most of its weight names (a seat that says its lens does not
show the cause is left out), and each seat stands beside Claude's key for that lens. Neither sees the other's answer to the trade at hand.
The seats learn from the trades before it: ``examples`` puts Claude's last readings in their next prompt.

``likeness`` is the owner's goal: the same cause in at least ``SHARE`` of the newest trades, over ``GOAL`` trades or more (all of 20, or
49 of 50). Only the newest count, because the seats learn and their first misses should not weigh forever. Beside it stands the share that
two readers who only knew how often each cause comes up would reach by luck: agreeing that everything is "tren" is no skill.
"""

from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from typing import Any

from addons.trading.quant import council, sessions

GOAL = 20
SHARE = 0.98
WINDOW = 50               # the most trades the share is taken over
EXAMPLES = 3
CAUSES = {
    "tren": "the bigger trend carried the trade or ran against it",
    "momentum": "the push behind the price was still strong, or already spent",
    "level": "a price level stopped the price, turned it, or gave way",
    "berita": "a release or the mood of the news moved the price",
    "makro": "the dollar, yields, stocks or positioning moved the price",
    "waktu": "the hour or session: thin trading, an open, a rollover",
    "jarak": "the stop was too close or the target too far for how the price moves",
    "kebetulan": "the evidence gave no sign of it: the result is ordinary noise",
}
OUTSIDE = "luar lensa"            # a seat's answer when its own evidence does not show the cause
QUESTIONS = ("apa", "siapa", "kapan", "di_mana", "mengapa", "bagaimana")
CAUSE_LIST = "; ".join(f"{name} ({meaning})" for name, meaning in CAUSES.items())

SYSTEM = (
    "You are Claude, the teacher of a trading council. A simulated test trade has ended. Read it by 5W1H from the facts alone: the "
    "evidence every seat saw when it opened ('facts'), who backed it, the path of the price in ATR from the entry (positive is in the "
    "trade's favour) and the result. 'measured' is counted by the program: take its numbers as they are and invent none. One trade "
    "proves little: name 'kebetulan' when nothing in the evidence pointed to what happened, and never find a reason only because the "
    "result is known. "
    f"The cause is exactly one of: {CAUSE_LIST}. "
    "'lenses' is your key for each seat in 'seats': the cause that seat should name from its own lens and the path alone, or "
    f"'{OUTSIDE}' when its lens does not show the cause. Write in plain Indonesian without dashes, each text at most 30 words. Answer with "
    'JSON only: {"apa": "what happened", "siapa": "which sources and seats backed or opposed it, and who was right", "kapan": "the time '
    'and session and what they meant", "di_mana": "where the entry stood against levels, stop and target", "mengapa": "why it ended this '
    'way", "bagaimana": "how the price travelled to the exit", "cause": "one cause", "cause_why": "the evidence for that cause", '
    '"effect": "what the cause did to the price and to the result", "lesson": "what to do differently next time, or an empty string", '
    '"lenses": {"<seat key>": {"cause": "one cause or ' + OUTSIDE + '", "why": "at most 15 words"}}}'
)


def cause_of(value: Any, *, outside: bool = False) -> str:
    """The cause as one of the allowed names, or an empty string for anything else."""
    name = " ".join(str(value or "").strip().lower().replace("_", " ").split())
    return name if name in CAUSES or (outside and name == OUTSIDE) else ""


def effect_of(trade: dict[str, Any]) -> str:
    """How the price travelled, counted from the trade's best and worst point: no reader has to guess it."""
    best, worst = float(trade.get("best_atr") or 0.0), abs(float(trade.get("worst_atr") or 0.0))
    won, half_target, half_stop = float(trade.get("r") or 0.0) > 0, 0.5 * float(trade["target_atr"]), 0.5 * float(trade["stop_atr"])
    if trade.get("status") == "time":
        return "tidak sampai SL maupun TP sampai waktunya habis"
    if won:
        return "sempat turun lebih dari setengah jalan ke SL, lalu berbalik ke TP" if worst >= half_stop else "jalan searah sampai TP"
    return "sempat untung lebih dari setengah jalan ke TP, lalu berbalik ke SL" if best >= half_target else "langsung melawan sampai SL"


def measured(trade: dict[str, Any]) -> dict[str, Any]:
    """The facts of 5W1H the program knows for itself."""
    opened = float(trade["opened"])
    votes = trade.get("votes") or {}
    return {"opened_utc": dt.datetime.fromtimestamp(opened, dt.UTC).isoformat(timespec="minutes"), "session": sessions.label(opened),
            "minutes_open": round((float(trade.get("closed") or opened) - opened) / 60), "sources": trade.get("sources"),
            "seats_for": [k for k, v in votes.items() if v == trade["side"]],
            "seats_against": [k for k, v in votes.items() if v in ("buy", "sell") and v != trade["side"]],
            "price_travelled": effect_of(trade)}


def question(trade: dict[str, Any], kept: dict[str, Any], path: list[float]) -> str:
    """Claude's prompt: every seat's evidence merged once, the trade, the path and what was measured."""
    facts: dict[str, Any] = {}
    for own in kept.values():
        for name, value in own.items() if isinstance(own, dict) else ():
            if name in council.OWN_FACTS:
                continue
            if name not in facts or len(str(value)) > len(str(facts[name])):      # the seats get 6, 12 or 24 of the same candles
                facts[name] = value
    asked = {"trade": {k: trade.get(k) for k in ("symbol", "timeframe", "side", "entry", "sl", "tp", "stop_atr", "target_atr", "spread", "why")},
             "result": {k: trade.get(k) for k in ("status", "exit", "r", "bars", "best_atr", "worst_atr")}, "measured": measured(trade),
             "path_atr": path, "seats": {s["key"]: s["lens"] for s in council.LENS_SEATS}, "facts": facts}
    return "Facts:\n" + json.dumps(asked, ensure_ascii=False, separators=(",", ":"), default=str) + "\n\nJSON only."


def parse(text: str) -> dict[str, Any]:
    """Claude's reading out of its answer. Raises ValueError when it names no cause or leaves a question open."""
    start, end = text.find("{"), text.rfind("}")
    data = json.loads(text[start:end + 1]) if 0 <= start < end else None
    if not isinstance(data, dict):
        raise ValueError("jawaban Claude tanpa JSON")
    cause = cause_of(data.get("cause"))
    said = {name: council._rule_text(data.get(name)) for name in (*QUESTIONS, "cause_why", "effect", "lesson")}
    missing = [name for name in (*QUESTIONS, "effect") if not said[name]]
    if not cause or missing:
        raise ValueError(f"analisa Claude belum lengkap: {', '.join(missing) or 'sebab tidak dikenal'}")
    raw: dict[str, Any] = data["lenses"] if isinstance(data.get("lenses"), dict) else {}
    lenses = {seat: {"cause": cause_of(raw[seat].get("cause"), outside=True), "why": council._rule_text(raw[seat].get("why"))[:160]}
              for seat in council.LENS_KEYS if isinstance(raw.get(seat), dict)}
    return {**said, "cause": cause, "lenses": {k: v for k, v in lenses.items() if v["cause"]}}


def read(trade: dict[str, Any], kept: dict[str, Any], path: list[float]) -> tuple[dict[str, Any], int]:
    """Ask Claude about one ended trade. Returns its reading, or why there is none, and the calls it took."""
    trader = None
    try:
        trader = council.make_claude()
        answer = trader.ask_text(question(trade, kept, path), SYSTEM)
        calls = int(getattr(trader, "calls", 1))
        if answer is None:
            return {"error": council._failure(str(getattr(trader, "last_error", "") or ""), trader)}, calls
        return parse(answer), calls
    except Exception as exc:  # noqa: BLE001 - the seats' readings stand, and Claude is asked again later
        return {"error": str(exc)[:200] or type(exc).__name__}, int(getattr(trader, "calls", 0)) if trader is not None else 0
    finally:
        council._close(trader)


# ── beside the council ───────────────────────────────────────────────────────
def council_cause(readings: list[dict[str, Any]], weights: dict[str, float]) -> str:
    """The cause most of the council's weight names; empty when no seat names one or two causes tie."""
    sums: Counter[str] = Counter()
    for r in readings:
        if r.get("cause") in CAUSES:
            sums[r["cause"]] += weights.get(r["seat"], 1.0)      # type: ignore[assignment]
    top = sums.most_common(2)
    if not top or (len(top) == 2 and abs(top[0][1] - top[1][1]) < 1e-9):
        return ""
    return top[0][0]


def compare(teacher: dict[str, Any], readings: list[dict[str, Any]], weights: dict[str, float]) -> dict[str, Any] | None:
    """The council's cause against Claude's, and every seat against Claude's key for its lens. None without both readings."""
    if not teacher.get("cause") or all("error" in r for r in readings):
        return None
    found = council_cause(readings, weights)
    keys = teacher.get("lenses") or {}
    seats = {r["seat"]: r["cause"] == keys[r["seat"]]["cause"] for r in readings if r.get("cause") and r["seat"] in keys}
    return {"claude": teacher["cause"], "council": found, "same": found == teacher["cause"], "seats": seats}


def examples(trades: list[dict[str, Any]], seat: str) -> list[dict[str, Any]]:
    """Claude's key for this seat on the last trades both read, beside what the seat said, for the seat's next prompt."""
    out = []
    for t in trades:
        court = t.get("court") or {}
        key = ((court.get("teacher") or {}).get("lenses") or {}).get(seat)
        mine = next((r for r in court.get("seats") or [] if r.get("seat") == seat and r.get("cause")), None)
        if key and mine:
            out.append({"trade": f"{t['side']} {t['status']} {t['r']:+.2f} R", "you_said": mine["cause"], "teacher": key["cause"],
                        "teacher_why": key["why"]})
    return out[-EXAMPLES:]


def likeness(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """How many ended trades the council and Claude read the same way, whether that is the goal, and what luck alone would give.
    A trade read without any facts of its opening is left out: both can only call it chance, which says nothing about the council."""
    courts = [t.get("court") or {} for t in trades]
    found = [c["compare"] for c in courts if isinstance(c.get("compare"), dict) and c.get("facts", True)]
    same = sum(1 for c in found if c["same"])
    streak = next((i for i, c in enumerate(reversed(found)) if not c["same"]), len(found))
    n = len(found)
    claude, ours = Counter(c["claude"] for c in found), Counter(c["council"] for c in found)
    luck = sum(claude[k] * ours[k] for k in CAUSES) / n ** 2 if n else None
    newest = [c["same"] for c in reversed(found)][:WINDOW]
    reached = any(sum(newest[:size]) >= SHARE * size for size in range(GOAL, len(newest) + 1))
    pairs = [(seat, ok) for c in found for seat, ok in c["seats"].items()]
    return {"same": same, "of": n, "goal": GOAL, "share": SHARE, "recent": sum(newest[:GOAL]), "reached": reached, "streak": streak, "rate": round(same / n, 3) if n else None,
            "luck": round(luck, 3) if luck is not None else None,
            "by_seat": {k: {"same": sum(1 for s, ok in pairs if s == k and ok), "of": sum(1 for s, _ in pairs if s == k)} for k in council.LENS_KEYS}}


def cause_table(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What each cause Claude named did to the results: the trades, how many won, and their R together."""
    rows: dict[str, list[float]] = {}
    for t in trades:
        cause = ((t.get("court") or {}).get("teacher") or {}).get("cause")
        if cause and t.get("r") is not None:
            rows.setdefault(cause, []).append(float(t["r"]))
    table = [{"cause": k, "trades": len(rs), "wins": sum(1 for r in rs if r > 0), "sum_r": round(sum(rs), 2)} for k, rs in rows.items()]
    return sorted(table, key=lambda row: row["sum_r"])


__all__ = ["CAUSES", "GOAL", "OUTSIDE", "SHARE", "cause_of", "cause_table", "compare", "council_cause", "effect_of", "examples", "likeness",
           "measured", "parse", "question", "read"]
