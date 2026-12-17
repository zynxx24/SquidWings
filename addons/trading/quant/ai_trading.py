"""AI trading: one flow from the closed bar to the order, started and stopped with one button (docs/AI_TRADING.md).

One Start runs every timeframe of ``FRAMES``, from a quarter of an hour to a week, because the chances come on short and long swings.
Each timeframe has its own test trades, its own gate and its own real position. On every closed bar of each:

1. the Rust model (``rust_trader``) names its best plan with its chance, and the council of twelve (``council``) votes on the same bar.
   Below an hour the council is asked only when the Rust model sees a plan worth taking: 176 rounds a day of 13 model calls each would
   empty the model's quota before noon. From an hour up it sits on every bar;
2. ``decide`` joins the two: a test trade opens when the Rust model's chance is above the plan's break-even and the council did not
   choose the other side, or when the council itself takes a side. When they contradict each other the council decides, unless the Rust
   model has earned the higher weight, and then nobody trades. The trade records which sources backed it;
3. the test trade opens at the ask (buy) or the bid (sell) with its stop, target and hold, and the Rust engine (``rust_trader.follow``)
   walks it over the M5 bars until it ends. One test trade at a time per timeframe, as with real orders, so ten trades are ten
   separate decisions;
4. the twelve seats and Claude (by 5W1H) read every ended trade apart from each other and are compared (``trade_court``,
   ``trade_teacher``), and the rules and lessons that lose are deleted;
5. a real order (``ai_orders``) goes out beside a test trade only while the gate is open: at least ``GATE_TRADES`` ended test trades
   and at most ``GATE_MAX_LOSSES`` lost among the last ``GATE_TRADES``. It is read again before every order.

A source's weight (``source_records``) is ``exp(SOURCE_ETA * R)`` over the trades it backed, so it follows the results and nothing else.

The settings live in ``FOLDER/config.json`` and the trades of a symbol and timeframe in ``FOLDER/book-<symbol>-<timeframe>.json``, so a
restart goes on where it was. Times are kept on the wall clock, and beside them (``*_bar``) on the bars' clock, hours ahead of it.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from addons.trading.quant import (
    ai_orders,
    council,
    market_view,
    memory,
    riskmath,
    rust_trader,
    trade_court,
    trade_teacher,
)
from brain.utils.logger import get_logger

logger = get_logger(__name__)
FOLDER = Path(os.getenv("TRADING_AI_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "ai_trading")
DEFAULTS: dict[str, Any] = {"running": False, "symbol": "", "timeframes": [], "allow_live": False, "started_at": 0.0}
FRAMES = ("M15", "M30", "M45", "H1", "D1", "W1")
COUNCIL_EVERY_BAR = ("H1", "H4", "D1", "W1")
GATE_TRADES, GATE_MAX_LOSSES = council.GATE_TRADES, council.GATE_MAX_LOSSES
KEEP = 500
POLL_S = 10.0
MIN_STOP_SPREADS = 4.0           # a stop closer than this many spreads is mostly paying the broker
COURT_RETRY_S = 1800.0           # a hearing that failed (no quota, no model) is tried again after this long
SOURCE_ETA, SOURCE_CLIP_R = 0.1, 2.0
SOURCES = ("rust", "dewan")
STATUS_WORDS = {"sl": "kena SL", "tp": "kena TP", "time": "habis waktu"}

_lock = threading.RLock()        # one writer of the config and the books
_stop = threading.Event()
_thread: threading.Thread | None = None
_court: threading.Thread | None = None
_state: dict[str, Any] = {"note": "", "error": "", "at": 0.0}
_frames: dict[str, dict[str, Any]] = {}      # what each timeframe said last: its note, and the Rust model's plan


class AiTradingError(ValueError):
    """Why the run cannot start, in words for the page."""


# ── the files ────────────────────────────────────────────────────────────────
def _read(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError:                      # never written over: the owner may still rescue the trades in it
        kept = path.with_suffix(f".rusak-{int(time.time())}.json")
        path.replace(kept)
        logger.error(f"[ai-trading] {path.name} tidak terbaca, disimpan sebagai {kept.name}")
        return {}
    return raw if isinstance(raw, dict) else {}


def load_config(folder: Path | None = None) -> dict[str, Any]:
    raw = _read((folder or FOLDER) / "config.json")
    return {**DEFAULTS, **{k: v for k, v in raw.items() if k in DEFAULTS}}


def _save_config(cfg: dict[str, Any], folder: Path | None) -> None:
    council._write((folder or FOLDER) / "config.json", cfg)


def _book_path(symbol: str, timeframe: str, folder: Path | None) -> Path:
    return (folder or FOLDER) / f"book-{council._safe(symbol)}-{timeframe}.json"


def load_book(symbol: str, timeframe: str, folder: Path | None = None) -> dict[str, Any]:
    raw = _read(_book_path(symbol, timeframe, folder))
    trades: list[Any] = raw["trades"] if isinstance(raw.get("trades"), list) else []
    orders: dict[str, Any] = raw["orders"] if isinstance(raw.get("orders"), dict) else {}
    return {"trades": [t for t in trades if isinstance(t, dict)], "orders": {**ai_orders.new_state(), **orders},
            "last_bar": float(raw.get("last_bar") or 0.0), "dropped": list(raw.get("dropped") or [])}


def _save_book(symbol: str, timeframe: str, book: dict[str, Any], folder: Path | None) -> None:
    council._write(_book_path(symbol, timeframe, folder), {**book, "trades": book["trades"][-KEEP:], "dropped": book["dropped"][-100:]})


# ── reading the record ───────────────────────────────────────────────────────
def is_open(trade: dict[str, Any]) -> bool:
    return trade.get("status") == "open"


def ended(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [t for t in trades if not is_open(t) and t.get("r") is not None]


def gate(trades: list[dict[str, Any]]) -> dict[str, Any]:
    """Whether the test trades allow real orders, and why (not)."""
    done = ended(trades)
    losses = sum(1 for t in done[-GATE_TRADES:] if float(t["r"]) < 0)
    passed = len(done) >= GATE_TRADES and losses <= GATE_MAX_LOSSES
    why = (f"baru {len(done)} dari {GATE_TRADES} trade uji selesai" if len(done) < GATE_TRADES else
           f"{losses} rugi di {GATE_TRADES} trade uji terakhir, batasnya {GATE_MAX_LOSSES}")
    return {"passed": passed, "trades": len(done), "needed": GATE_TRADES, "losses_last": losses, "max_losses": GATE_MAX_LOSSES, "why": why}


def results(trades: list[dict[str, Any]]) -> dict[str, Any]:
    rs = [float(t["r"]) for t in ended(trades)]
    wins = sum(1 for r in rs if r > 0)
    return {"trades": len(rs), "wins": wins, "losses": sum(1 for r in rs if r < 0), "win_rate": round(wins / len(rs), 3) if rs else None,
            "sum_r": round(sum(rs), 2), "avg_r": round(sum(rs) / len(rs), 3) if rs else None}


def source_records(trades: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each source's record over the trades it backed, and the weight that record earns it (1 with no trades)."""
    out = {}
    for source in SOURCES:
        mine = [t for t in ended(trades) if source in (t.get("sources") or [])]
        earned = sum(max(-SOURCE_CLIP_R, min(SOURCE_CLIP_R, float(t["r"]))) for t in mine)
        out[source] = {**results(mine), "weight": round(math.exp(SOURCE_ETA * earned), 3)}
    return out


