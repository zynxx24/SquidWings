"""The LLM reads the user's own trades: why the position was probably opened, and how the close compares with the open.

Numbers come from code, words from the model. When a position of the user's is seen open, its opening is noted (price, time,
stop, target); when it closes, ``facts`` measures it on the M5 bars of the store (what it earned, the best and worst the price
did while it was open, how much of the best was kept, what the price did in the hour after the close, the market at the entry)
and the model is asked to read those facts. The reason for opening is a guess from the data and is said to be one, unless the
user's own note came with the order. A trade whose opening was never seen cannot be compared with its close and is kept as such.

Trades the auto trader opened (comment ``auto``) are not the user's and are left out. Calls are capped per day
(``TRADING_REVIEW_MAX_PER_DAY``), and ``TRADING_REVIEW_AUTO=off`` stops the background reader.
"""

from __future__ import annotations

import contextlib
import json
import os
import threading
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading import journal
from addons.trading.quant import freedata, m5store
from brain.utils.logger import get_logger

logger = get_logger(__name__)
FOLDER = Path(os.getenv("TRADING_REVIEW_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "reviews")
POLL_S = 60.0
MAX_PER_DAY = 20
RETRY_S = 600.0                  # a trade waiting for the model, or for price history, is looked at again after this long
LOOKBACK_DAYS = 14
KEEP_TRACKED_S = 60 * 86400.0
AFTER_BARS = 12                  # M5 bars after the close that are looked at (one hour)
ATR_BARS = 14
M15 = 900
QUALITY = ("baik", "cukup", "lemah")
CONFIDENCE = ("rendah", "sedang", "tinggi")
SYSTEM = (
    "Kamu pelatih trading yang jujur. Pengguna membuka dan menutup satu posisi sendiri. Kamu hanya diberi angka yang sudah diukur: "
    "pakai angka itu, jangan mengarang harga, berita, atau niat. Alasan pengguna membuka posisi tidak kamu ketahui, jadi tulis "
    "dugaan paling masuk akal dari konteks pasar dan sebut itu dugaan, kecuali ada catatan pengguna. Bandingkan penutupan dengan "
    "pembukaan: apakah keluarnya sesuai gerak harga selama posisi, berapa yang tersisa dari puncak untung, dan apa yang terjadi "
    "satu jam sesudahnya. Satu pelajaran konkret, satu kalimat. Tulis bahasa Indonesia biasa, tanpa tanda pisah panjang. "
    'Jawab hanya JSON: {"alasan_masuk": "...", "mutu_masuk": "baik|cukup|lemah", "tutup_vs_buka": "...", '
    '"mutu_keluar": "baik|cukup|lemah", "pelajaran": "...", "keyakinan": "rendah|sedang|tinggi"}'
)
_lock = threading.Lock()
_thread: threading.Thread | None = None
_stop = threading.Event()


def enabled() -> bool:
    return os.getenv("TRADING_REVIEW_AUTO", "on").strip().lower() not in ("off", "0", "false", "no")


def max_per_day() -> int:
    with contextlib.suppress(ValueError):
        return max(0, int(os.getenv("TRADING_REVIEW_MAX_PER_DAY", "").strip() or MAX_PER_DAY))
    return MAX_PER_DAY


def ticket_of(value: Any) -> int | None:
    """A ticket number from a journal row or a deal; None when it is not a number."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def journal_orders() -> dict[int, dict[str, Any]]:
    """The journal's order rows by ticket: where a trade came from (the panel or the auto trader) and why it was sent."""
    out: dict[int, dict[str, Any]] = {}
    for row in journal.read():
        ticket = ticket_of(row.get("ticket"))
        if row.get("event") == "order" and ticket is not None:
            out[ticket] = row
    return out


# ── what the price did ───────────────────────────────────────────────────────
def bars_of(symbol: str) -> np.ndarray:
    """The M5 store as [t, o, h, l, c, v] rows, oldest first."""
    return np.array(m5store.load(m5store.instrument(symbol)), dtype=float).reshape(-1, 6)


def aggregate(bars: np.ndarray, seconds: int) -> np.ndarray:
    """Bars of ``seconds`` made from M5 ones: [t, o, h, l, c], the last one possibly still forming."""
    if not len(bars):
        return np.zeros((0, 5))
    key = (bars[:, 0] // seconds).astype(np.int64)
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    ends = np.r_[starts[1:], len(bars)]
    return np.array([[key[a] * seconds, bars[a, 1], bars[a:b, 2].max(), bars[a:b, 3].min(), bars[b - 1, 4]] for a, b in zip(starts, ends, strict=True)])


def atr_at(bars: np.ndarray, at: float) -> float | None:
    """ATR(14) of the M15 bars that closed before ``at`` (price units)."""
    m15 = aggregate(bars[bars[:, 0] < at - M15], M15) if len(bars) else np.zeros((0, 5))
    if len(m15) < ATR_BARS + 1:
        return None
    high, low, close = m15[:, 2], m15[:, 3], m15[:, 4]
    tr = np.maximum(high[1:] - low[1:], np.maximum(abs(high[1:] - close[:-1]), abs(low[1:] - close[:-1])))
    return float(tr[-ATR_BARS:].mean())


def session_of(symbol: str, at: float) -> str:
    utc = at - freedata.server_offset(at, freedata.clock_rule(m5store.instrument(symbol)))
    hour = int(utc // 3600 % 24)
    return ("Asia" if hour < 7 else "London" if hour < 12 else "London-New York" if hour < 16 else "New York" if hour < 21 else "sepi")


def smoothed(close: np.ndarray, half_life: int) -> float:
    """The last ``4 * half_life`` closes averaged with weights that halve every ``half_life`` bars back."""
    window = close[-4 * half_life:]
    return float(np.average(window, weights=0.5 ** (np.arange(len(window))[::-1] / half_life)))


def entry_context(bars: np.ndarray, side: int, at: float, atr: float) -> dict[str, Any]:
    """The market in the last bars before the entry, in ATR, signed so that positive means with the trade."""
    m15 = aggregate(bars[bars[:, 0] < at - M15], M15)
    if len(m15) < 55:
        return {}
    close = m15[:, 4]
    e20, e50 = smoothed(close, 20), smoothed(close, 50)
    last = float(close[-1])
    span = m15[-20:, 2].max() - m15[-20:, 3].min()
    day = bars[(bars[:, 0] >= at // 86400 * 86400) & (bars[:, 0] < at)]
    return {"tren_m15": "naik" if e20 > e50 + 0.1 * atr else "turun" if e20 < e50 - 0.1 * atr else "datar",
            "searah_tren": bool(side * (e20 - e50) > 0.1 * atr), "jarak_ke_ema50_atr": round(side * (last - e50) / atr, 2),
            "momentum_8bar_atr": round(side * (last - float(close[-9])) / atr, 2),
            "posisi_di_rentang_20bar": round((last - m15[-20:, 3].min()) / span, 2) if span > 0 else None,
            "jarak_ke_open_hari_atr": round(side * (last - float(day[0, 1])) / atr, 2) if len(day) else None,
            "atr_m15": round(atr, 2)}


def facts(trade: dict[str, Any], bars: np.ndarray) -> dict[str, Any] | None:
    """The measured trade: None when the price history of its time is not there."""
    side = 1 if trade["side"] == "buy" else -1
    opened, closed = float(trade["open_time"]), float(trade["close_time"])
    inside = bars[(bars[:, 0] >= opened - 300) & (bars[:, 0] < closed)]
    atr = atr_at(bars, opened)
    if not len(inside) or atr is None or closed <= opened:
        return None
    entry, exit_ = float(trade["open_price"]), float(trade["close_price"])
    best = float(inside[:, 2].max() - entry) if side > 0 else float(entry - inside[:, 3].min())
    worst = float(entry - inside[:, 3].min()) if side > 0 else float(inside[:, 2].max() - entry)
    best, worst = max(best, 0.0), max(worst, 0.0)
    moved = side * (exit_ - entry)
    when_best = inside[int(np.argmax(inside[:, 2] if side > 0 else -inside[:, 3])), 0]
    later = bars[(bars[:, 0] >= closed) & (bars[:, 0] < closed + AFTER_BARS * 300)]
    sl, tp = trade.get("sl"), trade.get("tp")
    why = "manual"
    if sl and abs(exit_ - float(sl)) <= 0.15 * atr:
        why = "kena SL"
    elif tp and abs(exit_ - float(tp)) <= 0.15 * atr:
        why = "kena TP"
    risk = abs(entry - float(sl)) if sl else 0.0
    out: dict[str, Any] = {
        "simbol": trade["symbol"], "arah": trade["side"], "lot": trade.get("volume"),
        "buka": {"waktu": stamp(opened), "harga": entry, "sesi": session_of(trade["symbol"], opened)},
        "tutup": {"waktu": stamp(closed), "harga": exit_, "cara": why},
        "durasi_menit": round((closed - opened) / 60),
        "hasil": {"uang": trade.get("profit"), "gerak_poin": round(moved, 2), "dalam_atr": round(moved / atr, 2),
                  "dalam_R": round(moved / risk, 2) if risk > 0 else None},
        "selama_posisi": {"puncak_untung_atr": round(best / atr, 2), "puncak_rugi_atr": round(worst / atr, 2),
                          "menit_ke_puncak_untung": round((when_best - opened) / 60),
                          "tersisa_dari_puncak_atr": round((best - moved) / atr, 2)},
        "sl": sl, "tp": tp, "catatan_pengguna": str(trade.get("reason") or "")[:300],
        "konteks_saat_buka": entry_context(bars, side, opened, atr)}
    if len(later) >= AFTER_BARS // 2:
        out["satu_jam_setelah_tutup"] = {"gerak_searah_posisi_atr": round(side * (float(later[-1, 4]) - exit_) / atr, 2)}
    return out


def stamp(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(at)) + " (jam server)"


# ── the model's reading ──────────────────────────────────────────────────────
def build_prompt(measured: dict[str, Any]) -> str:
    return "Posisi pengguna yang sudah ditutup, hasil ukuran dari data harga:\n" + json.dumps(measured, ensure_ascii=False, indent=1)


def parse_review(text: str) -> dict[str, Any] | None:
    """The JSON object in the model's answer, its words cut to size and its grades limited to the allowed ones."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        raw = json.loads(text[start:end + 1])
    except ValueError:
        return None
    if not isinstance(raw, dict) or not str(raw.get("alasan_masuk", "")).strip():
        return None
    return {"alasan_masuk": str(raw["alasan_masuk"]).strip()[:600], "mutu_masuk": _grade(raw, "mutu_masuk", QUALITY),
            "tutup_vs_buka": str(raw.get("tutup_vs_buka", "")).strip()[:600], "mutu_keluar": _grade(raw, "mutu_keluar", QUALITY),
            "pelajaran": str(raw.get("pelajaran", "")).strip()[:300], "keyakinan": _grade(raw, "keyakinan", CONFIDENCE)}


def _grade(raw: dict[str, Any], key: str, allowed: tuple[str, ...]) -> str:
    value = str(raw.get(key, "")).strip().lower()
    return value if value in allowed else "tidak jelas"


# ── what is kept ─────────────────────────────────────────────────────────────
def _tracked_path() -> Path:
    return FOLDER / "tracked.json"


def _reviews_path() -> Path:
    return FOLDER / "reviews.jsonl"


def _read_tracked() -> dict[str, dict[str, Any]]:
    with contextlib.suppress(OSError, ValueError):
        return dict(json.loads(_tracked_path().read_text(encoding="utf-8")))
    return {}


def _write_tracked(tracked: dict[str, dict[str, Any]]) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = _tracked_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(tracked), encoding="utf-8")
    tmp.replace(_tracked_path())


def is_users(item: dict[str, Any]) -> bool:
    return not str(item.get("comment") or "").startswith("auto")


def placed_by_auto(orders: dict[int, dict[str, Any]], ticket: int) -> bool:
    """The auto-trader's journal says it placed this ticket; a ticket it never logged is the user's own."""
    order = orders.get(ticket)
    return order is not None and order.get("source") == "auto"


def observe(positions: list[dict[str, Any]], now: float | None = None) -> list[int]:
    """Note each open position of the user's the first time it is seen: this is what a close is later compared with."""
    now = time.time() if now is None else now
    orders = journal_orders()
    fresh: list[int] = []
    with _lock:
        tracked = _read_tracked()
        for p in positions:
            number = ticket_of(p.get("ticket"))
            if number is None or not is_users(p) or placed_by_auto(orders, number):
                continue
            ticket = str(number)
            if ticket not in tracked:
                fresh.append(number)
                logged = orders.get(number)
                tracked[ticket] = {"symbol": p["symbol"], "side": p["side"], "volume": p["volume"], "open_price": p["open_price"],
                                   "open_time": p["time"], "sl": p.get("sl"), "tp": p.get("tp"), "seen_at": now,
                                   "reason": logged.get("reason", "") if logged else ""}
            else:                                           # a stop or target moved by hand is part of the story
                tracked[ticket]["sl"], tracked[ticket]["tp"] = p.get("sl"), p.get("tp")
        tracked = {t: v for t, v in tracked.items() if now - float(v.get("seen_at", now)) < KEEP_TRACKED_S}
        _write_tracked(tracked)
    return fresh


def read_reviews() -> dict[int, dict[str, Any]]:
    """Every saved review by ticket; a later line for a ticket replaces an earlier one (a retry after the model was away)."""
    out: dict[int, dict[str, Any]] = {}
    with contextlib.suppress(OSError):
        for line in _reviews_path().read_text(encoding="utf-8").splitlines():
            with contextlib.suppress(ValueError, KeyError):
                row = json.loads(line)
                out[int(row["ticket"])] = row
    return out


def _save(row: dict[str, Any]) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    with _reviews_path().open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")


def review_trade(trade: dict[str, Any], trader: Any, bars: np.ndarray | None = None, now: float | None = None) -> dict[str, Any]:
    """Measure one closed trade and ask the model to read it. Always returns the saved row: without the model it keeps the
    measurements and says why there are no words yet."""
    now = time.time() if now is None else now
    measured = facts(trade, bars_of(trade["symbol"]) if bars is None else bars)
    row: dict[str, Any] = {"ticket": int(trade["ticket"]), "symbol": trade["symbol"], "side": trade["side"], "profit": trade.get("profit"),
                           "created_at": now, "facts": measured, "review": None, "model": getattr(trader, "model", ""), "state": "ukur"}
    if measured is None:
        row.update(state="tanpa data harga", note="riwayat harga M5 untuk waktu posisi ini belum ada di gudang")
        return row
    if not getattr(trader, "available", False):
        row.update(state="menunggu model", note=getattr(trader, "why_unavailable", "") or "model tidak tersedia")
        return row
    text = trader.ask_text(build_prompt(measured), SYSTEM)
    parsed = parse_review(text) if text else None
    if parsed is None:
        row.update(state="menunggu model", note=(getattr(trader, "last_error", "") or "balasan model tidak terbaca")[:200])
        return row
    row.update(state="selesai", review=parsed)
    return row


def closed_trades(deals: list[dict[str, Any]], tracked: dict[str, dict[str, Any]], orders: dict[int, dict[str, Any]]) -> tuple[list[dict[str, Any]], list[int]]:
    """Closed deals of the user's that were seen opening (the trades to read), and the tickets whose opening was never seen."""
    ready: list[dict[str, Any]] = []
    unseen: list[int] = []
    for d in deals:
        ticket = ticket_of(d.get("ticket"))
        if ticket is None or not is_users(d) or placed_by_auto(orders, ticket) or d.get("symbol") is None:
            continue
        opening = tracked.get(str(ticket))
        if opening is None:
            unseen.append(ticket)
            continue
        ready.append({**opening, "ticket": ticket, "side": d.get("side") or opening["side"], "close_price": float(d["price"]),
                      "close_time": float(d["time"]), "profit": float(d.get("profit") or 0.0)})
    return ready, unseen


def sweep(backend: Any, make_trader: Callable[[int], Any], now: float | None = None, max_new: int = 3) -> dict[str, Any]:
    """Note new open positions, then read the closed ones not read yet (at most ``max_new``, within the day's cap)."""
    now = time.time() if now is None else now
    try:
        positions, deals = backend.positions(), backend.history(LOOKBACK_DAYS)
    except Exception as exc:  # noqa: BLE001 - not connected: nothing to read now
        return {"ok": False, "reason": f"belum terhubung ke MT4: {str(exc)[:120]}"}
    fresh = observe(positions, now)
    with _lock:
        tracked = _read_tracked()
    ready, unseen = closed_trades(deals, tracked, journal_orders())
    done = read_reviews()
    today = sum(1 for r in done.values() if now - float(r.get("created_at", 0)) < 86400 and r.get("state") == "selesai")
    todo = [t for t in ready if _due(done.get(t["ticket"]), now)]
    todo = todo[:max(0, min(max_new, max_per_day() - today))]
    read: list[int] = []
    waiting = 0
    if todo:
        trader = make_trader(len(todo))
        try:
            bars = {sym: bars_of(sym) for sym in {t["symbol"] for t in todo}}
            for trade in todo:
                row = review_trade(trade, trader, bars[trade["symbol"]], now)
                if row["state"] == "selesai":
                    read.append(row["ticket"])
                else:
                    waiting += 1
                previous = done.get(trade["ticket"])
                if row["state"] == "selesai" or previous is None or previous.get("state") != row["state"]:
                    with _lock:
                        _save(row)
        finally:
            with contextlib.suppress(Exception):
                trader.close()
    return {"ok": True, "opened": fresh, "read": read, "waiting": waiting, "unseen": unseen[:20], "today": today + len(read),
            "cap": max_per_day()}


def _due(previous: dict[str, Any] | None, now: float) -> bool:
    """A trade is read once; one that could not be read yet is tried again after ``RETRY_S``."""
    if previous is None:
        return True
    return previous.get("state") != "selesai" and now - float(previous.get("created_at", 0)) >= RETRY_S


def review_open(position: dict[str, Any], trader: Any, now: float | None = None) -> dict[str, Any]:
    """On request: read a position that is still open, as if it closed at the current price (its facts say so)."""
    now = time.time() if now is None else now
    trade = {"ticket": position["ticket"], "symbol": position["symbol"], "side": position["side"], "volume": position["volume"],
             "open_price": position["open_price"], "open_time": position["time"], "close_price": position["price"],
             "close_time": now, "profit": position.get("profit"), "sl": position.get("sl"), "tp": position.get("tp"),
             "reason": journal_orders().get(ticket_of(position["ticket"]) or -1, {}).get("reason", "")}
    row = review_trade(trade, trader, None, now)
    row["open"] = True
    return row


# ── what the panel shows ─────────────────────────────────────────────────────
def listing(limit: int = 30) -> list[dict[str, Any]]:
    rows = sorted(read_reviews().values(), key=lambda r: -float(r.get("created_at", 0)))
    return rows[:max(1, min(limit, 200))]


def summary() -> dict[str, Any]:
    """What the reviews say together: how the entries and exits were graded, and how much of the best price the closes kept."""
    rows = [r for r in read_reviews().values() if r.get("facts")]
    graded = [r for r in rows if r.get("review")]
    left = [r["facts"]["selama_posisi"]["tersisa_dari_puncak_atr"] for r in rows]
    with_trend = [r["facts"]["konteks_saat_buka"].get("searah_tren") for r in rows if r["facts"].get("konteks_saat_buka")]
    profits = [float(r.get("profit") or 0.0) for r in rows]
    return {"trades": len(rows), "read": len(graded), "waiting": len(rows) - len(graded),
            "entry": dict(Counter(r["review"]["mutu_masuk"] for r in graded)), "exit": dict(Counter(r["review"]["mutu_keluar"] for r in graded)),
            "avg_left_on_table_atr": round(float(np.mean(left)), 2) if left else None,
            "share_with_trend": round(sum(1 for t in with_trend if t) / len(with_trend), 2) if with_trend else None,
            "net": round(sum(profits), 2) if profits else None,
            "win_rate": round(sum(1 for p in profits if p > 0) / len(profits), 2) if profits else None}


# ── the background reader ────────────────────────────────────────────────────
def _loop(backend: Callable[[], Any], make_trader: Callable[[int], Any]) -> None:
    while not _stop.wait(POLL_S):
        with contextlib.suppress(Exception):               # the reader outlives any single failure
            b = backend()
            if b is not None:
                sweep(b, make_trader)


def start(backend: Callable[[], Any], make_trader: Callable[[int], Any]) -> bool:
    """Start the reader once. False when it is off or already running."""
    global _thread
    if not enabled() or (_thread and _thread.is_alive()):
        return False
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(backend, make_trader), name="trading-review", daemon=True)
    _thread.start()
    return True


def stop() -> None:
    _stop.set()
