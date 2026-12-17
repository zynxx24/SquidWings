"""Dewan 12 analis, guru Claude: twelve LLM seats vote on every closed bar, each from its own part of the evidence, and
Claude teaches them until the council's analysis is Claude's.

Every seat is the trading LLM (``llm_trader``) with a lens: the trend, a reversal, the price levels, the clock, the news, the
macro picture, the Rust model, the candle model, momentum, similar past moments, risk, and a skeptic. A seat reads the facts
of its lens only (``SEATS``), so twelve calls give twelve views rather than one view twelve times. A seat whose own facts are
missing (no candle model, no macro series, no Rust model yet) is not asked.

Claude is the teacher, run headless on this machine (``claude_bridge.ClaudeCliTrader``) in the same round. It reads all the
evidence the seats read, the chart data and the free news alike, and answers by a method of its own: a chance on the buy
and on the sell, a side only when its expected R clears the break-even, under rules it keeps and changes itself when its
calls lose (``my_rules``). With its call comes an answer key: the side each lens should give from its own evidence. Claude's
call does not count in the vote, so the council has to reach it by itself, and every round is compared with it
(``compare``): the council's call against Claude's, and every seat against the key for its lens, the chart seats and the
news seats apart (``PARTS``). What differs is changed, every bar, for as long as it takes: Claude rewrites the rules of the
seats that read their evidence differently from its key (``coach_notes`` in their next prompts, bounded by ``RULES_MAX``,
``RULE_CHARS`` and ``COACH_MAX``, every change logged), and the weights learn to agree with Claude. The council is alike
("mirip") when its call matched Claude's in each of the last ``MATCH_WINDOW`` rounds (``likeness``). Switched off (``claude``
in the settings), as in the final version, the council works alone: the rules it was taught stay, and the weights are
judged on the market.

The vote: ``net = sum(w * s * c) / sum(w)`` over the lens seats that answered, with s = +1 buy, -1 sell, 0 wait, c the
seat's confidence and w its weight. The council buys at ``net >= THRESHOLD``, sells at ``net <= -THRESHOLD`` and waits
otherwise, or when fewer than ``QUORUM`` seats answered.

Every round is followed on the M5 bars both ways: a virtual buy at the ask and a virtual sell at the bid, each with the
reference stop and target (``memory.REFERENCE``: 1.5 and 2 ATR) and the timeframe's hold (``memory.HOLD_BARS``). A seat earns
the result of the side it voted (a wait earns 0 R) and so does the council.

The weights (Hedge): a seat's weight is multiplied by ``exp(eta * x)``, x what the seat earned in a round clipped to
``CLIP_R`` with a loss counted ``loss`` times, scaled back to a mean of 1, and a fixed ``SHARE`` is pulled to the mean so a
seat can come back. What a seat earns depends on the target (``TARGETS``): +1 or -1 for matching Claude's key for its lens,
+1 or -1 for matching Claude's call, or the R of its side. No single learning rate or target is trusted: every pair of
``TARGETS`` and ``LEARNERS`` keeps its own weights, replayed over the stored rounds in time order, each round decided with
the weights that book had before it (a market result counts from the time its trades ended). While Claude sits the books
are judged on how often their call matched Claude's over the last ``META_WINDOW`` rounds, otherwise on the R their calls
earned. The live weights mix the books by ``exp(meta * score)``, meta ``META_ETA``, or ``META_ETA_BAD`` while more than
``GATE_MAX_LOSSES`` of the last ``GATE_TRADES`` rounds missed (Claude's call, or the market), so bad results move the
weights more.

The record is honest about chance: beside the council stand a coin (the mean of the buy and the sell), always buy and always
sell, on the same rounds. Real orders are decided elsewhere (``ai_trading``), on the test trades that really followed from a
round. There is no backtest on history: the model may know old prices, so only rounds asked live count.

One round per bar, shared by the loop and the AI trading run (``round_for_bar``), and the model calls per day are capped. The
rounds, the weights and the rules live in ``FOLDER/rounds-<symbol>-<timeframe>.json`` (the newest ``KEEP`` rounds), the
settings in ``FOLDER/config.json``. ``TRADING_COUNCIL=off`` keeps the loop from starting.
"""

from __future__ import annotations

import bisect
import contextlib
import datetime as dt
import heapq
import json
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import (
    claude_bridge,
    evidence,
    freedata,
    market_view,
    memory,
    riskmath,
    sessions,
)
from brain.utils.logger import get_logger
from brain.utils.platform_compat import ProcessLock

logger = get_logger(__name__)