# ── the decision ─────────────────────────────────────────────────────────────
def rust_side(view: dict[str, Any] | None) -> dict[str, Any] | None:
    """The Rust model's plan when its chance is above the plan's break-even and it expects to earn, else None."""
    best = (view or {}).get("best") if (view or {}).get("ok") else None
    if not best or best.get("p_win") is None or float(best["ev_atr"]) <= 0:
        return None
    # the spread is not added again: the stop and target are measured from the ask or bid the trade opens at, and the model's
    # chance was learned on exactly that (memory.outcomes)
    needed = riskmath.breakeven_win_rate(best["target_atr"] / best["stop_atr"])
    return {**best, "break_even": round(needed, 3)} if float(best["p_win"]) > needed else None


def decide(view: dict[str, Any] | None, held: dict[str, Any] | None, *, atr: float, spread: float,
           weights: dict[str, float] | None = None) -> dict[str, Any]:
    """Join the Rust model's plan and the council's call: ``side`` (or None), the stop and target in ATR, the sources, and why."""
    plan = rust_side(view)
    called = (held or {}).get("decision")
    called = called if called in ("buy", "sell") else None
    weights = weights or {}
    if plan and called and called != plan["side"] and weights.get("rust", 1.0) > weights.get("dewan", 1.0):
        return {"side": None, "why": "Rust dan dewan berlawanan, dan Rust sejauh ini lebih sering benar: tunggu"}
    if plan and called in (None, plan["side"]):
        why = f"Rust {council.SIDE_WORDS[plan['side']]} dengan peluang {plan['p_win']:.0%}, titik impas {plan['break_even']:.0%}"
        found = {"side": plan["side"], "stop_atr": plan["stop_atr"], "target_atr": plan["target_atr"],
                 "sources": ["rust", "dewan"] if called else ["rust"],
                 "why": why + (", dewan setuju" if called else ", dewan tidak memilih sisi")}
    elif called:
        stop, target = memory.REFERENCE
        found = {"side": called, "stop_atr": stop, "target_atr": target, "sources": ["dewan"],
                 "why": f"dewan {council.SIDE_WORDS[called]}: {(held or {}).get('why') or ''}".strip(": ")
                        + (", Rust memilih sisi sebaliknya" if plan else ", Rust tidak melihat peluang di atas titik impas")}
    else:
        return {"side": None, "why": "Rust tidak melihat peluang di atas titik impas dan dewan tidak memilih sisi"}
    if found["stop_atr"] * atr < MIN_STOP_SPREADS * spread:
        return {"side": None, "why": f"spread {spread:g} terlalu lebar untuk stop {found['stop_atr'] * atr:.5g}"}
    return found


