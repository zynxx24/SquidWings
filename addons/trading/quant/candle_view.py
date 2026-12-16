"""The candle model inside the trading system: its forecast on the live bars, the price scenarios it implies, and the block the
council's candle seat reads.

The forecast is the next 12 M5 candles (one hour) as a middle guess with a 10-90% band, from the quantile trees trained in Rust
(``candle_boost``). From it come scenarios, plans tied to a price, the way a trader writes them:

* ``reversal_buy``: if the price falls to the bottom of the model's 80% band for the hour (level A, where only one move
  in ten ends), buy; stop half an ATR below, target the model's middle guess for the end of the hour.
* ``reversal_sell``: the same at the top of the band (level B).
* ``trend``: when the model leans one way (its chance of a higher close, averaged over candles 3, 6 and 12, is at least
  ``LEAN`` away from even), enter now; stop at the far edge of the band over the next half hour, target the
  middle guess of the hour's high (buy) or low (sell).

A forecast is worked out once per new M5 bar and model file, and costs a few milliseconds.
"""

from __future__ import annotations

import math
import threading
from typing import Any

import numpy as np

from addons.trading.quant import candle_boost, m5store, memory

LEAN = 0.06               # a trend scenario needs the averaged chance of a higher close this far from 0.5
REVERSAL_STOP_ATR = 0.5   # beyond the band's edge
MIN_BARS = 1200           # fewer live bars than this are topped up from the M5 store
_lock = threading.Lock()
_views: dict[tuple[str, float, float], dict[str, Any]] = {}       # the newest forecast only


def _as_array(bars: list[dict[str, float]]) -> np.ndarray:
    return np.array([[b["t"], b["o"], b["h"], b["l"], b["c"], b.get("v", 0.0)] for b in bars], dtype=np.float64)


def _m5_bars(symbol: str, bars: list[dict[str, float]] | None) -> np.ndarray:
    """The newest M5 bars: the ones given, else the EA's saved bars, topped up from the M5 store when they are too few."""
    rows = bars if bars is not None else memory.history_m5(symbol)
    arr = _as_array(rows) if rows else np.zeros((0, 6))
    if len(arr) < MIN_BARS:
        stored = np.array(m5store.load(symbol), dtype=np.float64)
        if len(stored):
            merged = {float(r[0]): r for r in stored}
            merged.update({float(r[0]): r for r in arr})
            arr = np.array([merged[t] for t in sorted(merged)])
    return arr


def view(symbol: str, bars: list[dict[str, float]] | None = None, *, price: float | None = None) -> dict[str, Any]:
    """The forecast and its scenarios for the newest bar, or {"ok": False, "reason": ...}."""
    instrument = m5store.instrument(symbol)
    path = candle_boost.model_path(instrument)
    try:
        if not path.exists():
            return {"ok": False, "reason": "belum ada model candle: latihan otomatis membuatnya setelah riwayat M5 cukup"}
        arr = _m5_bars(symbol, bars)
        if not len(arr):
            return {"ok": False, "reason": "belum ada bar M5"}
        key = (symbol, float(arr[-1, 0]), path.stat().st_mtime)
        with _lock:                                          # one forecast at a time; the others then read it
            if key not in _views:
                found = {"ok": True, "symbol": symbol, **candle_boost.predict(arr, instrument)}
                _views.clear()
                _views[key] = found
            out = dict(_views[key])
        out["scenarios"] = scenarios(out, price)
        return out
    except Exception as exc:  # noqa: BLE001 - the model is extra evidence; everything else works without it
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:300]}