FOLDER = Path(os.getenv("TRADING_COUNCIL_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "council")
KEEP = 500
ETA = 0.1                 # hedge()'s default rate; the live weights come from LEARNERS
SHARE = 0.02              # the share of every weight pulled back to the mean after each scored round
CLIP_R = 2.0
# (learning rate, how many times a loss counts): from slow and even to fast and hard on losses.
LEARNERS: tuple[tuple[float, float], ...] = tuple((eta, loss) for eta in (0.05, 0.15, 0.4, 1.0) for loss in (1.0, 2.0))
# What a book of weights learns from: Claude's key for each lens, Claude's call, or the market's R.
TARGETS = ("lens", "call", "market")
META_ETA, META_ETA_BAD = 0.5, 1.0     # how fast the mix moves to the book that scores; faster while the results are bad
META_WINDOW = 60                      # the rounds a book is judged on
MATCH_WINDOW = 24                     # the rounds the likeness to Claude is read over (a day of H1 bars)
CLAUDE_KEY = "claude"
CLAUDE_TIMEOUT_S = 180.0
RULES_MAX = {"claude": 6, "seat": 3}  # the rules Claude keeps for itself, and for each other seat
RULE_CHARS = 300
COACH_MAX = 6                         # rule changes Claude may make to the seats in one round
REVIEW_ROUNDS = 2                     # rounds whose differences Claude reviews in one round
RULE_LOG_KEEP = 200
LESSONS_MAX = 3                       # lessons from ended test trades a seat reads at once (``trade_court`` writes and drops them)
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
CALLS_MIN, CALLS_MAX = 12, 2000         # a daily limit; 0 is no limit
DEFAULTS: dict[str, Any] = {"enabled": False, "symbol": "", "timeframe": "H1", "max_calls_day": 360, "claude": True}
SYMBOL_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
SIDES = {"buy": 1, "sell": -1, "none": 0}
SIDE_WORDS = {"buy": "beli", "sell": "jual", "none": "tunggu"}

SEATS: tuple[dict[str, Any], ...] = (
    {"key": "tren", "label": "Tren", "facts": ("candles_long", "daily", "momentum"),
     "lens": "Trend follower. Trade with the bigger trend: the daily trend and the last 24 bars. Wait when the trend is flat "
             "or the two disagree."},
    # momentum: the size of the move it fades. Its rules name the 12 and 24 bar moves, and from 12 candles alone it
    # guessed "more than 3 ATR" for a move of 2.49 ATR (live H1, 2026-12-16 10:00 UTC)
    {"key": "balik", "label": "Pembalikan", "facts": ("candles", "levels", "daily", "momentum"),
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
             "a side right before a high-impact release. A mood label alone (risk-off, risk-on), without a news brief "
             "about this symbol, is weak evidence: it moves the chance a few points at most, so by itself it does not "
             "clear the break-even."},
    {"key": "makro", "label": "Makro", "facts": ("macro", "daily"),
     "lens": "Macro: real yields, breakevens, the dollar, VIX, stocks and futures positioning. For gold, rising real yields "
             "and a rising dollar weigh on it, fear (VIX up, stocks down) supports it."},
    {"key": "kuant", "label": "Kuant", "facts": ("model", "plan_math"),
     "lens": "Quant: the Rust model's chances and expected value for each plan, and its exam on weeks it never saw. "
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
     "lens": "Risk manager: you judge whether a trade is worth taking, not which way the market goes. Room to the next "
             "level in a direction (levels.room_up_atr for a buy, levels.room_down_atr for a sell) of at least "
             "exits.target_atr, a spread small against the stop, and no high-impact release soon only allow a side; they "
             "never choose it. The side comes from plan_math, the model's chances for its own plans, and only when "
             "model_exam_passed is true: take a side when its plan's chance clears exits.break_even_win_rate and the "
             "room, spread and calendar allow it. Otherwise answer none."},
    {"key": "skeptis", "label": "Pembantah", "facts": ("candles_short", "model_best", "news_mood", "daily"),
     "lens": "Skeptic: find the strongest case against the obvious trade. Take the side that survives your own "
             "objections; wait when neither does."},
    {"key": CLAUDE_KEY, "label": "Claude", "by": "claude",
     "facts": ("candles_long", "daily", "momentum", "levels", "time", "news", "risk_news", "macro", "model", "plan_math",
               "history", "candle_model"),
     "lens": "The teacher: all the evidence read as chances (p_buy, p_sell, the expected R of each side against the "
             "break-even) under rules of its own, and the answer key for every lens."},
)
SEAT_KEYS = tuple(s["key"] for s in SEATS)
LENS_SEATS = tuple(s for s in SEATS if s["key"] != CLAUDE_KEY)
LENS_KEYS = tuple(s["key"] for s in LENS_SEATS)
NEWS_LENSES = ("berita", "makro")     # the seats that read the free news and macro data; the others read the chart
PARTS: dict[str, tuple[str, ...]] = {"grafik": tuple(k for k in LENS_KEYS if k not in NEWS_LENSES), "berita": NEWS_LENSES}
# The facts a group of ``facts_pool`` gives a seat, by the names Claude reads them under (a group not named here gives
# one fact of its own name), so Claude can key each seat on what that seat saw.
READS = {"candles_long": "last_candles (24)", "candles": "last_candles (the last 12)", "candles_short": "last_candles (the last 6)",
         "news": "news_mood, news_brief, high_impact_soon, next_high_impact", "risk_news": "high_impact_soon, next_high_impact",
         "model_best": "model.best_buy, model.best_sell, model.exam.passed", "plan_math": "plan_math, model_exam_passed",
         "history": "similar_past, similar_count, conditions_now, regime_now, unusual_now"}
FACTS_KEEP = 200                      # rounds whose seat facts are kept, so the seats can be asked again on them (``replay``)
OWN_FACTS = ("my_record", "my_weight", "coach_notes", "trade_lessons")    # a seat's facts about itself, not the market
DRILL = "latihan"                     # the "timeframe" the drills on past moments are stored under (``council_drill``)

SYSTEM = (
    "You are one of the analysts on a trading council for one symbol on intraday bars. Each analyst reads only the "
    "evidence of its own lens, so judge from your facts alone and answer none when they show no edge. Every vote is "
    "followed the same way: a position opened now at the ask (buy) or the bid (sell) with the stop and target in 'exits' "
    "(in ATR), closed at whichever is touched first or at the end of the hold. It only pays when it is right more often "
    "than exits.break_even_win_rate. A none neither wins nor loses. 'my_record' is how your own votes ended, and your "
    "weight on the council follows it: keep what won, change what lost. 'coach_notes' are rules your teacher wrote after "
    "your reading of your evidence differed from the teacher's: apply them unless your facts clearly say otherwise. "
    "'trade_lessons' are what you wrote yourself after test trades ended: weigh them the same way. Confidence is "
    "your chance that the target comes before the stop; take a side only when that chance is above "
    "exits.break_even_win_rate, otherwise answer none. Answer with JSON only: "
    '{"side": "buy" | "sell" | "none", "confidence": 0.0-1.0, "why": "at most 20 words in plain Indonesian, no dashes"}'
)

CLAUDE_SYSTEM = (
    "You are Claude, the teacher of a trading council for one symbol on intraday bars. Twelve seats each read one lens of "
    "the evidence ('seat_lenses'); you read all of it, the chart data and the free news alike. Your call does not count in "
    "the council's vote: the council has to reach your analysis by itself. Every round each seat is compared with your key "
    "for its lens, and the council's call with your keys counted the council's way: the weighted net of the keys of the "
    "seats that answer ('seat_weights'), buy or sell only at 0.2 or more with at least 8 seats answering. Never move your "
    "call or a key toward the seats to look alike: they move to you. Your answer has four parts. "
    "1) Your call. Put a number on p_buy, the chance a buy opened now at the ask reaches its target before its stop within "
    "the hold ('exits', in ATR), and on p_sell for a sell at the bid. The expected R of a side is p * target_atr / stop_atr "
    "- (1 - p) - spread_vs_atr / stop_atr. Take the side with the higher expected R only when it is above 0.05 R and its p "
    "is above exits.break_even_win_rate; otherwise answer none. A none neither wins nor loses. Apply 'my_rules', your own "
    "rules. 'my_recent' is how your last calls ended and what each side paid: when a call lost or a clear move was missed, "
    "change the rule that led there (my_rules ops: add a rule, drop one by id, or edit one by id); when your calls pay, "
    "change nothing. Your own call is scored on the market, but the council is held to your keys' count. When the two "
    "differ ('your_call' and 'your_keys_counted' in 'review'), one is wrong: you keyed a seat's evidence too weakly, or "
    "your call was thinner than the evidence; change the rule that led there, and never bend a key only to reach your "
    "call. Keep at most 6 rules, each one plain sentence of at most 300 characters. "
    "2) The key: for every seat in 'seat_lenses', the answer that seat should give from the facts it reads ('reads') alone, "
    "under its lens and its rules ('rules' there) as you leave them this round, read the way you read them, under the rule "
    "every seat follows: confidence is the chance its target comes before its stop, and a side only when that chance is "
    "above exits.break_even_win_rate, otherwise none. A key never goes against a rule you keep: when you read a seat's "
    "evidence differently from its rules, fix the rule in 'coach' and key by the rule as fixed. Add a short reason. "
    "3) Teaching: 'review' holds recent rounds where seats differed from your key, or a call differed from your keys' "
    "count, each seat's side, confidence and reason beside your key, and the rules it has now. For each seat that differed, write or fix one rule that would make it read "
    "its kind of evidence the way you do: a general rule for its lens, never one about that single moment, and only on "
    "facts in that seat's 'reads': a seat cannot follow a rule about a number it never sees. Seats that "
    "match least come first ('match_by_seat'); when 'likeness.bad' is true, change more, up to 6 seats. Drop a rule that "
    "did not help. Each seat keeps at most 3 rules, each one plain sentence of at most 300 characters; a rule that ends "
    "in \u2026 was cut, so write it again whole and shorter. "
    "Write rules, keys and why in plain Indonesian without dashes. Answer with JSON only: "
    '{"side": "buy" | "sell" | "none", "confidence": 0.0-1.0 (your p of the side you take, or of the better side), '
    '"p_buy": 0.0-1.0, "p_sell": 0.0-1.0, "why": "at most 25 words", '
    '"lenses": {"<seat key>": {"side": "buy" | "sell" | "none", "confidence": 0.0-1.0, "why": "at most 12 words"}}, '
    '"my_rules": [{"op": "add" | "drop" | "edit", "id": "rule id for drop and edit", "text": "the rule"}], '
    '"coach": [{"seat": "seat key", "op": "add" | "drop" | "edit", "id": "rule id for drop and edit", "text": "the rule"}]}'
)

MACRO_NAMES = {"mc_ry10_d5": "real_yield_10y_change_5d_pts", "mc_ry10_d20": "real_yield_10y_change_20d_pts",
               "mc_be10_d5": "breakeven_10y_change_5d_pts", "mc_dxy_r5": "dollar_index_5d_pct",
               "mc_dxy_r20": "dollar_index_20d_pct", "mc_vix_z": "vix_vs_last_year_z", "mc_spx_r5": "sp500_5d_pct",
               "mc_cot_net": "cot_managed_money_net_rank_3y", "mc_cot_d4": "cot_net_change_4w_x10"}


class CouncilError(ValueError):
    """Why the council cannot sit now, in words for the panel."""


def system_for(seat: dict[str, Any]) -> str:
    if seat["key"] == CLAUDE_KEY:
        return CLAUDE_SYSTEM
    return f"{SYSTEM} Your seat: {seat['key']}. Your lens: {seat['lens']}"


def claude_on(cfg: dict[str, Any]) -> bool:
    """Whether the Claude seat sits: the page's switch, and ``TRADING_COUNCIL_CLAUDE`` (off in the tests)."""
    return bool(cfg.get("claude", True)) and os.getenv("TRADING_COUNCIL_CLAUDE", "on").strip().lower() not in (
        "off", "0", "false", "no")


def make_claude() -> Any:
    """The Claude seat's model: Claude Code headless on this machine, run from the council's folder so no project
    instructions load. Swapped for a fake in the tests."""
    FOLDER.mkdir(parents=True, exist_ok=True)
    return claude_bridge.ClaudeCliTrader(timeout_s=CLAUDE_TIMEOUT_S, cwd=FOLDER.resolve())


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
            raise CouncilError(f"Panggilan per hari harus angka {CALLS_MIN} sampai {CALLS_MAX}, atau 0 untuk tanpa batas.") from exc
        if calls != 0 and not CALLS_MIN <= calls <= CALLS_MAX:
            raise CouncilError(f"Panggilan per hari harus angka {CALLS_MIN} sampai {CALLS_MAX}, atau 0 untuk tanpa batas.")
        current["max_calls_day"] = calls
    if "enabled" in body:
        current["enabled"] = bool(body["enabled"])
    if "claude" in body:
        current["claude"] = bool(body["claude"])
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
    """One round at a time per symbol and timeframe, so the loop and the AI trading run never ask the same bar twice."""
    with _guard:
        if len(_round_locks) > 64:          # symbols come and go; only the ones sitting now must keep their lock
            for key in [k for k, lk in _round_locks.items() if not lk.locked()]:
                del _round_locks[key]
        return _round_locks.setdefault((symbol, timeframe), threading.Lock())


def _safe(symbol: str) -> str:
    return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in symbol)[:32]


def _rounds_path(symbol: str, timeframe: str, folder: Path | None) -> Path:
    if timeframe == DRILL:      # the drills (council_drill.py) are kept apart from the live record and its call budget
        return (folder or FOLDER) / f"drills-{_safe(symbol)}.json"
    return (folder or FOLDER) / f"rounds-{_safe(symbol)}-{timeframe}.json"


def _rules_path(symbol: str, folder: Path | None) -> Path:
    """Claude's rules and their log, one book per symbol: a rule for reading a lens holds on every timeframe."""
    return (folder or FOLDER) / f"rules-{_safe(symbol)}.json"


def _facts_dir(symbol: str, timeframe: str, folder: Path | None) -> Path:
    return (folder or FOLDER) / "facts" / f"{_safe(symbol)}-{timeframe}"


def _num(value: Any, default: float) -> float:
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def load(symbol: str, timeframe: str, folder: Path | None = None) -> dict[str, Any]:
    """The weights, the rounds, the rules Claude keeps and their log, and the learning rates' standing, of one symbol and
    timeframe (a fresh council when there is no file yet)."""
    raw: Any = {}
    with contextlib.suppress(OSError, ValueError):
        raw = json.loads(_rounds_path(symbol, timeframe, folder).read_text(encoding="utf-8"))
    raw = raw if isinstance(raw, dict) else {}
    weights = raw.get("weights") if isinstance(raw.get("weights"), dict) else {}
    rounds = raw.get("rounds") if isinstance(raw.get("rounds"), list) else []
    book: Any = None
    with contextlib.suppress(OSError, ValueError):
        book = json.loads(_rules_path(symbol, folder).read_text(encoding="utf-8"))
    book = book if isinstance(book, dict) else raw          # before the book was shared, each timeframe kept its own
    rules = book.get("rules") if isinstance(book.get("rules"), dict) else {}
    log = book.get("rule_log") if isinstance(book.get("rule_log"), list) else []
    lessons = book.get("lessons") if isinstance(book.get("lessons"), dict) else {}
    return {"weights": {k: _num(weights.get(k), 1.0) for k in SEAT_KEYS}, "rounds": [r for r in rounds if isinstance(r, dict)],
            "rules": {k: [x for x in (rules.get(k) or []) if isinstance(x, dict)] for k in SEAT_KEYS},
            "lessons": {k: [x for x in (lessons.get(k) or []) if isinstance(x, dict)] for k in LENS_KEYS},
            "rule_log": [x for x in log if isinstance(x, dict)],
            "learning": raw.get("learning") if isinstance(raw.get("learning"), dict) else None}


def _save(symbol: str, timeframe: str, state: dict[str, Any], folder: Path | None) -> None:
    _write(_rounds_path(symbol, timeframe, folder), {
        "weights": state["weights"], "rounds": state["rounds"][-KEEP:], "learning": state.get("learning")})


def _save_rules(symbol: str, state: dict[str, Any], folder: Path | None) -> None:
    """Write the symbol's rule book. Only under ``rules_held``: a drill run in another process teaches the same book."""
    _write(_rules_path(symbol, folder), {"rules": state.get("rules") or {}, "lessons": state.get("lessons") or {},
                                         "rule_log": (state.get("rule_log") or [])[-RULE_LOG_KEEP:]})


@contextlib.contextmanager
def rules_held(symbol: str, folder: Path | None = None, wait_s: float = 30.0) -> Iterator[None]:
    """Hold the symbol's rule book against every other process (the server's rounds and a drill run both teach it), so
    one never writes over rules the other wrote between its read and its write."""
    lock = ProcessLock(_rules_path(symbol, folder).with_suffix(".lock"))
    deadline = time.monotonic() + wait_s
    while not lock.acquire():
        if time.monotonic() > deadline:
            raise CouncilError("Buku aturan dewan sedang ditulis proses lain terlalu lama. Coba lagi sebentar lagi.")
        time.sleep(0.05)
    try:
        yield
    finally:
        lock.release()


@contextlib.contextmanager
def books_held(symbol: str, folder: Path | None = None) -> Iterator[None]:
    """Hold the rule book against this process's rounds and every other process, to change it outside a round."""
    with _file_lock, rules_held(symbol, folder):
        yield


def in_parallel[T](work: Callable[[str], T], seats: tuple[str, ...]) -> list[T]:
    """``work`` for every seat, ``WORKERS`` at a time, the results in seat order."""
    with ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="council-court") as pool:
        return list(pool.map(work, seats))