def open_trade(call: dict[str, Any], held: dict[str, Any] | None, view: dict[str, Any] | None, *, symbol: str, timeframe: str, bid: float,
               ask: float, atr: float, digits: int, now: float, offset: float, bar: float) -> dict[str, Any]:
    """The test trade of a decision, entered at the price of this moment."""
    side = 1 if call["side"] == "buy" else -1
    entry = ask if side > 0 else bid
    hold = memory.hold_seconds(timeframe)
    votes = {v["seat"]: v["side"] for v in (held or {}).get("votes", []) if v.get("side") in council.SIDES}
    return {"id": uuid.uuid4().hex[:12], "symbol": symbol, "timeframe": timeframe, "side": call["side"], "sources": call["sources"],
            "why": call["why"], "entry": entry, "sl": round(entry - side * call["stop_atr"] * atr, digits),
            "tp": round(entry + side * call["target_atr"] * atr, digits), "stop_atr": call["stop_atr"], "target_atr": call["target_atr"],
            "atr": atr, "spread": round(ask - bid, 8), "digits": digits, "bar": bar, "opened": now, "opened_bar": now + offset,
            "hold_until": now + hold, "until_bar": now + offset + hold, "bar_offset": offset, "status": "open",
            "council_round": (held or {}).get("id"), "votes": votes, "rules_used": (held or {}).get("rules_used") or {},
            "rust": {k: ((view or {}).get("best") or {}).get(k) for k in ("name", "side", "p_win", "ev_atr")} if (view or {}).get("ok") else None}


# ── following ────────────────────────────────────────────────────────────────
def follow_open(book: dict[str, Any], bars: list[dict[str, float]], bar_now: float) -> list[dict[str, Any]]:
    """Move the open test trades on over the closed M5 bars. Returns the ones that ended."""
    running = [t for t in book["trades"] if is_open(t)]
    closed_bars = [b for b in bars if float(b["t"]) + memory.BASE_SECONDS <= bar_now]
    if not running or not closed_bars:
        return []
    asked = [{"id": t["id"], "side": 1 if t["side"] == "buy" else -1, "entry": t["entry"], "sl": t["sl"], "tp": t["tp"],
              "opened": t["opened_bar"], "until": t["until_bar"], "spread": t["spread"], "atr": t["atr"]} for t in running]
    done = []
    for trade, stand in zip(running, rust_trader.follow(asked, closed_bars), strict=True):
        trade.update({k: stand[k] for k in ("bars", "best_atr", "worst_atr") if k in stand})
        if stand["status"] == "open":
            trade.update(price=stand.get("price"), r_now=round(float(stand.get("r_now") or 0.0), 3))
            continue
        trade.update(status=stand["status"], exit=stand["exit"], exit_bar=stand["exit_at"],
                     closed=float(stand["exit_at"]) - float(trade["bar_offset"]), r=stand["r"], price=None, r_now=None)
        done.append(trade)
    return done


# ── the hearing of ended trades ──────────────────────────────────────────────
def _next_hearing(book: dict[str, Any], now: float) -> dict[str, Any] | None:
    """The oldest ended trade the seats or Claude have not read yet, unless its last try was too recent."""
    return next((t for t in ended(book["trades"]) if (not t.get("court") or trade_court.teacher_waits(t["court"]))
                 and now >= float(t.get("court_retry_at") or 0.0)), None)


