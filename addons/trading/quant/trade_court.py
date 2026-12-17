"""Sidang hasil: the council's twelve seats read every test trade that ended, and the rules that lose are dropped.

``hold_court`` gives each seat the facts it read when the trade opened, its own vote, the price's path to the exit and the result, and
asks for the cause of the result and one lesson for its lens. Claude reads the same trade apart from them by 5W1H, and the two are
compared (``trade_teacher``). A lesson joins the seat's next prompts (``trade_lessons``) while there is room (``LESSONS_MAX``); with
the book full it is only kept in the trade's record, because a lesson that is replaced after every trade is never measured.

``prune`` measures every lesson, and every rule Claude wrote for a seat, on the test trades: how often the seat was right with the rule
in its prompt, beside how often it was right without it. A seat is right when the trade it backed won or the trade it voted against
lost; a seat that waited counts nowhere. A rule is deleted when both sides have ``MIN_USES`` trades and it is right less often than the
seat is without it, so one or two trades never decide. A rule that was reworded starts a record of its own (``council.rule_key``).
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from addons.trading.quant import council, council_drill, trade_teacher

MIN_USES = 10
TEACHER_TRIES = 12       # every half hour: a spent Claude quota comes back within hours, a missing login does not
PATH_BARS = 24           # the M5 bars of the path a seat reads, thinned evenly

SYSTEM = (
    "You are one analyst on a trading council, and a simulated test trade the council watched has ended. You get the facts of your "
    "own lens as they were when it opened ('facts'), your vote then ('my_vote'), the trade, the path of the price in ATR from the "
    "entry (positive is in the trade's favour) and the result in R. Judge only with your own lens. Write one general rule for "
    "reading your kind of evidence that would have helped here and will apply to later bars: never about this single moment, only "
    "on facts you can see, and not one you already have ('my_lessons', 'coach_notes'). One loss is often plain chance: when your "
    "evidence gave no warning, or a won trade taught nothing new, leave the lesson empty. Also name the cause of the result as your "
    f"lens shows it, exactly one of: {trade_teacher.CAUSE_LIST}; or '{trade_teacher.OUTSIDE}' when your lens does not show it. "
    "'teacher_examples' are the causes your teacher named for your lens on earlier trades beside yours: read evidence the way the "
    "teacher does, but judge this trade on its own facts. Write in plain Indonesian without dashes. "
    'Answer with JSON only: {"right": true | false, "cause": "one cause", "effect": "at most 15 words: what that cause did to the price", '
    '"why": "at most 25 words: what your evidence said and what the price did", '
    '"lesson": "one sentence of at most 250 characters, or an empty string"}'
)


def path_of(trade: dict[str, Any], bars: list[dict[str, float]]) -> list[float]:
    """The closes of the trade's M5 bars in ATR from its entry, positive in its favour, thinned to ``PATH_BARS``."""
    atr = float(trade.get("atr") or 0.0)
    if atr <= 0:
        return []
    side = 1 if trade["side"] == "buy" else -1
    start, end = float(trade["opened_bar"]), float(trade.get("exit_bar") or trade["until_bar"])
    inside = [side * (float(b["c"]) - float(trade["entry"])) / atr for b in bars if start <= float(b["t"]) < end]
    if len(inside) > PATH_BARS:
        step = (len(inside) - 1) / (PATH_BARS - 1)
        inside = [inside[round(i * step)] for i in range(PATH_BARS)]
    return [round(x, 2) for x in inside]


def _question(seat: str, trade: dict[str, Any], facts: dict[str, Any], path: list[float], taught: list[dict[str, Any]]) -> str:
    own = {k: v for k, v in facts.items() if k not in ("trade_lessons", "my_record", "my_weight")}      # its rules stay in: it is asked for a new one
    asked = {"my_vote": (trade.get("votes") or {}).get(seat) or "no vote", "my_lessons": facts.get("trade_lessons") or [],
             "trade": {k: trade.get(k) for k in ("side", "sources", "entry", "sl", "tp", "stop_atr", "target_atr", "why")},
             "result": {k: trade.get(k) for k in ("status", "r", "bars", "best_atr", "worst_atr")}, "path_atr": path,
             "teacher_examples": taught, "facts": own}
    return "Facts:\n" + json.dumps(asked, ensure_ascii=False, separators=(",", ":"), default=str) + "\n\nJSON only."