def _keep_facts(symbol: str, timeframe: str, round_id: str, facts: dict[str, Any], folder: Path | None) -> None:
    """The facts each seat of a round read, for ``replay``; the newest ``FACTS_KEEP`` rounds are kept."""
    where = _facts_dir(symbol, timeframe, folder)
    _write(where / f"{round_id}.json", facts)
    kept = sorted(where.glob("*.json"), key=lambda path: path.stat().st_mtime)
    for old in kept[:-FACTS_KEEP]:
        old.unlink(missing_ok=True)


def find(symbol: str, timeframe: str, bar: float, folder: Path | None = None) -> dict[str, Any] | None:
    """The round already held on the bar that closed at ``bar`` (on the bars' clock), or None."""
    return next((r for r in reversed(load(symbol, timeframe, folder)["rounds"]) if _num(r.get("bar"), -1.0) == bar), None)


def rule_key(rule: dict[str, Any]) -> str:
    """A rule as it was worded at one time: an edited rule keeps its id and starts a record of its own."""
    return f"{rule.get('id')}@{int(_num(rule.get('at'), 0.0))}"


def note_calls(calls: int, now: float, folder: Path | None = None) -> None:
    """Count model calls the seats spent outside a round (reading an ended test trade) against the day's budget."""
    day = str(int(now // 86400))
    path = (folder or FOLDER) / "extra-calls.json"
    with _file_lock:
        _write(path, {day: _extra_calls(int(day), folder) + int(calls)})


def _extra_calls(day: int, folder: Path | None) -> int:
    with contextlib.suppress(OSError, ValueError, AttributeError):
        return int(_num(json.loads(((folder or FOLDER) / "extra-calls.json").read_text(encoding="utf-8")).get(str(day)), 0.0))
    return 0


def facts_of(symbol: str, timeframe: str, round_id: str, folder: Path | None = None) -> dict[str, Any]:
    """What each seat of a round read, by seat; empty when the round's facts are no longer kept."""
    with contextlib.suppress(OSError, ValueError):
        kept = json.loads((_facts_dir(symbol, timeframe, folder) / f"{round_id}.json").read_text(encoding="utf-8"))
        return kept if isinstance(kept, dict) else {}
    return {}


def calls_today(now: float | None = None, folder: Path | None = None) -> int:
    """Model calls spent today (UTC) by every council on this machine, its rounds and its readings of ended trades."""
    day = int((time.time() if now is None else now) // 86400)
    used = _extra_calls(day, folder)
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
    """Why a round may not be asked today, or nothing. A limit of 0 is no limit."""
    if limit == 0:
        return ""
    used = calls_today(now, folder)
    if used + len(SEATS) <= limit:
        return ""
    return (f"Anggaran panggilan hari ini habis: {used} dari {limit} terpakai, satu ronde {len(SEATS)} panggilan. "
            "Naikkan batasnya di data/council/config.json (max_calls_day, 0 = tanpa batas) atau tunggu hari berikutnya (UTC).")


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
    """Every group of facts a seat may read, from ``evidence.build_context`` and the bars. The past moments
    (``history``) come without a Rust model; the groups that quote the model wait for one."""
    market = context.get("market") or {}
    seen = bool(market.get("ok"))
    ok = seen and bool(market.get("model"))
    exam = market.get("exam") or {}
    news = {k: context.get(k) for k in ("news_mood", "high_impact_soon", "next_high_impact", "news_brief")}
    return {
        "candles_long": {"last_candles": evidence.candles(bars, atr, count=24, offset=offset)},
        "candles": {"last_candles": evidence.candles(bars, atr, count=12, offset=offset)},
        "candles_short": {"last_candles": evidence.candles(bars, atr, count=6, offset=offset)},
        "daily": _only(daily=context.get("daily")),
        "momentum": _only(momentum=momentum(bars, atr)),
        "levels": _only(levels=context.get("levels")),
        "time": _only(time=context.get("time")),
        "news": _only(**news) if _filled(news["news_mood"]) or _filled(news["news_brief"]) else {},
        "risk_news": _only(high_impact_soon=news["high_impact_soon"], next_high_impact=news["next_high_impact"]),
        "news_mood": _only(news_mood=news["news_mood"]),
        "macro": _only(macro=macro_block(symbol, now)),
        "model": _only(model={k: market.get(k) for k in ("exam", "model_would_trade", "entry_threshold_atr", "plans_ranked",
                                                        "best_buy", "best_sell")}) if ok else {},
        "model_best": _only(model={"best_buy": market.get("best_buy"), "best_sell": market.get("best_sell"),
                                   "exam_passed": exam.get("passed")}) if ok else {},
        "plan_math": _only(plan_math=context.get("plan_math"), model_exam_passed=bool(exam.get("passed")) if ok else None),
        "history": _only(**{k: market.get(k) for k in ("similar_past", "similar_count", "conditions_now", "regime_now",
                                                       "unusual_now")}) if seen else {},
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
    """A seat's failure in words for the page. A timeout says how long the seat waited."""
    if text.startswith("TimeoutError"):
        waited = _num(getattr(trader, "timeout_s", 0.0), 0.0)
        return f"tidak menjawab dalam {waited:.0f} detik" if waited > 0 else "tidak menjawab tepat waktu"
    return re.sub(r"^[A-Za-z]*(Error|Exception): ", "", text)[:200] or "jawaban tidak terbaca"


def seats_were_down(rounds: list[dict[str, Any]]) -> bool:
    """True when the last round asked lens seats and not one of them answered: the seats' model was down then."""
    if not rounds:
        return False
    asked = [v for v in rounds[-1].get("votes", []) if v.get("seat") in LENS_KEYS and _num(v.get("calls"), 0.0) > 0]
    return bool(asked) and not any(v.get("side") in SIDES for v in asked)


def _not_asked(asked: list[tuple[dict[str, Any], dict[str, Any] | None, str]], reasons: list[str], first: int,
               tried: dict[str, Any]) -> list[dict[str, Any]]:
    """The votes of a round whose first seat failed while the seats' model was down: no other seat and not Claude was asked."""
    why = f"tidak ditanya: model kursi masih gagal ({tried.get('error') or 'tidak menjawab'})"[:200]
    return [tried if i == first else
            {"seat": seat["key"], "side": None, "error": reasons[i] or "tidak ada data untuk sudut pandang ini", "calls": 0}
            if facts is None else {"seat": seat["key"], "side": None, "error": why, "calls": 0}
            for i, (seat, facts, _) in enumerate(asked)]


def ask_seats(asked: list[tuple[dict[str, Any], dict[str, Any] | None, str]], make_trader: Callable[[int], Any],
              claude: Callable[[], Any] | None = None, *, probe: bool = False) -> list[dict[str, Any]]:
    """Each seat's vote in seat order, ``WORKERS`` model calls at a time, one model client per seat. Claude's call (its client
    from ``claude``) runs on a thread of its own from the start: it is the slowest answer and goes to another service, so it
    never waits for a free seat. A seat that sits out says why, a seat that fails gives no vote; when no model can be had at
    all, CouncilError says why before any call. With ``probe`` (the seats' model was down last round) one seat is asked
    first, and when it fails again nobody else is: Claude's call costs the owner's quota and teaches nothing without seats."""
    traders: list[Any] = []
    reasons = [why for _, _, why in asked]
    try:
        for i, (seat, facts, _) in enumerate(asked):
            if facts is None:
                traders.append(None)
            elif seat["key"] == CLAUDE_KEY:
                try:
                    traders.append(claude() if claude is not None else None)
                except Exception as exc:  # noqa: BLE001 - only Claude's seat sits out
                    traders.append(None)
                    reasons[i] = f"Claude tidak bisa disiapkan: {exc}"[:200]
            else:
                traders.append(make_trader(1))
    except Exception as exc:
        for trader in traders:
            _close(trader)
        raise CouncilError(f"Model LLM tidak tersedia: {getattr(exc, 'detail', None) or exc}") from exc

    def one(i: int) -> dict[str, Any]:
        (seat, facts, _), trader = asked[i], traders[i]
        if facts is None or trader is None:
            return {"seat": seat["key"], "side": None, "error": reasons[i] or "tidak ada data untuk sudut pandang ini", "calls": 0}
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
        vote = {"seat": seat["key"], "side": answer["side"], "confidence": round(_num(answer.get("confidence"), 0.5), 3),
                "why": str(answer.get("why", ""))[:200], "latency_ms": answer.get("latency_ms"), **spent}
        if seat["key"] == CLAUDE_KEY:
            vote.update(claude_extras(str(getattr(trader, "raw", "") or "")))
        return vote

    try:
        done: dict[int, dict[str, Any]] = {}
        first = next((i for i, (seat, facts, _) in enumerate(asked) if facts is not None and seat["key"] != CLAUDE_KEY), None)
        if probe and first is not None:
            done[first] = one(first)
            if done[first].get("side") not in SIDES:
                return _not_asked(asked, reasons, first, done[first])
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="council-claude") as alone, \
                ThreadPoolExecutor(max_workers=WORKERS, thread_name_prefix="council-seat") as pool:
            futures = {i: (alone if seat["key"] == CLAUDE_KEY else pool).submit(one, i)
                       for i, (seat, _, _) in enumerate(asked) if i not in done}
            return [done[i] if i in done else futures[i].result() for i in range(len(asked))]
    finally:
        for trader in traders:
            _close(trader)


# ── Claude's rules and its coaching ──────────────────────────────────────────
def _rule_text(value: Any) -> str:
    """A rule as one plain line: no dashes, no line breaks, at most ``RULE_CHARS``. A longer one is cut at a word and ends
    in "…", so a seat and Claude both see it is not whole (Claude is told to write such a rule again). Cut silently in
    the middle of a word, a rule lost its "otherwise none" and the seat obeyed half of it."""
    text = " ".join(str(value or "").replace("\u2014", ", ").replace("\u2013", ", ").split())
    if len(text) <= RULE_CHARS:
        return text
    head = text[:RULE_CHARS - 1]
    return (head[:head.rfind(" ")] if " " in head else head).rstrip(" ,;:") + "\u2026"


def _rule_ops(raw: Any, *, coach: bool, limit: int) -> list[dict[str, str]]:
    """The rule changes in Claude's answer that can be applied: a known op, a seat Claude may coach, an id where one is
    needed and a text where one is needed, at most ``limit``."""
    out: list[dict[str, str]] = []
    for item in raw if isinstance(raw, list) else []:
        if len(out) >= limit:
            break
        if not isinstance(item, dict) or str(item.get("op", "")).strip().lower() not in ("add", "drop", "edit"):
            continue
        entry = {"op": str(item["op"]).strip().lower()}
        if coach:
            seat = str(item.get("seat", "")).strip().lower()
            if seat not in SEAT_KEYS or seat == CLAUDE_KEY:
                continue
            entry["seat"] = seat
        if entry["op"] != "add":
            entry["id"] = str(item.get("id", "")).strip()[:12]
        if entry["op"] != "drop":
            entry["text"] = _rule_text(item.get("text"))
        if entry.get("id") == "" or entry.get("text") == "":
            continue
        out.append(entry)
    return out


def claude_extras(raw: str) -> dict[str, Any]:
    """What Claude's answer holds beyond the vote: its two chances, its key (the side each lens should give), and the rule
    changes for itself and for the seats it teaches. Empty when the answer has no readable JSON."""
    try:
        start, end = raw.find("{"), raw.rfind("}")
        data = json.loads(raw[start:end + 1]) if 0 <= start < end else None
    except ValueError:
        data = None
    if not isinstance(data, dict):
        return {}
    out: dict[str, Any] = {}
    for key in ("p_buy", "p_sell"):
        value = _num(data.get(key), -1.0)
        if 0.0 <= value <= 1.0:
            out[key] = round(value, 3)
    lenses: dict[str, Any] = data["lenses"] if isinstance(data.get("lenses"), dict) else {}
    keys = {seat: {"side": str(item["side"]).strip().lower(),
                   "confidence": round(min(1.0, max(0.0, _num(item.get("confidence"), 0.5))), 3),
                   "why": _rule_text(item.get("why"))[:120]}
            for seat, item in ((k, lenses.get(k)) for k in LENS_KEYS)
            if isinstance(item, dict) and str(item.get("side", "")).strip().lower() in SIDES}
    if keys:
        out["lenses"] = keys
    changes = {"my_rules": _rule_ops(data.get("my_rules"), coach=False, limit=RULES_MAX["claude"]),
               "coach": _rule_ops(data.get("coach"), coach=True, limit=COACH_MAX)}
    if changes["my_rules"] or changes["coach"]:
        out["changes"] = changes
    return out


def _next_rule_id(state: dict[str, Any]) -> str:
    used = [x.get("id") for book in state["rules"].values() for x in book] + [x.get("id") for x in state["rule_log"]]
    numbers = [int(str(i)[1:]) for i in used if re.fullmatch(r"r\d{1,9}", str(i or ""))]
    return f"r{max(numbers, default=0) + 1}"


def apply_rules(state: dict[str, Any], ops: list[tuple[str, dict[str, str]]], *, at: float, round_id: str,
                drill: bool = False) -> list[dict[str, Any]]:
    """Apply rule changes to the seats' rule books within ``RULES_MAX`` (a full book gives up its oldest rule to a new one)
    and log each change made, marked when a drill on a past moment taught it. Returns the log rows."""
    made: list[dict[str, Any]] = []
    for seat, op in ops:
        book = state["rules"].setdefault(seat, [])
        cap = RULES_MAX["claude" if seat == CLAUDE_KEY else "seat"]
        row: dict[str, Any] = {"at": at, "round": round_id, "seat": seat, "op": op["op"], **({"drill": True} if drill else {})}
        if op["op"] == "add":
            if len(book) >= cap:
                row["replaced"] = book.pop(0)["id"]
            row["id"] = _next_rule_id(state)
            book.append({"id": row["id"], "text": op["text"], "at": at, "round": round_id})
        else:
            found = next((x for x in book if x.get("id") == op["id"]), None)
            if found is None:
                continue
            row["id"] = op["id"]
            if op["op"] == "drop":
                book.remove(found)
            else:
                found.update(text=op["text"], at=at, round=round_id)
        if op.get("text"):
            row["text"] = op["text"]
        made.append(row)
        state["rule_log"].append(row)
    return made


def _iso(at: Any) -> str:
    return dt.datetime.fromtimestamp(_num(at, 0.0), dt.UTC).isoformat(timespec="minutes")


def compare(votes: list[dict[str, Any]], decision: str, weights: dict[str, float] | None = None) -> dict[str, Any] | None:
    """A round against Claude's analysis. Every lens seat that answered is set against Claude's key for its lens, and the
    council's call against Claude's keys counted the council's way (``tally`` over the keys of the seats that answered,
    with the round's ``weights``), kept as ``claude``: a council whose seats all give their keys makes exactly that call,
    so every call alike can be reached. Claude's own call stays beside it (``claude_own``) and is scored on the market.
    Until 2026-12-16 the council was held to the own call, and 6 of 37 drills were thin sells whose keys added up to only
    -0.10 to -0.16, a call no council could reach (the owner asked for that gap closed). When Claude keyed fewer than
    ``QUORUM`` of the seats that answered, its own call is the one compared. None when Claude gave no call, or when fewer
    than ``QUORUM`` lens seats answered: a council that could not sit made no call, and counting its "none" as matching
    Claude's would be a false match."""
    claude = next((v for v in votes if v.get("seat") == CLAUDE_KEY and v.get("side") in SIDES), None)
    answered = [v for v in votes if v.get("seat") in LENS_KEYS and v.get("side") in SIDES]
    if claude is None or len(answered) < QUORUM:
        return None
    keys = claude.get("lenses") or {}
    keyed = [{"seat": v["seat"], "side": keys[v["seat"]]["side"], "confidence": keys[v["seat"]].get("confidence")}
             for v in answered if (keys.get(v["seat"]) or {}).get("side") in SIDES]
    counted = tally(keyed, weights or {}) if len(keyed) >= QUORUM else None
    held_to = counted["decision"] if counted else claude["side"]
    seats = {v["seat"]: v["side"] == keys[v["seat"]]["side"] for v in answered if v["seat"] in keys}
    return {"claude": held_to, "claude_own": claude["side"], "keys_net": counted["net"] if counted else None,
            "council": decision, "same": decision == held_to, "seats": seats}


def _own_differs(found: dict[str, Any]) -> bool:
    """Claude's own call was not what its keys add up to (rounds before 2026-12-16 hold only the own call)."""
    return found.get("claude_own", found.get("claude")) != found.get("claude")


def likeness(rounds: list[dict[str, Any]], window: int = MATCH_WINDOW) -> dict[str, Any]:
    """How alike the council and Claude were over the last ``window`` rounds Claude answered: the calls, every seat against
    the key, the chart seats and the news seats apart, each seat, and the matching calls in a row. ``reached`` is the goal,
    every call of a full window the same; ``bad`` means more than ``GATE_MAX_LOSSES`` of the last ``GATE_TRADES`` differed."""
    compared = [r["compare"] for r in rounds if isinstance(r.get("compare"), dict)]
    recent = compared[-window:]

    def pairs(keys: tuple[str, ...]) -> dict[str, int]:
        found = [c["seats"][k] for c in recent for k in keys if k in (c.get("seats") or {})]
        return {"same": sum(1 for x in found if x), "of": len(found)}

    streak = 0
    for c in reversed(compared):
        if not c.get("same"):
            break
        streak += 1
    misses = sum(1 for c in compared[-GATE_TRADES:] if not c.get("same"))
    same = sum(1 for c in recent if c.get("same"))
    return {"window": window, "rounds": len(recent), "same": same, "streak": streak,
            "reached": len(recent) >= window and same == len(recent), "bad": misses > GATE_MAX_LOSSES, "misses_last": misses,
            "seats": pairs(LENS_KEYS), "parts": {name: pairs(keys) for name, keys in PARTS.items()},
            "by_seat": {k: pairs((k,)) for k in LENS_KEYS}}


def _differences(held: dict[str, Any]) -> list[dict[str, Any]]:
    """The seats of a round that read their evidence differently from Claude's key, beside the key."""
    seats = (held.get("compare") or {}).get("seats") or {}
    keys = next((v.get("lenses") or {} for v in held.get("votes", []) if v.get("seat") == CLAUDE_KEY), {})
    return [{"seat": v["seat"], "side": v["side"], "confidence": v.get("confidence"), "why": v.get("why"), "key": keys.get(v["seat"])}
            for v in held.get("votes", []) if seats.get(v.get("seat")) is False]


def claude_facts(state: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """What Claude reads beyond the evidence: its rules and how its last calls ended, and for teaching the rounds not yet
    reviewed where seats differed from its key, with each seat's reason and rules, and how alike each seat has been.
    Returns the facts and the ids of the rounds it reviews."""
    rounds = state["rounds"]
    review = [r for r in rounds if isinstance(r.get("compare"), dict) and not r.get("reviewed")
              and (_differences(r) or not r["compare"].get("same") or _own_differs(r["compare"]))][-REVIEW_ROUNDS:]

    def paid(held: dict[str, Any]) -> dict[str, Any]:
        v = held.get("virtual") or {}
        return {"buy_paid": (v.get("buy") or {}).get("r"), "sell_paid": (v.get("sell") or {}).get("r")}

    def rules(seat: str) -> list[dict[str, str]]:
        return [{"id": x["id"], "text": x["text"]} for x in state["rules"].get(seat, [])]

    mine = [(r, v) for r in rounds if r.get("scored") for v in r.get("votes", [])
            if v.get("seat") == CLAUDE_KEY and v.get("side") in SIDES][-5:]
    alike = likeness(rounds)
    facts = {
        "my_rules": rules(CLAUDE_KEY),
        "my_recent": [{"time_utc": _iso(r.get("asked_at")), "side": v["side"], "p_buy": v.get("p_buy"), "p_sell": v.get("p_sell"),
                       "r": v.get("r"), **paid(r)} for r, v in mine],
        "review": [{"round": r.get("id"), "time_utc": _iso(r.get("asked_at")), "council": r.get("decision"),
                    "your_call": r["compare"].get("claude_own", r["compare"].get("claude")),
                    "your_keys_counted": r["compare"].get("claude"),
                    "differed": [{**d, "rules": rules(d["seat"])} for d in _differences(r)]} for r in review],
        "likeness": {"same_calls": alike["same"], "of": alike["rounds"], "bad": alike["bad"]},
        "match_by_seat": {k: f"{x['same']}/{x['of']}" for k, x in alike["by_seat"].items() if x["of"]},
        "seat_lenses": {s["key"]: {"lens": s["lens"], "reads": [READS.get(g, g) for g in s["facts"]], "rules": rules(s["key"])}
                        for s in LENS_SEATS},
        "seat_weights": {k: round(_num(state["weights"].get(k), 1.0), 2) for k in LENS_KEYS},
    }
    return facts, [str(r.get("id")) for r in review]


def _apply_claude(state: dict[str, Any], held: dict[str, Any], *, at: float | None = None) -> None:
    """After a round: the rule changes in Claude's answer go into the books, stamped ``at`` (a drill passes the clock, its
    round sits in the past) or the round's decision time, and the rounds it reviewed are marked so the next round reviews
    newer ones. Nothing changes when Claude did not answer."""
    vote = next((v for v in held.get("votes", []) if v.get("seat") == CLAUDE_KEY), None)
    changes = vote.pop("changes", None) if vote is not None else None
    if vote is None or vote.get("side") not in SIDES:
        held["reviews"] = []
        return
    ops = [(CLAUDE_KEY, op) for op in (changes or {}).get("my_rules", [])]
    ops += [(op["seat"], {k: v for k, v in op.items() if k != "seat"}) for op in (changes or {}).get("coach", [])]
    held["rule_changes"] = apply_rules(state, ops, at=at if at is not None else _num(held.get("decided_at"), time.time()),
                                       round_id=str(held.get("id")), drill=bool(held.get("drill")))
    reviews = set(held.get("reviews") or [])
    for r in state["rounds"]:
        if r.get("id") in reviews:
            r["reviewed"] = True


def tally(votes: list[dict[str, Any]], weights: dict[str, float]) -> dict[str, Any]:
    """The council's call from the lens seats' votes (Claude teaches, it does not vote): the weighted net, and buy or sell
    only past the threshold with a quorum."""
    answered = [v for v in votes if v.get("side") in SIDES and v.get("seat") != CLAUDE_KEY]
    counts = {side: sum(1 for v in answered if v["side"] == side) for side in SIDES}
    total = sum(weights.get(v["seat"], 1.0) for v in answered)
    net = (sum(weights.get(v["seat"], 1.0) * SIDES[v["side"]] * _num(v.get("confidence"), 0.0) for v in answered) / total
           if total > 0 else 0.0)
    split = f"{counts['buy']} beli, {counts['sell']} jual, {counts['none']} tunggu"
    if len(answered) < QUORUM:
        return {"decision": "none", "net": round(net, 4), "answered": len(answered), "counts": counts,
                "why": f"kuorum tidak tercapai: {len(answered)} dari {len(LENS_SEATS)} kursi menjawab, perlu {QUORUM}"}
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


def _read_market(backend: Any, symbol: str, timeframe: str, *, now: float, offset: float, news: Callable[[], dict[str, Any] | None] | None,
                 market: Any = None) -> dict[str, Any]:
    """Everything the seats may read at this moment (``pool`` and ``common``), with the quote, the ATR and the model's view. No model call."""
    tick = backend.tick(symbol)
    bid, ask = float(tick["bid"]), float(tick["ask"])
    digits = 5
    with contextlib.suppress(Exception):
        digits = int(backend.symbol_spec(symbol).get("digits", 5))
    base = memory.history_m5(symbol, backend)
    bars = memory.closed_bars(symbol, timeframe, base, now + offset)
    if len(bars) < MIN_BARS:
        raise CouncilError(f"Riwayat {symbol} {timeframe} baru {len(bars)} bar, dewan butuh {MIN_BARS}.")
    market = market or market_view.get_market(symbol, timeframe)
    try:
        view = market.analyse(backend, now=now + offset, base=base, spread=ask - bid)
    except Exception as exc:  # noqa: BLE001 - the seats that read the model and the past sit this round out
        logger.warning(f"[council] {symbol} {timeframe}: market view: {type(exc).__name__}: {exc}")
        view = {"ok": False, "reason": f"error: {exc}"[:200]}
    atr = _num(view.get("atr"), 0.0) if view.get("ok") else 0.0
    atr = atr if atr > 0 else atr_of(bars)
    if atr <= 0:
        raise CouncilError("ATR tidak bisa dihitung dari bar terakhir.")
    news_view = None
    if news is not None:
        with contextlib.suppress(Exception):
            news_view = news()
    picture = evidence.consider(symbol, timeframe, bars, now, price=(bid + ask) / 2, digits=digits, offset=offset)
    context = evidence.build_context(view, symbol=symbol, bid=bid, ask=ask, now=now, bars=bars, news=news_view,
                                     considerations=picture, offset=offset)
    return {"bid": bid, "ask": ask, "digits": digits, "atr": atr, "view": view, "pool": facts_pool(context, bars, atr, offset, symbol, now),
            "common": common_facts(symbol, timeframe, bid, ask, atr, now)}


def lens_facts(seen: dict[str, Any]) -> dict[str, Any]:
    """What each seat can read in ``seen`` (its ``pool`` and ``common``), by seat; a seat without facts for its lens is left out."""
    found = {seat["key"]: seat_facts(seat, seen["pool"]) for seat in LENS_SEATS}
    return {key: {**seen["common"], **own} for key, own in found.items() if own is not None}


def keep_moment(backend: Any, symbol: str, timeframe: str, *, now: float, offset: float, news: Callable[[], dict[str, Any] | None] | None = None,
                folder: Path | None = None) -> str:
    """Keep what the seats could have read now, for a trade opened without a round, so its hearing has the facts of that moment.
    No model is asked. Returns the id ``facts_of`` finds them by."""
    facts_id = f"m{uuid.uuid4().hex[:11]}"
    _keep_facts(symbol, timeframe, facts_id, lens_facts(_read_market(backend, symbol, timeframe, now=now, offset=offset, news=news)), folder)
    return facts_id


def sit(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *, now: float, offset: float, bar: float,
        news: Callable[[], dict[str, Any] | None] | None = None, market: Any = None, folder: Path | None = None,
        claude: Callable[[], Any] | None = None) -> dict[str, Any]:
    """Hold one round now: read the market once, ask the seats and Claude, count the seats' votes and compare them with
    Claude's analysis. The virtual buy and sell enter at the quote read once the votes are in, as an order would after a
    round of slow answers. Not stored here."""
    started = time.time()
    seen = _read_market(backend, symbol, timeframe, now=now, offset=offset, news=news, market=market)
    bid, ask, digits, atr, view, pool, common = (seen[k] for k in ("bid", "ask", "digits", "atr", "view", "pool", "common"))
    state = load(symbol, timeframe, folder)
    weights, records = state["weights"], seat_records(state["rounds"])
    with_claude = claude_on(load_config(folder))
    asked: list[tuple[dict[str, Any], dict[str, Any] | None, str]] = []
    reviews: list[str] = []
    for seat in SEATS:
        key, own = seat["key"], seat_facts(seat, pool)
        if key == CLAUDE_KEY and not with_claude:
            asked.append((seat, None, "Claude dimatikan di setelan dewan"))
            continue
        if own is None:
            asked.append((seat, None, "tidak ada data untuk sudut pandang ini"))
            continue
        facts = {**common, **own, "my_record": records[key]}
        if key == CLAUDE_KEY:
            extra, reviews = claude_facts(state)
            facts.update(extra)
        else:
            facts["my_weight"] = round(weights[key], 3)
            if state["rules"].get(key):
                facts["coach_notes"] = [x["text"] for x in state["rules"][key]]
            if state["lessons"].get(key):
                facts["trade_lessons"] = [x["text"] for x in state["lessons"][key]]
        asked.append((seat, facts, ""))
    votes = ask_seats(asked, make_trader, claude=claude or make_claude, probe=seats_were_down(state["rounds"]))
    decided_at = now + (time.time() - started)          # ``now`` may be a test's clock: the round's own time is added
    with contextlib.suppress(Exception):
        tick = backend.tick(symbol)
        bid, ask = float(tick["bid"]), float(tick["ask"])
    virtual = {name: {"entry": entry, "stop": round(entry - side * STOP_ATR * atr, digits),
                      "target": round(entry + side * TARGET_ATR * atr, digits), "status": "open"}
               for name, side, entry in (("buy", 1, ask), ("sell", -1, bid))}
    counted = tally(votes, weights)
    return {"id": uuid.uuid4().hex[:12], "symbol": symbol, "timeframe": timeframe, "bar": bar, "asked_at": now,
            "decided_at": round(decided_at, 3), "bar_offset": offset,
            "hold_until": decided_at + memory.hold_seconds(timeframe), "bid": bid, "ask": ask,
            "atr": round(atr, 6), "digits": digits, "stop_atr": STOP_ATR, "target_atr": TARGET_ATR,
            "model_ok": bool(view.get("model_ok")), "votes": votes, "weights": {k: round(w, 4) for k, w in weights.items()},
            **counted, "compare": compare(votes, counted["decision"], weights),
            "calls": sum(int(v.get("calls", 0)) for v in votes),
            "cost_usd": round(sum(_num(v.get("cost_usd"), 0.0) for v in votes), 6),
            "model": next((v["model"] for v in votes if v.get("model") and v.get("seat") != CLAUDE_KEY), ""),
            "took_s": round(time.time() - started, 1), "virtual": virtual, "scored": False, "reviews": reviews,
            "rules_used": {k: [rule_key(x) for x in (*state["rules"].get(k, []), *state["lessons"].get(k, []))] for k in LENS_KEYS},
            "_facts": {seat["key"]: facts for seat, facts, _ in asked if facts is not None and seat["key"] != CLAUDE_KEY}}


def round_for_bar(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *,
                  news: Callable[[], dict[str, Any] | None] | None = None, now: float | None = None, market: Any = None,
                  folder: Path | None = None, max_calls_day: int | None = None) -> dict[str, Any]:
    """The council's round on the bar that closed last: the one already held when the loop or the AI trading run asked this bar
    before, else a new one, stored. ``now`` is the wall clock. Raises CouncilError with a reason the panel can show."""
    if timeframe not in memory.TIMEFRAMES:
        raise CouncilError(f"Timeframe dewan: {', '.join(memory.TIMEFRAMES)}.")
    now = time.time() if now is None else now
    offset = memory.clock_offset(backend, symbol, now)
    seconds = memory.TIMEFRAMES[timeframe]
    bar = memory.bar_start(now + offset, seconds)
    with _round_lock(symbol, timeframe):
        found = find(symbol, timeframe, bar, folder)
        if found is not None:
            return found
        limit = int(max_calls_day if max_calls_day is not None else load_config(folder)["max_calls_day"])
        problem = _budget_problem(now, limit, folder)
        if problem:
            raise CouncilError(problem)
        held = sit(backend, symbol, timeframe, make_trader, now=now, offset=offset, bar=bar, news=news, market=market, folder=folder)
        facts = held.pop("_facts", None) or {}
        with _file_lock, rules_held(symbol, folder):
            state = load(symbol, timeframe, folder)
            _apply_claude(state, held)
            state["rounds"].append(held)
            if held.get("compare"):
                _relearn(state, folder)
            _save(symbol, timeframe, state, folder)
            _save_rules(symbol, state, folder)
        with contextlib.suppress(OSError):           # a round stands without its kept facts; only replays need them
            _keep_facts(symbol, timeframe, str(held["id"]), facts, folder)
        return held


def replay(symbol: str, timeframe: str, make_trader: Callable[[int], Any], *, seats: list[str] | None = None,
           last: int = MATCH_WINDOW, folder: Path | None = None) -> dict[str, Any]:
    """Ask the lens seats again, with today's prompts and rules, on the facts they read in the last ``last`` rounds Claude
    keyed, and count how often they matched Claude's key then and now. A tool for tuning the seats: nothing is stored."""
    state = load(symbol, timeframe, folder)
    rows: list[dict[str, Any]] = []
    asked: list[tuple[dict[str, Any], dict[str, Any] | None, str]] = []
    for held in [r for r in state["rounds"] if isinstance(r.get("compare"), dict)][-last:]:
        try:
            kept = json.loads((_facts_dir(symbol, timeframe, folder) / f"{held.get('id')}.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        keys = next((v.get("lenses") or {} for v in held.get("votes", []) if v.get("seat") == CLAUDE_KEY), {})
        then = {v.get("seat"): v.get("side") for v in held.get("votes", [])}
        for seat in LENS_SEATS:
            key = seat["key"]
            if (seats and key not in seats) or not isinstance(kept.get(key), dict) or not isinstance(keys.get(key), dict):
                continue
            facts = {k: v for k, v in kept[key].items() if k != "coach_notes"}
            if state["rules"].get(key):
                facts["coach_notes"] = [x["text"] for x in state["rules"][key]]
            asked.append((seat, facts, ""))
            rows.append({"round": held.get("id"), "time_utc": _iso(held.get("asked_at")), "seat": key,
                         "key": keys[key].get("side"), "key_why": keys[key].get("why"), "then": then.get(key)})
    for row, vote in zip(rows, ask_seats(asked, make_trader) if asked else [], strict=True):
        row.update(now=vote.get("side"), confidence=vote.get("confidence"), why=vote.get("why") or vote.get("error"))
    by_seat: dict[str, dict[str, int]] = {}
    for row in rows:
        mark = by_seat.setdefault(row["seat"], {"then": 0, "now": 0, "of": 0})
        mark["of"] += 1
        mark["then"] += row["then"] == row["key"]
        mark["now"] += row["now"] == row["key"]
    return {"rows": rows, "of": len(rows), "then": sum(r["then"] == r["key"] for r in rows),
            "now": sum(r["now"] == r["key"] for r in rows), "by_seat": by_seat}


# ── scoring and learning ─────────────────────────────────────────────────────
def hedge(weights: dict[str, float], earned: dict[str, float], eta: float = ETA, loss: float = 1.0) -> dict[str, float]:
    """The lens seats' weights after one round: ``exp(eta * x)`` for each seat that earned x, x clipped to ``CLIP_R`` and a
    loss counted ``loss`` times, back to a mean of 1, then ``SHARE`` of every weight pulled to the mean."""
    out = {k: _num(weights.get(k), 1.0) for k in LENS_KEYS}
    for key, r in earned.items():
        if key in out:
            step = max(-CLIP_R, min(CLIP_R, r))
            out[key] *= math.exp(eta * (step * loss if step < 0 else step))
    total = sum(out.values())
    scale = len(out) / total if total > 0 else 1.0
    return {k: round((1 - SHARE) * v * scale + SHARE, 6) for k, v in out.items()}


def _earned(held: dict[str, Any], target: str) -> dict[str, float]:
    """What each lens seat earned in a round for one target: ``market`` the R of its side (once the round is scored),
    ``call`` +1 when its side was Claude's call and -1 when not, ``lens`` +1 when its side was Claude's key for its lens and
    -1 when not. Empty when the round has nothing for the target."""
    found = held.get("compare") if isinstance(held.get("compare"), dict) else None
    if target == "lens":
        return {seat: 1.0 if same else -1.0 for seat, same in ((found or {}).get("seats") or {}).items() if seat in LENS_KEYS}
    votes = [v for v in held.get("votes", []) if v.get("seat") in LENS_KEYS and v.get("side") in SIDES]
    if target == "call":
        return {v["seat"]: 1.0 if v["side"] == found["claude"] else -1.0 for v in votes} if found else {}
    return {v["seat"]: float(v["r"]) for v in votes if v.get("r") is not None} if held.get("scored") else {}


def _known_at(held: dict[str, Any]) -> float:
    """When a scored round's market result was known: once both its virtual trades had ended."""
    v = held.get("virtual") or {}
    ends = [_num((v.get(side) or {}).get("closed_at"), 0.0) for side in ("buy", "sell")]
    return max(ends) if all(ends) else _num(held.get("hold_until"), _num(held.get("asked_at"), 0.0))


def learn(rounds: list[dict[str, Any]], *, teacher: bool = False) -> dict[str, Any]:
    """Every book of weights (a target of ``TARGETS`` with a rate of ``LEARNERS``) replayed over the rounds in time order.
    Each round is decided with the weights a book had before it, and a market result is learned only once its trades had
    ended, so no book is judged on what it could not have known. With ``teacher`` (Claude sits) the books are judged on
    how many of their calls matched Claude's over the last ``META_WINDOW`` rounds it answered, else on the R their calls
    earned over the last ``META_WINDOW`` scored rounds. The live weights mix the books by ``exp(meta * score)``, meta
    ``META_ETA_BAD`` while the last ``GATE_TRADES`` rounds broke the gate (missed Claude's call, or lost), so bad results
    move the weights more."""
    names = [(target, eta, loss) for target in TARGETS for eta, loss in LEARNERS]
    books = {n: {k: 1.0 for k in LENS_KEYS} for n in names}
    hits: dict[tuple[str, float, float], list[float]] = {n: [] for n in names}
    paid_r: dict[tuple[str, float, float], list[float]] = {n: [] for n in names}
    waiting: list[tuple[float, int, dict[str, float]]] = []          # market results not known yet

    def settle(until: float) -> None:
        while waiting and waiting[0][0] <= until:
            earned = heapq.heappop(waiting)[2]
            for n in names:
                if n[0] == "market":
                    books[n] = hedge(books[n], earned, eta=n[1], loss=n[2])

    for i, held in enumerate(rounds):
        settle(_num(held.get("asked_at"), 0.0))
        votes = held.get("votes", [])
        found = held.get("compare") if isinstance(held.get("compare"), dict) else None
        virtual = held.get("virtual") or {}
        paid = {side: _num((virtual.get(side) or {}).get("r"), 0.0) for side in ("buy", "sell")}
        now_known = {"lens": _earned(held, "lens"), "call": _earned(held, "call")}
        for n in names:
            decision = tally(votes, books[n])["decision"]
            if found:
                hits[n].append(1.0 if decision == found["claude"] else 0.0)
            if held.get("scored"):
                paid_r[n].append(paid.get(decision, 0.0))
            if n[0] != "market" and now_known[n[0]]:
                books[n] = hedge(books[n], now_known[n[0]], eta=n[1], loss=n[2])
        if held.get("scored"):
            heapq.heappush(waiting, (_known_at(held), i, _earned(held, "market")))
    settle(math.inf)

    compared = [r["compare"] for r in rounds if isinstance(r.get("compare"), dict)]
    by_claude = teacher and bool(compared)
    if by_claude:
        score = {n: sum(hits[n][-META_WINDOW:]) for n in names}
        bad = sum(1 for c in compared[-GATE_TRADES:] if not c.get("same")) > GATE_MAX_LOSSES
    else:
        score = {n: sum(paid_r[n][-META_WINDOW:]) for n in names}
        actual = [float(r["council_r"]) for r in rounds if r.get("scored") and r.get("council_r") is not None]
        bad = sum(1 for x in actual[-GATE_TRADES:] if x < 0) > GATE_MAX_LOSSES
    meta = META_ETA_BAD if bad else META_ETA
    top = max(score.values())
    raw = {n: math.exp(meta * (score[n] - top)) for n in names}
    shares = {n: x / sum(raw.values()) for n, x in raw.items()}
    weights = {k: round(sum(shares[n] * books[n][k] for n in names), 6) for k in LENS_KEYS} | {CLAUDE_KEY: 1.0}
    lead = None if top == min(score.values()) else max(names, key=lambda n: score[n])
    return {"weights": weights, "judged_by": "claude" if by_claude else "market", "meta_eta": meta, "bad": bad,
            "rounds": sum(1 for r in rounds if r.get("scored")), "compared": len(compared),
            "leader": None if lead is None else {"target": lead[0], "eta": lead[1], "loss": lead[2]},
            "learners": [{"target": n[0], "eta": n[1], "loss": n[2], "score": round(score[n], 3), "hits": int(sum(hits[n])),
                          "sum_r": round(sum(paid_r[n]), 3), "share": round(shares[n], 4)} for n in names]}


def _relearn(state: dict[str, Any], folder: Path | None) -> None:
    """Learn the weights again from every round, judged on Claude while it sits and on the market when it does not."""
    learned = learn(state["rounds"], teacher=claude_on(load_config(folder)))
    state["weights"] = learned.pop("weights")
    state["learning"] = learned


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
        end = evidence.follow(side, v["entry"], v["stop"], v["target"], made, until, float(held["atr"]), spread, bars)
        if end:
            r = end["result_atr"] / stop_atr if end.get("result_atr") is not None else 0.0
            v.update(status=end["status"], exit=end["exit"], closed_at=end["closed_at"] - offset, r=round(r, 3))
            ended = True
    return ended


def score(held: dict[str, Any]) -> None:
    """Give every vote of a round whose buy and sell both ended its result (a wait 0 R, a silent seat none)."""
    result = {k: _num(held["virtual"][k].get("r"), 0.0) for k in ("buy", "sell")}
    for v in held.get("votes", []):
        if v.get("side") in ("buy", "sell"):
            v["r"] = result[v["side"]]
        elif v.get("side") == "none":
            v["r"] = 0.0
    held["council_r"] = result[held["decision"]] if held.get("decision") in ("buy", "sell") else None
    held["scored"] = True


def update(symbol: str, timeframe: str, bars: list[dict[str, float]], folder: Path | None = None) -> dict[str, Any]:
    """Follow the open rounds on the M5 bars, score the ones that ended, and learn the weights again from every learning
    rate (``learn``). Returns the state."""
    with _file_lock:
        state = load(symbol, timeframe, folder)
        waiting = [r for r in state["rounds"] if not r.get("scored")]
        if not waiting or not bars:
            return state
        first = min(_entered(r) + _num(r.get("bar_offset"), 0.0) for r in waiting)
        times = [b["t"] for b in bars]
        tail = bars[max(0, bisect.bisect_left(times, first - memory.BASE_SECONDS)):]
        changed = scored = False
        for held in waiting:
            changed = _follow(held, tail) or changed
            if all(held["virtual"][k].get("status") != "open" for k in ("buy", "sell")):
                score(held)
                changed = scored = True
        if scored:
            _relearn(state, folder)
        if changed:
            _save(symbol, timeframe, state, folder)
        return state


def record(state: dict[str, Any]) -> dict[str, Any]:
    """The council's honest record: its trades, the same rounds read as a coin, always buy and always sell,
    and every seat's own results."""
    scored = [r for r in state["rounds"] if r.get("scored")]
    trades = [r for r in scored if r.get("decision") in ("buy", "sell") and r.get("council_r") is not None]
    rs = [float(r["council_r"]) for r in trades]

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
    return {"council": _stats(rs),
            "baseline_all": baseline(scored), "baseline_same": baseline(trades), "seats": seats,
            "rounds": len(state["rounds"]), "scored": len(scored), "learning": state.get("learning"),
            "likeness": likeness(state["rounds"])}


# ── rounds in the background ─────────────────────────────────────────────────
_loop_state: dict[str, Any] = {"note": "", "error": "", "at": 0.0}


def loop_state() -> dict[str, Any]:
    """What the loop did last and what went wrong, in words for the page."""
    return dict(_loop_state)


# The last round each (symbol, timeframe) started in the background: its bar, its thread, and why it failed.
_background: dict[tuple[str, str], dict[str, Any]] = {}


def _sit_in_background(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *, bar: float,
                       news: Callable[[], dict[str, Any] | None] | None, now: float, folder: Path | None, said: str) -> None:
    entry: dict[str, Any] = {"bar": bar, "error": ""}

    def work() -> None:
        try:
            held = round_for_bar(backend, symbol, timeframe, make_trader, news=news, now=now, folder=folder)
            _loop_state.update(note=f"{said}: {SIDE_WORDS.get(held['decision'], held['decision'])}", error="", at=time.time())
        except Exception as exc:  # noqa: BLE001 - said on the page, and to the AI trading run waiting for this bar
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
    """For the AI trading run, which has a position to manage and must not wait minutes for slow seats: the round on the bar
    that closed last once it is stored. Until then ``{"sitting": True}``, starting the round in the background when no one
    has (the loop may be off), or ``{"error": ...}`` when this bar's round could not be held."""
    if timeframe not in memory.TIMEFRAMES:
        return {"error": f"Timeframe dewan: {', '.join(memory.TIMEFRAMES)}."}
    now = time.time() if now is None else now
    seconds = memory.TIMEFRAMES[timeframe]
    bar = memory.bar_start(memory.bar_now(backend, symbol, now), seconds)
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
                       said="ronde untuk AI trading")
    return {"sitting": True}


# ── the loop ─────────────────────────────────────────────────────────────────
_thread: threading.Thread | None = None
_stop = threading.Event()


def enabled() -> bool:
    return os.getenv("TRADING_COUNCIL", "on").strip().lower() not in ("off", "0", "false", "no")


def step(backend: Any, make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None], *,
         now: float | None = None, folder: Path | None = None) -> str:
    """One look of the loop: score the rounds that ended, then hold a round when the watched bar has just closed. Returns
    what it did, in words for the page."""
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
    bar = memory.bar_start(at, seconds)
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
        except Exception as exc:  # noqa: BLE001 - the loop outlives any single failure; the page shows it
            if not isinstance(exc, CouncilError):
                logger.warning(f"[council] {type(exc).__name__}: {exc}")
            _loop_state.update(error=str(exc)[:300], at=time.time())
            _stop.wait(RETRY_S)


def start(backend: Callable[[], Any], make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None]) -> bool:
    """Start the loop once. False when it is switched off or already running. It asks nothing until the page turns it on."""
    global _thread
    if not enabled() or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(backend, make_trader, news_for), name="trading-council", daemon=True)
    _thread.start()
    return True


def stop() -> None:
    _stop.set()


__all__ = ["SEATS", "CouncilError", "round_for_bar", "round_when_ready", "update", "record", "step", "start", "stop", "load_config",
           "save_config", "tally", "hedge", "learn", "apply_rules", "claude_extras"]