def _shared(symbol: str, timeframe: str, folder: Path | None, book: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """The trades of every timeframe of the run: the seats' rules and Claude's examples hold on all of them. ``book`` stands in for the
    one of ``timeframe`` when it is not written yet."""
    frames = dict.fromkeys([*load_config(folder)["timeframes"], timeframe])
    return _together({tf: book if book is not None and tf == timeframe else load_book(symbol, tf, folder) for tf in frames})


def hear(symbol: str, timeframe: str, trade: dict[str, Any], bars: list[dict[str, float]], make_trader: Callable[[int], Any], *,
         now: float, folder: Path | None = None, council_folder: Path | None = None) -> str:
    """The seats and Claude read one ended trade, then the losing rules are dropped. A failed hearing is put off, never thrown away."""
    reading: dict[str, Any] | None = None
    try:
        problem = council._budget_problem(now, int(council.load_config(council_folder)["max_calls_day"]), council_folder)
        if problem:
            raise council.CouncilError(problem)
        earlier = [t for t in ended(_shared(symbol, timeframe, folder)) if t["id"] != trade["id"]]
        reading, note = trade_court.hold_court(trade, bars, make_trader, now=now, earlier=earlier, folder=council_folder), ""
    except Exception as exc:  # noqa: BLE001 - the model or the quota failed: the trade waits for the next try
        note = str(exc)[:300] or type(exc).__name__
    with _lock:
        book = load_book(symbol, timeframe, folder)
        kept = next((t for t in book["trades"] if t["id"] == trade["id"]), None)
        if kept is None:
            return "trade sudah tidak disimpan"
        if reading is None:
            kept.update(court_error=note, court_retry_at=now + COURT_RETRY_S)
        else:
            kept["court"] = reading
            kept.pop("court_error", None)
            if trade_court.teacher_waits(reading):
                note = f"Claude belum menjawab: {reading['teacher']['error']}"
                kept.update(court_error=note, court_retry_at=now + COURT_RETRY_S)
            book["dropped"] += trade_court.prune(symbol, timeframe, _shared(symbol, timeframe, folder, book), now=now, folder=council_folder)
        _save_book(symbol, timeframe, book, folder)
    if reading is None:
        return f"sidang ditunda: {note}"
    return f"sidang hasil selesai, {note}" if note else "sidang hasil selesai"


def _hear_in_background(symbol: str, timeframe: str, trade: dict[str, Any], bars: list[dict[str, float]],
                        make_trader: Callable[[int], Any], now: float) -> None:
    global _court
    if _court is not None and _court.is_alive():
        return

    def work() -> None:
        note = hear(symbol, timeframe, trade, bars, make_trader, now=now)
        logger.info(f"[ai-trading] {symbol} {timeframe} {trade['id']}: {note}")

    _court = threading.Thread(target=work, name="ai-trading-court", daemon=True)
    _court.start()


# ── one look ─────────────────────────────────────────────────────────────────
def step(backend: Any, make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None], *, now: float | None = None,
         folder: Path | None = None) -> str:
    """One look at every timeframe of the run. Says what it did. One that fails does not stop the others: its error is raised after them."""
    cfg = load_config(folder)
    if not cfg["symbol"] or not cfg["timeframes"]:
        return "belum dimulai"
    now = time.time() if now is None else now
    began, failed, notes = time.time(), [], {}
    for timeframe in cfg["timeframes"]:
        try:
            # the ones before it may have taken a while (a memory to build, an order to send)
            notes[timeframe] = _step_frame(backend, cfg, timeframe, make_trader, news_for, now=now + time.time() - began, folder=folder)
        except Exception as exc:  # noqa: BLE001 - raised below
            failed.append(exc)
            notes[timeframe] = f"gagal: {str(exc)[:200] or type(exc).__name__}"
        _frames.setdefault(timeframe, {}).update(note=notes[timeframe], at=time.time())
    if failed:
        raise failed[0]
    return next(iter(notes.values())) if len(notes) == 1 else "; ".join(f"{tf}: {note}" for tf, note in notes.items())