def parse(text: str) -> dict[str, Any]:
    """The seat's reading out of its answer. Raises ValueError when there is none to read."""
    start, end = text.find("{"), text.rfind("}")
    data = json.loads(text[start:end + 1]) if 0 <= start < end else None
    if not isinstance(data, dict):
        raise ValueError("jawaban tanpa JSON")
    return {"right": data.get("right") is True, "cause": trade_teacher.cause_of(data.get("cause"), outside=True),
            "effect": council._rule_text(data.get("effect"))[:160], "why": council._rule_text(data.get("why"))[:240], "lesson": council._rule_text(data.get("lesson"))}


def facts_at_open(trade: dict[str, Any], bars: list[dict[str, float]], folder: Path | None = None) -> dict[str, Any]:
    """What each seat could read when the trade opened: the facts kept then or, when none were, the chart read again from the bars closed
    by that moment (without the news and the model's view, which nobody can look up afterwards). Empty when the past is too short."""
    symbol, timeframe = trade["symbol"], trade["timeframe"]
    kept = council.facts_of(symbol, timeframe, str(trade.get("facts_id") or trade.get("council_round") or ""), folder)
    if kept or not trade.get("opened_bar"):
        return kept
    try:
        return council.lens_facts(council_drill.facts_at(symbol, timeframe, bars, float(trade["opened_bar"]), offset=float(trade["bar_offset"]),
                                                         spread=float(trade["spread"]), news=None, digits=int(trade["digits"])))
    except council.CouncilError:
        return {}


def hold_court(trade: dict[str, Any], bars: list[dict[str, float]], make_trader: Callable[[int], Any], *, now: float,
               earlier: list[dict[str, Any]] | None = None, folder: Path | None = None) -> dict[str, Any]:
    """Ask the seats and Claude about one ended trade, keep the seats' lessons and compare the two readings. ``earlier`` are the trades
    read before it. Returns the reading for the trade's record. Raises CouncilError when not one seat answered (the model is down, the
    quota is spent), so the trade stays in line and is asked about again later. Seats that were heard are not asked twice: when only
    Claude failed (``teacher_waits``), only Claude is asked again."""
    heard = trade.get("court") or {}
    symbol, timeframe = trade["symbol"], trade["timeframe"]
    kept = facts_at_open(trade, bars, folder)
    path = path_of(trade, bars)
    common = {k: trade.get(k) for k in ("symbol", "timeframe", "atr", "spread")}

    def one(seat: str) -> tuple[dict[str, Any], int]:
        trader = None
        try:
            trader = make_trader(1)
            answer = trader.ask_text(_question(seat, trade, kept.get(seat) or common, path, trade_teacher.examples(earlier or [], seat)), f"{SYSTEM} Your lens: {_lens(seat)}")
            calls = int(getattr(trader, "calls", 1))
            if answer is None:
                return {"seat": seat, "error": council._failure(str(getattr(trader, "last_error", "") or ""), trader)}, calls
            return {"seat": seat, **parse(answer)}, calls
        except Exception as exc:  # noqa: BLE001 - one seat's failure costs its reading, not the court
            return {"seat": seat, "error": str(exc)[:200]}, int(getattr(trader, "calls", 0)) if trader is not None else 0
        finally:
            council._close(trader)

    calls, readings = 0, heard.get("seats")
    if not readings:
        answers = council.in_parallel(one, council.LENS_KEYS)
        calls, readings = sum(n for _, n in answers), [r for r, _ in answers]
        if calls:
            council.note_calls(calls, now, folder)
        if all("error" in r for r in readings):
            raise council.CouncilError(f"sidang hasil ditunda: {readings[0]['error']}")
        _keep_lessons(trade, readings, now, folder)
    teacher, asked = {"off": True}, 0
    if council.claude_on(council.load_config(folder)):
        teacher, asked = trade_teacher.read(trade, kept, path)
        if asked:
            council.note_calls(asked, now, folder)
    weights = council.load(symbol, timeframe, folder)["weights"]
    return {"at": heard.get("at", now), "calls": int(heard.get("calls") or 0) + calls + asked, "path": path, "facts": bool(kept), "seats": readings,
            "teacher": teacher, "teacher_tries": int(heard.get("teacher_tries") or 0) + 1,
            "compare": trade_teacher.compare(teacher, readings, weights)}


def teacher_waits(court: dict[str, Any]) -> bool:
    """The seats were heard but Claude did not answer, and may still be asked."""
    return "error" in (court.get("teacher") or {}) and int(court.get("teacher_tries") or 0) < TEACHER_TRIES