# ── scenarios ───────────────────────────────────────────────────────────────
def scenarios(fc: dict[str, Any], price: float | None = None) -> list[dict[str, Any]]:
    """Price-level plans from the forecast (see the module text). Prices are rounded to the forecast's precision."""
    q = fc.get("quantiles_atr") or []
    if not q:
        return []
    close, atr_price = float(fc["close"]), float(fc["atr_price"])
    rel = atr_price / close if close else 0.0
    to_price = lambda r: round(close * math.exp(r * rel), 3)   # noqa: E731
    now_price = float(price) if price else close
    k_all = range(len(q))
    band_low = min(q[k][2][0] for k in k_all)                  # the 10% low over the hour
    band_high = max(q[k][1][2] for k in k_all)                 # the 90% high over the hour
    mid_end = q[-1][0][1]
    p_ups = [c["p_up"] for c in fc["candles"]]
    picks = [p_ups[i] for i in (2, 5, len(p_ups) - 1) if i < len(p_ups)]
    lean = (sum(picks) / len(picks) - 0.5) if picks else 0.0
    exam = fc.get("exam") or {}
    edge, band_edge = bool(exam.get("edge")), bool(exam.get("band_edge"))
    # the reversals stand on the band, the trend entry on the direction: each is graded by its own part of the exam
    graded = {"reversal_buy": band_edge, "reversal_sell": band_edge, "trend": edge}
    valid_until = int(fc["last_bar_time"]) + 300 * (len(q) + 1)
    hold_s = 300 * len(q)
    out: list[dict[str, Any]] = []

    def add(kind: str, side: str, entry: float, stop: float, target: float, why: str, order: str) -> None:
        risk, reward = abs(entry - stop), abs(target - entry)
        if risk <= 0 or reward <= 0 or (target - entry) * (1 if side == "buy" else -1) <= 0:
            return
        strength = "teruji" if graded[kind] else ("lemah (arah model belum lebih dekat dari tebakan tanpa otak)" if kind == "trend"
                                                  else "lemah (pita model belum lebih akurat dari tebakan tanpa otak)")
        out.append({"kind": kind, "side": side, "order": order, "entry": entry, "stop": stop, "target": target,
                    "rr": round(reward / risk, 2), "risk_atr": round(risk / atr_price, 2) if atr_price else None,
                    "valid_until": valid_until, "hold_s": hold_s, "why": why, "strength": strength})

    a, b = to_price(band_low), to_price(band_high)
    add("reversal_buy", "buy", a, to_price(band_low - REVERSAL_STOP_ATR), to_price(mid_end),
        f"kalau harga turun ke A {a} (bawah pita 80% sejam ke depan) → BUY, target kembali ke tengah", "limit")
    add("reversal_sell", "sell", b, to_price(band_high + REVERSAL_STOP_ATR), to_price(mid_end),
        f"kalau harga naik ke B {b} (atas pita 80% sejam ke depan) → SELL, target kembali ke tengah", "limit")
    if abs(lean) >= LEAN:
        half = range(min(6, len(q)))
        if lean > 0:
            add("trend", "buy", now_price, to_price(min(q[k][2][0] for k in half)), to_price(max(q[k][1][1] for k in k_all)),
                f"model condong naik (P naik rata-rata {0.5 + lean:.0%}) → BUY sekarang", "market")
        else:
            add("trend", "sell", now_price, to_price(max(q[k][1][2] for k in half)), to_price(min(q[k][2][1] for k in k_all)),
                f"model condong turun (P naik rata-rata {0.5 + lean:.0%}) → SELL sekarang", "market")
    return out


def compact(v: dict[str, Any]) -> dict[str, Any] | None:
    """What the candle seat reads: the exam first, then the path, the band and the scenarios."""
    if not v.get("ok"):
        return None
    per = {c["candle"]: c for c in v.get("exam_per_candle") or []}
    exam = v.get("exam") or {}

    def scored(k: int) -> dict[str, Any] | None:
        c = per.get(k)
        return {k2: c[k2] for k2 in ("closeness", "closeness_no_brain", "direction_hit", "direction_majority", "band_80_hit")} if c else None

    return {
        "exam": {"model": v.get("size"), "error_vs_no_brain": exam.get("score"), "edge": exam.get("edge"),
                 "band_error_vs_no_brain": exam.get("band_score"), "band_edge": exam.get("band_edge"),
                 "walk_forward": v.get("walk_forward"), "candle_1": scored(1), "candle_12": scored(12)},
        "close": v["close"], "atr": v["atr_price"],
        "path": [{"candle": c["candle"], "close_mid": c["close"], "close_10_90": c["close_p10_p90"], "p_up": c["p_up"]}
                 for c in v["candles"] if c["candle"] in (1, 3, 6, 12)],
        "band_hour": {"low_10": min(c["low_p10"] for c in v["candles"]), "high_90": max(c["high_p90"] for c in v["candles"])},
        "scenarios": [{k: s[k] for k in ("kind", "side", "order", "entry", "stop", "target", "rr")} for s in v.get("scenarios", [])],
    }


def for_llm(symbol: str, price: float | None = None) -> dict[str, Any] | None:
    """The compact block for the council, or None when there is no model (the seat then sits out)."""
    return compact(view(symbol, price=price))


__all__ = ["view", "scenarios", "compact", "for_llm"]