def _step_frame(backend: Any, cfg: dict[str, Any], timeframe: str, make_trader: Callable[[int], Any],
                news_for: Callable[[str], dict[str, Any] | None], *, now: float, folder: Path | None) -> str:
    """Follow what is open on one timeframe, hear what ended, and decide on its bar that has just closed."""
    symbol, live = cfg["symbol"], bool(cfg["allow_live"])
    said = _follow(backend, symbol, timeframe, make_trader, now=now, folder=folder)
    if not cfg["running"]:
        return said or "berhenti"
    if backend is None:
        return "terminal belum terhubung"
    return _decide_bar(backend, symbol, timeframe, make_trader, news_for, now=now, folder=folder, allow_live=live) or said


def _follow(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any], *, now: float, folder: Path | None) -> str:
    """Follow the open test trade and real position, also after Stop: what was opened is seen through to its end."""
    said = ""
    with _lock:
        book = load_book(symbol, timeframe, folder)
        waiting = _next_hearing(book, now)
        if not (waiting or book["orders"]["live"] or book["orders"]["unconfirmed"] or any(is_open(t) for t in book["trades"])):
            return ""
        before = json.dumps(book, sort_keys=True, default=str)
        bars = memory.history_m5(symbol, backend)
        for trade in follow_open(book, bars, memory.bar_now(backend, symbol, now)):
            said = f"trade uji {council.SIDE_WORDS[trade['side']]} {STATUS_WORDS[trade['status']]}: {trade['r']:+.2f} R"
        try:
            said = ai_orders.manage(book["orders"], backend, now) or said
        except Exception as exc:  # noqa: BLE001 - the terminal went away: the position's stop and target still stand there
            said = f"posisi sungguhan belum bisa dibaca: {exc}"[:200]
        waiting = _next_hearing(book, now)
        if json.dumps(book, sort_keys=True, default=str) != before:
            _save_book(symbol, timeframe, book, folder)
    if waiting is not None and load_config(folder)["running"]:
        _hear_in_background(symbol, timeframe, waiting, bars, make_trader, now)
    return said


def _decide_bar(backend: Any, symbol: str, timeframe: str, make_trader: Callable[[int], Any],
                news_for: Callable[[str], dict[str, Any] | None], *, now: float, folder: Path | None, allow_live: bool) -> str:
    """Decide on the bar that closed last, once. Returns what came of it."""
    started = time.time()
    seen = council._num(backend.tick(symbol).get("seen"), 0.0)
    if seen and now - seen > council.QUIET_S:
        return "pasar tutup: tidak ada harga baru"
    offset = memory.clock_offset(backend, symbol, now)
    seconds = memory.TIMEFRAMES[timeframe]
    bar = memory.bar_start(now + offset, seconds)
    late = now + offset - bar
    book = load_book(symbol, timeframe, folder)
    if any(is_open(t) for t in book["trades"]):
        return "mengikuti trade uji yang terbuka"
    if bar <= book["last_bar"] or late > memory.decide_within(timeframe):
        return "menunggu bar berikutnya tutup"
    if late < council.GRACE_S:
        return "menunggu bar tutup"
    council.update(symbol, timeframe, memory.history_m5(symbol, backend))          # score this timeframe's earlier rounds
    if timeframe not in COUNCIL_EVERY_BAR:
        quick = _rust_view(symbol, timeframe, backend, now=now + offset)
        if quick.get("pending"):
            return f"menunggu model Rust: {quick.get('reason')}"
        if rust_side(quick) is None:
            return _pass_bar(symbol, timeframe, bar, folder, "Rust tidak melihat peluang di atas titik impas, dewan tidak ditanya" if quick.get("ok")
                             else str(quick.get("reason")))
    held = council.round_when_ready(backend, symbol, timeframe, make_trader, news=lambda: news_for(symbol), now=now)
    if held.get("sitting"):
        return "dewan sedang bersidang"
    failed = str(held.get("error") or "")
    view = _rust_view(symbol, timeframe, backend, now=now + offset)
    if view.get("pending"):
        return f"menunggu model Rust: {view.get('reason')}"
    now += time.time() - started               # the model may have taken a while: the trade opens at the price of this moment
    tick = backend.tick(symbol)
    bid, ask = float(tick["bid"]), float(tick["ask"])
    atr = float(view.get("atr") or held.get("atr") or 0.0)
    if atr <= 0:
        call: dict[str, Any] = {"side": None, "why": f"tanpa model Rust dan tanpa ronde dewan: {failed or view.get('reason')}"}
    else:
        weights = {k: v["weight"] for k, v in source_records(book["trades"]).items()}
        call = decide(view, None if failed else held, atr=atr, spread=max(0.0, ask - bid), weights=weights)
    _note_context(symbol, timeframe, view, spread=max(0.0, ask - bid), news=news_for)
    facts_id = _keep_facts(backend, symbol, timeframe, news_for, now=now, offset=offset) if call["side"] and (failed or not held.get("id")) else None
    with _lock:
        book = load_book(symbol, timeframe, folder)
        if bar <= book["last_bar"]:
            return "menunggu bar berikutnya tutup"
        book["last_bar"] = bar
        said = f"bar ini tanpa trade: {call['why']}"
        if call["side"]:
            digits = int(backend.symbol_spec(symbol).get("digits", 5))
            trade = open_trade(call, None if failed else held, view, symbol=symbol, timeframe=timeframe, bid=bid, ask=ask, atr=atr,
                               digits=digits, now=now, offset=offset, bar=bar)
            trade["facts_id"] = facts_id
            allowed = gate(book["trades"])
            book["trades"].append(trade)
            trade["order"] = (ai_orders.open_for(book["orders"], backend, trade, now, allow_live=allow_live) if allowed["passed"]
                              else f"hanya trade uji: {allowed['why']}")
            said = f"trade uji {council.SIDE_WORDS[call['side']]} dibuka di {trade['entry']}: {call['why']}"
        _save_book(symbol, timeframe, book, folder)
    return f"{said} (dewan gagal bersidang: {failed})" if failed else said