def _keep_lessons(trade: dict[str, Any], readings: list[dict[str, Any]], now: float, folder: Path | None) -> None:
    symbol, timeframe = trade["symbol"], trade["timeframe"]
    with council.books_held(symbol, folder):
        state = council.load(symbol, timeframe, folder)
        for r in readings:
            r["kept"] = bool(r.get("lesson")) and _add(state, r["seat"], r["lesson"], now, str(trade["id"]))
        council._save_rules(symbol, state, folder)


def _lens(seat: str) -> str:
    return str(next(s["lens"] for s in council.LENS_SEATS if s["key"] == seat))


def _add(state: dict[str, Any], seat: str, text: str, now: float, trade_id: str) -> bool:
    book = state["lessons"].setdefault(seat, [])
    if len(book) >= council.LESSONS_MAX or any(x.get("text") == text for x in book):
        return False
    number = 1 + max((int(str(x.get("id"))[1:]) for b in state["lessons"].values() for x in b if str(x.get("id"))[1:].isdigit()), default=0)
    logged = [int(str(x.get("id"))[1:]) for x in state["rule_log"] if str(x.get("id", "")).startswith("l") and str(x["id"])[1:].isdigit()]
    lesson = {"id": f"l{max([number, *(n + 1 for n in logged)])}", "text": text, "at": now, "trade": trade_id}
    book.append(lesson)
    state["rule_log"].append({"at": now, "seat": seat, "op": "lesson", "id": lesson["id"], "text": text, "trade": trade_id})
    return True


# ── measuring the rules ──────────────────────────────────────────────────────
def _right(trade: dict[str, Any], seat: str) -> bool | None:
    """Whether the seat was right about an ended trade; None when it took no side or the trade ended flat."""
    vote, r = (trade.get("votes") or {}).get(seat), float(trade.get("r") or 0.0)
    if vote not in ("buy", "sell") or r == 0.0:
        return None
    return bool(vote == trade["side"]) == (r > 0)


def rule_stats(trades: list[dict[str, Any]], seat: str, key: str) -> dict[str, Any]:
    """How often the seat was right on the ended trades with the rule in its prompt, and without it."""
    tally = {True: [0, 0], False: [0, 0]}
    for trade in trades:
        right = _right(trade, seat)
        if right is None or not trade.get("council_round"):
            continue
        side = tally[key in (trade.get("rules_used") or {}).get(seat, [])]
        side[0] += right
        side[1] += 1
    (won, used), (won_without, without) = tally[True], tally[False]
    return {"right": won, "uses": used, "rate": round(won / used, 3) if used else None, "right_without": won_without, "without": without,
            "rate_without": round(won_without / without, 3) if without else None}


def losing(stats: dict[str, Any]) -> bool:
    return bool(stats["uses"] >= MIN_USES and stats["without"] >= MIN_USES and stats["rate"] < stats["rate_without"])


def prune(symbol: str, timeframe: str, trades: list[dict[str, Any]], *, now: float, folder: Path | None = None) -> list[dict[str, Any]]:
    """Delete the rules and lessons that are right less often than their seat is without them. Returns what was dropped."""
    ended = [t for t in trades if t.get("r") is not None]
    dropped: list[dict[str, Any]] = []
    with council.books_held(symbol, folder):
        state = council.load(symbol, timeframe, folder)
        for name in ("rules", "lessons"):
            for seat in council.LENS_KEYS:
                for rule in list(state[name].get(seat) or []):
                    stats = rule_stats(ended, seat, council.rule_key(rule))
                    if losing(stats):
                        state[name][seat].remove(rule)
                        row = {"at": now, "seat": seat, "op": "pruned", "id": rule["id"], "text": rule["text"], **stats}
                        state["rule_log"].append(row)
                        dropped.append(row)
        if dropped:
            council._save_rules(symbol, state, folder)
    return dropped


def rules_view(symbol: str, timeframe: str, trades: list[dict[str, Any]], folder: Path | None = None) -> list[dict[str, Any]]:
    """Every rule and lesson in force with its record, for the page."""
    state = council.load(symbol, timeframe, folder)
    ended = [t for t in trades if t.get("r") is not None]
    return [{"seat": seat, "kind": kind, "id": rule.get("id"), "text": rule.get("text"), **rule_stats(ended, seat, council.rule_key(rule))}
            for kind, name in (("aturan guru", "rules"), ("pelajaran", "lessons")) for seat in council.LENS_KEYS
            for rule in state[name].get(seat) or []]


__all__ = ["facts_at_open", "hold_court", "teacher_waits", "prune", "rules_view", "rule_stats", "losing", "path_of", "parse", "MIN_USES"]