def _keep_facts(backend: Any, symbol: str, timeframe: str, news_for: Callable[[str], dict[str, Any] | None], *, now: float, offset: float) -> str | None:
    """The market as the seats would have read it, for a trade no round sat on. None when it cannot be read: its hearing reads the bars again."""
    try:
        return council.keep_moment(backend, symbol, timeframe, now=now, offset=offset, news=lambda: news_for(symbol))
    except Exception as exc:  # noqa: BLE001 - the trade itself does not wait for its later hearing
        logger.warning(f"[ai-trading] {symbol} {timeframe}: fakta saat buka tidak tersimpan: {type(exc).__name__}: {exc}")
        return None


def _pass_bar(symbol: str, timeframe: str, bar: float, folder: Path | None, why: str) -> str:
    """Mark a bar as decided without a trade."""
    with _lock:
        book = load_book(symbol, timeframe, folder)
        book["last_bar"] = max(bar, book["last_bar"])
        _save_book(symbol, timeframe, book, folder)
    return f"bar ini tanpa trade: {why}"


def _note_context(symbol: str, timeframe: str, view: dict[str, Any], *, spread: float, news: Callable[[str], dict[str, Any] | None]) -> None:
    """Keep what only a live moment knows (the spread, the mood) beside the decided bar, so the models can learn from it later."""
    if not view.get("ok"):
        return
    try:
        snap = news(symbol) or {}
        memory.record_context(symbol, timeframe, float(view["decided_at"]), spread=spread, mood=float((snap.get("mood") or {}).get("score") or 0.0),
                              fear_greed=(snap.get("fear_greed") or {}).get("value"))
    except Exception as exc:  # noqa: BLE001 - an extra for later training: the decision itself does not need it
        logger.warning(f"[ai-trading] {symbol} {timeframe}: konteks tidak tersimpan: {exc}")


def _rust_view(symbol: str, timeframe: str, backend: Any, *, now: float) -> dict[str, Any]:
    """What the Rust model says about the bar that just closed; a failure is an answer without a side, with its reason."""
    try:
        view = rust_trader.analyse(symbol, timeframe, backend, now=now, fresh=True)
    except Exception as exc:  # noqa: BLE001 - the council can still take a side by itself, and the page says why Rust did not
        logger.warning(f"[ai-trading] {symbol} {timeframe}: Rust: {type(exc).__name__}: {exc}")
        view = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}
    best = view.get("best") or {}
    _frames.setdefault(timeframe, {})["rust"] = {"ok": bool(view.get("ok")), "reason": view.get("reason"), "at": time.time(),
                      "best": {k: best.get(k) for k in ("name", "side", "p_win", "ev_atr", "stop_atr", "target_atr")} if best else None}
    return view


# ── start, stop and the page ─────────────────────────────────────────────────
def start(symbol: str, timeframes: Sequence[str] = FRAMES, *, folder: Path | None = None, council_folder: Path | None = None,
          now: float | None = None) -> dict[str, Any]:
    """Press Start: every closed bar of these timeframes is decided from now on."""
    frames = [tf for tf in memory.TIMEFRAMES if tf in timeframes]
    if not frames or len(frames) != len(set(timeframes)):
        raise AiTradingError(f"Timeframe: {', '.join(memory.TIMEFRAMES)}.")
    if not council.SYMBOL_RE.match(symbol or ""):
        raise AiTradingError("Pilih simbol dulu.")
    with _lock:
        cfg = load_config(folder)
        for left in cfg["timeframes"] if cfg["symbol"] else []:
            if cfg["symbol"] == symbol and left in frames:
                continue
            book = load_book(cfg["symbol"], left, folder)
            if book["orders"]["live"] or book["orders"]["unconfirmed"] or any(is_open(t) for t in book["trades"]):
                raise AiTradingError(f"Masih ada trade {cfg['symbol']} {left} yang terbuka. Tunggu sampai selesai sebelum ganti simbol atau timeframe.")
        # the council's own loop watches the first timeframe it sits on every bar of; this run asks for the others when their bar closes
        watched = next((tf for tf in COUNCIL_EVERY_BAR if tf in frames), None)
        council.save_config({"enabled": watched is not None, "symbol": symbol, **({"timeframe": watched} if watched else {})}, council_folder)
        cfg.update(running=True, symbol=symbol, timeframes=frames, started_at=time.time() if now is None else now)
        for timeframe in frames:
            book = load_book(symbol, timeframe, folder)
            if book["orders"]["errors"]:
                book["orders"].update(errors=0, note="")
                _save_book(symbol, timeframe, book, folder)
        _save_config(cfg, folder)
    _frames.clear()
    _state.update(note="dimulai, menunggu bar tutup", error="", at=time.time())
    return cfg


def stop(*, folder: Path | None = None, council_folder: Path | None = None) -> dict[str, Any]:
    """Press Stop: nothing new opens and no model is asked. What is open is still followed to its stop, target or time."""
    with _lock:
        cfg = load_config(folder)
        cfg["running"] = False
        _save_config(cfg, folder)
        council.save_config({"enabled": False}, council_folder)
    _state.update(note="dihentikan", error="", at=time.time())
    return cfg


def _brief(trade: dict[str, Any]) -> dict[str, Any]:
    """One row of the page's list: the trade with only the verdict of its hearing. ``trade`` gives the rest when the row is opened."""
    court = trade.get("court") or {}
    compare = court.get("compare") or {}
    return {**{k: v for k, v in trade.items() if k not in ("rules_used", "votes", "court")},
            "heard": {"claude": compare.get("claude") or (court.get("teacher") or {}).get("cause"), "council": compare.get("council"),
                      "same": compare.get("same")} if court else None}


def trade(trade_id: str, *, folder: Path | None = None) -> dict[str, Any] | None:
    """One trade of the chosen symbol with its whole hearing, or None when it is not kept."""
    cfg = load_config(folder)
    return next((t for book in _books(cfg, folder).values() for t in book["trades"] if t["id"] == trade_id), None)


def _books(cfg: dict[str, Any], folder: Path | None) -> dict[str, dict[str, Any]]:
    return {tf: load_book(cfg["symbol"], tf, folder) for tf in cfg["timeframes"]} if cfg["symbol"] else {}


def _together(books: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """The trades of every timeframe in the order they ended, the open ones last."""
    return sorted((t for book in books.values() for t in book["trades"]), key=lambda t: float(t.get("closed") or math.inf))


def rules(*, folder: Path | None = None, council_folder: Path | None = None) -> dict[str, Any]:
    """Every rule and lesson in force with its record, and the ones dropped last."""
    cfg = load_config(folder)
    books = _books(cfg, folder)
    if not books:
        return {"rules": [], "dropped": []}
    dropped = sorted((x for book in books.values() for x in book["dropped"]), key=lambda x: float(x.get("at") or 0.0))
    return {"rules": trade_court.rules_view(cfg["symbol"], next(iter(books)), _together(books), council_folder),
            "dropped": list(reversed(dropped[-10:]))}


def _model(symbol: str, timeframe: str) -> dict[str, Any] | None:
    """The Rust model in use: when it was trained, and how its last exam went."""
    saved, report = rust_trader.papers(symbol, timeframe)
    if not saved.get("model"):
        return None
    book = saved.get("explore") or {}
    return {"trained_at": saved["model"].get("trained_at"), "rounds": int(book.get("rounds") or 0), "exam": market_view.exam_of(saved, report)}


def _against_luck(state: dict[str, Any]) -> dict[str, Any]:
    """The council's own rounds beside a coin on the same rounds, and how often it reached Claude's call."""
    kept = council.record(state)
    return {"record": kept["council"], "coin": kept["baseline_same"], "likeness": {k: kept["likeness"][k] for k in ("same", "rounds", "streak")}}


def _frame_view(symbol: str, timeframe: str, book: dict[str, Any]) -> dict[str, Any]:
    """One timeframe's row on the page: what it does now, its open trade, its gate and the standing of its model and real order."""
    trades, orders, said = book["trades"], book["orders"], _frames.get(timeframe) or {}
    done = ended(trades)
    return {"timeframe": timeframe, "note": said.get("note") or "", "rust": said.get("rust"), "gate": gate(trades), "results": results(trades),
            "last": [{"id": t["id"], "side": t["side"], "status": t["status"], "r": t["r"]} for t in done[-GATE_TRADES:]],
            "open": next((_brief(t) for t in trades if is_open(t)), None), "model": _model(symbol, timeframe),
            "order": {"live": orders["live"], "unconfirmed": bool(orders["unconfirmed"]), "errors": orders["errors"], "note": orders["note"],
                      "closed": list(reversed(orders["closed"][-10:]))}}


def _council_view(symbol: str, frames: Sequence[str], council_folder: Path | None) -> dict[str, Any]:
    """The round held last on any of the timeframes, and the council's standing there."""
    states = {tf: council.load(symbol, tf, council_folder) for tf in frames}
    newest = max(states, key=lambda tf: float(states[tf]["rounds"][-1].get("asked_at") or 0.0) if states[tf]["rounds"] else 0.0)
    state = states[newest]
    last = state["rounds"][-1] if state["rounds"] else None
    return {"timeframe": newest,
            "last": {k: last.get(k) for k in ("id", "asked_at", "decision", "net", "answered", "why", "votes")} if last else None,
            "seats": [{"key": s["key"], "label": s["label"], "weight": round(state["weights"][s["key"]], 2)} for s in council.LENS_SEATS],
            "calls_today": council.calls_today(folder=council_folder), "max_calls_day": council.load_config(council_folder)["max_calls_day"],
            "loop": council.loop_state(), **_against_luck(state)}


def status(*, folder: Path | None = None, council_folder: Path | None = None, limit: int = 30) -> dict[str, Any]:
    """What the page polls: small, so a phone can keep it open. The hearings and the rules are asked for apart (``trade``, ``rules``)."""
    cfg = load_config(folder)
    books = _books(cfg, folder)
    trades = _together(books)
    done = ended(trades)
    return {
        "config": cfg, "symbol": cfg["symbol"], "timeframes": cfg["timeframes"] or list(FRAMES), "loop": dict(_state),
        "frames": [_frame_view(cfg["symbol"], tf, book) for tf, book in books.items()],
        "trades": [_brief(t) for t in reversed(done[-limit:])],
        "results": results(trades), "sources": source_records(trades), "needed": GATE_TRADES, "max_losses": GATE_MAX_LOSSES,
        "hearing": _court is not None and _court.is_alive(), "waiting_court": sum(1 for t in done if not t.get("court")),
        "likeness": trade_teacher.likeness(trades), "causes": trade_teacher.cause_table(trades),
        "council": _council_view(cfg["symbol"], list(books), council_folder) if books else None,
    }


# ── the loop ─────────────────────────────────────────────────────────────────
def enabled() -> bool:
    return os.getenv("TRADING_AI", "on").strip().lower() not in ("off", "0", "false", "no")


def _loop(backend: Callable[[], Any], make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None]) -> None:
    while not _stop.wait(POLL_S):
        try:
            _state.update(note=step(backend(), make_trader, news_for), error="", at=time.time())
        except Exception as exc:  # noqa: BLE001 - the loop outlives any single failure; the page shows it
            logger.warning(f"[ai-trading] {type(exc).__name__}: {exc}")
            _state.update(error=str(exc)[:300] or type(exc).__name__, at=time.time())


def start_loop(backend: Callable[[], Any], make_trader: Callable[[int], Any], news_for: Callable[[str], dict[str, Any] | None]) -> bool:
    """Start the loop with the trading server, once. It does nothing until Start was pressed, also before the last restart."""
    global _thread
    if not enabled() or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(backend, make_trader, news_for), name="ai-trading", daemon=True)
    _thread.start()
    return True


__all__ = ["AiTradingError", "start", "stop", "status", "step", "decide", "gate", "source_records", "start_loop", "trade", "rules"]
