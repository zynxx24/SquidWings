"""The market as the council's seats read it: the Rust model's plans, similar past moments, and how this hour usually went.

This replaced the numpy brain (16 Dec 2026, docs/AI_TRADING.md). Nothing here is trained: the only model is the Rust learner
(``rust_trader``), and everything else is counted from the memory (``memory.Dataset``), one row per closed bar with what was known
then and what every plan did next.

* ``Market.dataset`` is that memory for one symbol and timeframe, kept until the next bar closes.
* ``Market.analyse`` is the view of the bar that just closed: the Rust model's chance and expected result per plan with its exam,
  the ``NEIGHBOURS`` past moments whose measurements looked most like now and how the reference buy and sell ended after them, the
  reference plan's record in this session, hour, weekday and near big news, the regime, and what is unusual now.

Without a Rust model the view still holds the history (``plans`` is empty and ``model_reason`` says why), so the seat that reads
past moments never waits for a training. Only rows whose outcome was complete before now count, and the measurements are scaled on
those rows alone, so nothing comes from the future.
"""

from __future__ import annotations

import contextlib
import math
import threading
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading import news as market_news
from addons.trading.quant import cycles, memory, regime, sessions
from addons.trading.quant.memory import PLANS, SL, TIMEOUT, TP
from brain.utils.logger import get_logger

logger = get_logger(__name__)

NEIGHBOURS = 40
MIN_ROWS = 200            # fewer finished rows than this say nothing about "moments like now"
MARKETS_MAX = 16          # symbols and timeframes whose memory is kept at once; one memory holds tens of MB
COVERAGE_MIN = 0.3        # news and live measurements are read once they cover this share of the memory
SLOW_SPAN_DAYS = 90.0     # the month and moon calendars join once the memory spans this many days (three of each)
NEWS_COLUMNS = ("news_known", "news_next_h", "news_prev_h", "news_high_4h", "news_high_past2h", "news_medium_4h")
LIVE_COLUMNS = ("live_context", "mood", "fear_greed")
GROUPS = {"level": "lv_", "waktu": "tm_", "siklus": "cy_", "rezim": "rg_", "harian": "dl_", "makro": "mc_"}
DAYS = ("Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min")
NEWS_UNKNOWN, NEWS_NEAR, NEWS_FAR = "tidak diketahui", "dekat berita besar (±2 jam)", "jauh dari berita besar"
BUY, SELL = PLANS.index((1, *memory.REFERENCE)), PLANS.index((-1, *memory.REFERENCE))


def coverage_mask(names: list[str], x: np.ndarray, times: np.ndarray | None = None) -> tuple[np.ndarray, dict[str, float]]:
    """Columns left out because they are known for too few rows: a row where they are known would look
    unlike anything a model learned from, and it would guess wildly on exactly the rows that matter.

    With ``times`` the slow calendars are judged too: until the rows span ``SLOW_SPAN_DAYS`` the place in
    the month and the moon's phase only ever went one way, so they would stand in for "later" and teach
    a model the trend of those weeks.
    """
    mask = np.zeros(len(names), dtype=bool)
    share = {"news": float(np.nanmean(x[:, names.index("news_known")])) if len(x) else 0.0,
             "live": float(np.nanmean(x[:, names.index("live_context")])) if len(x) else 0.0}
    for group, cols in (("news", NEWS_COLUMNS), ("live", LIVE_COLUMNS)):
        if share[group] < COVERAGE_MIN:
            for col in cols:
                mask[names.index(col)] = True
    if times is not None:
        share["span_days"] = float(times[-1] - times[0]) / 86400.0 if len(times) else 0.0
        if share["span_days"] < SLOW_SPAN_DAYS:
            for col in cycles.SLOW_COLUMNS:
                if col in names:
                    mask[names.index(col)] = True
    return mask, {k: round(v, 3) for k, v in share.items()}


def group_mask(names: list[str], left_out: tuple[str, ...]) -> np.ndarray:
    """True for the columns of the optional groups named in ``left_out``."""
    prefixes = tuple(GROUPS[g] for g in left_out)
    return np.array([bool(prefixes) and n.startswith(prefixes) for n in names], dtype=bool)


# ── counted from the memory ──────────────────────────────────────────────────
def _weekday(t: float) -> str:
    return DAYS[int(((t // 86400) + 3) % 7)]


def _news_key(names: list[str], row: np.ndarray) -> str:
    if not row[names.index("news_known")] > 0:
        return NEWS_UNKNOWN
    return NEWS_NEAR if min(row[names.index("news_next_h")], row[names.index("news_prev_h")]) * 24 <= 2 else NEWS_FAR


def _keys_at(names: list[str], row: np.ndarray, t: float) -> dict[str, str]:
    """The conditions of one moment, under the names the tables use."""
    return {"session": sessions.key(t), "hour": f"{int(t % 86400 // 3600):02d}", "weekday": _weekday(t), "news": _news_key(names, row)}


def _finished(ds: memory.Dataset) -> np.ndarray:
    """The rows whose outcome was known before the newest row was decided."""
    hold_s = ds.hold * memory.TIMEFRAMES[ds.timeframe]
    return np.flatnonzero(ds.labelled & (ds.times + hold_s <= ds.times[-1]))


def condition_tables(ds: memory.Dataset) -> dict[str, dict[str, dict[str, Any]]]:
    """How the reference buy and sell went under every session, hour, weekday and news condition of the memory."""
    rows = _finished(ds)
    groups: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    for i in rows:
        for table, name in _keys_at(ds.names, ds.x[i], float(ds.times[i])).items():
            groups[table][name].append(int(i))
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for table, found in groups.items():
        out[table] = {}
        for name, members in found.items():
            cls, res = ds.cls[members], ds.result[members]
            out[table][name] = {"rows": len(members)} | {
                f"{side}_{what}": value for side, p in (("buy", BUY), ("sell", SELL))
                for what, value in (("tp", round(float((cls[:, p] == TP).mean()), 3)), ("avg_r", round(float(res[:, p].mean()) / PLANS[p][1], 3)))}
    return out


def conditions_now(ds: memory.Dataset, tables: dict[str, dict[str, dict[str, Any]]], min_rows: int = 8) -> dict[str, Any]:
    """The tables' rows that describe this moment. A condition seen fewer than ``min_rows`` times is only counted."""
    out: dict[str, Any] = {"reference_plan": f"SL{memory.REFERENCE[0]:g}/TP{memory.REFERENCE[1]:g} ATR, results in R"}
    for table, name in _keys_at(ds.names, ds.x[-1], float(ds.times[-1])).items():
        row = tables.get(table, {}).get(name, {"rows": 0})
        out[table] = {"key": name, **(row if row["rows"] >= min_rows else {"rows": row["rows"]})}
    return out


def _scaled(ds: memory.Dataset, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The finished rows and the newest row as distances from the mean in standard deviations, and which columns count."""
    with np.errstate(invalid="ignore"):
        mean = np.nan_to_num(np.nanmean(ds.x[rows], axis=0))
        std = np.nan_to_num(np.nanstd(ds.x[rows], axis=0))
    masked, _ = coverage_mask(ds.names, ds.x[rows], ds.times[rows])
    used = ~masked & (std > 1e-9)
    past = np.clip(np.nan_to_num((ds.x[rows][:, used] - mean[used]) / std[used]), -5, 5)
    now = np.clip(np.nan_to_num((ds.x[-1, used] - mean[used]) / std[used]), -5, 5)
    return past, now, np.flatnonzero(used)


def look_back(ds: memory.Dataset) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The past moments most like now with what the reference buy and sell did after them, and the measurements that stand
    out now. Every measurement counts the same; the nearest moments weigh most in ``weighted_*``."""
    rows = _finished(ds)
    if len(rows) < MIN_ROWS:
        return {}, []
    past, now, used = _scaled(ds, rows)
    distance = np.sqrt(((past - now) ** 2).mean(axis=1))
    near = np.argsort(distance)[:NEIGHBOURS]
    times, t_now = ds.times[rows][near], float(ds.times[-1])
    kernel = np.exp(-0.5 * (distance[near] / max(float(np.median(distance[near])), 1e-6)) ** 2)
    kernel /= kernel.sum()
    same = np.array([sessions.key(float(t)) == sessions.key(t_now) for t in times])
    plans = []
    for side, p in (("buy", BUY), ("sell", SELL)):
        cls, r = ds.cls[rows][near, p], ds.result[rows][near, p] / PLANS[p][1]
        item = {"name": f"{side} SL{PLANS[p][1]:g}/TP{PLANS[p][2]:g}", "target": int((cls == TP).sum()), "stop": int((cls == SL).sum()),
                "neither": int((cls == TIMEOUT).sum()), "avg_r": round(float(r.mean()), 3),
                "weighted_p_target": round(float((kernel * (cls == TP)).sum()), 3), "weighted_avg_r": round(float((kernel * r).sum()), 3)}
        if same.any():
            item |= {"same_session_target": int((cls[same] == TP).sum()), "same_session_stop": int((cls[same] == SL).sum())}
        plans.append(item)
    similar = {"count": len(near), "distance": round(float(distance[near].mean()), 3), "same_session": int(same.sum()), "plans": plans}
    drivers = [{"name": ds.names[used[i]], "z": round(float(now[i]), 2), "value": round(float(np.nan_to_num(ds.x[-1, used[i]])), 3)}
               for i in np.argsort(-np.abs(now))[:6]]
    return similar, drivers


# ── the Rust model's part ────────────────────────────────────────────────────
def _plan(plan: dict[str, Any] | None) -> dict[str, Any] | None:
    """One of the model's plans as the seats read it. ``p_target`` is its chance to end in profit; ``p_stop`` the rest."""
    if not plan:
        return None
    p = plan.get("p_win")
    return {k: plan.get(k) for k in ("plan", "name", "side", "stop_atr", "target_atr", "ev_atr", "edge_atr", "disagreement")} | {
        "p_target": round(float(p), 3) if p is not None else None, "p_stop": round(1.0 - float(p), 3) if p is not None else None}


def exam_of(status: dict[str, Any], report: dict[str, Any]) -> dict[str, Any]:
    """The model's exam on the newest weeks it never saw, and whether it earned trust."""
    exam = report.get("exam") or {}
    stats = exam.get("stats") or {}
    return {"passed": bool(status.get("trusted")), "verdict": status.get("why") or "belum diuji", "trades": stats.get("trades"),
            "win_rate": stats.get("win_rate"), "avg_r": stats.get("avg_r"), "sum_r": stats.get("sum_r"), "t_stat": stats.get("t_stat"),
            "always_buy_sum_r": exam.get("always_buy_sum_r"), "always_sell_sum_r": exam.get("always_sell_sum_r")}


class Market:
    """The memory of one symbol and timeframe, and the view of its newest bar."""

    def __init__(self, symbol: str, timeframe: str, folder: Path | None = None) -> None:
        if timeframe not in memory.TIMEFRAMES:
            raise ValueError(f"timeframe: {', '.join(memory.TIMEFRAMES)}")
        self.symbol, self.timeframe = symbol, timeframe
        self.folder = folder or memory.FOLDER
        self._key: tuple[Any, ...] | None = None
        self._spread = 0.0
        self._rebuild_lock = threading.Lock()
        self._dataset: memory.Dataset | None = None
        self._counted: tuple[tuple[Any, ...], dict[str, Any]] | None = None

    def dataset(self, backend: Any = None, *, now: float | None = None, spread: float | None = None,
                base: list[dict[str, float]] | None = None, stale_ok: bool = False) -> memory.Dataset:
        """The memory as of now, rebuilt only when a bar of this timeframe closed, news or live context changed, or the
        spread moved a lot. With ``stale_ok`` a rebuild that is due runs in the background and the last memory answers
        meanwhile (a long history takes seconds to build, and the page must not wait for it). ``now`` is on the bars' clock
        (``memory.bar_now``): the wall clock is hours behind the server time the bars are stamped with."""
        now = memory.bar_now(backend, self.symbol) if now is None else now
        explicit = base is not None
        base = base if base is not None else memory.history_m5(self.symbol, backend)
        if spread is None:
            spread = 0.0
            with contextlib.suppress(Exception):
                tick = backend.tick(self.symbol) if backend is not None else None
                spread = max(0.0, float(tick["ask"]) - float(tick["bid"])) if tick else 0.0
            if spread <= 0.0 and self._dataset is not None:
                # no live price (the market is shut): the spread the memory was built with stands in, so a caller without
                # one does not rebuild the whole memory at zero cost and the next caller back again at the real one
                spread = self._spread
        archive = market_news.load_calendar_archive()
        context = memory.load_context(self.symbol, self.timeframe, self.folder)
        seconds = memory.TIMEFRAMES[self.timeframe]
        horizon = min(now, base[-1]["t"] + memory.BASE_SECONDS) if base else now
        key = (int(memory.bar_start(horizon, seconds)), len(base) if explicit else 0, len(archive["events"]), len(context))
        if self._dataset is not None and key == self._key and abs(spread - self._spread) <= 0.5 * max(self._spread, 1e-9):
            return self._dataset
        if stale_ok and self._dataset is not None:
            self._rebuild_in_background(base, now, spread, archive, context, key)
            return self._dataset
        return self._build_now(base, now, spread, archive, context, key)

    def _build_now(self, base: list[dict[str, float]], now: float, spread: float, archive: dict[str, Any],
                   context: dict[int, dict[str, float]], key: tuple[Any, ...]) -> memory.Dataset:
        built = memory.build(self.symbol, self.timeframe, base, now=now, spread=spread, archive=archive,
                             currencies=market_news.currencies_of(self.symbol), context=context)
        self._dataset, self._spread, self._key = built, spread, key
        return built

    def _rebuild_in_background(self, base: list[dict[str, float]], now: float, spread: float, archive: dict[str, Any],
                               context: dict[int, dict[str, float]], key: tuple[Any, ...]) -> None:
        if not self._rebuild_lock.acquire(blocking=False):
            return

        def work() -> None:
            try:
                self._build_now(base, now, spread, archive, context, key)
            except Exception as exc:  # noqa: BLE001 - the last memory keeps answering; the next call tries again
                logger.warning(f"[market] {self.symbol} {self.timeframe}: memory rebuild failed: {exc}")
            finally:
                self._rebuild_lock.release()

        threading.Thread(target=work, name=f"market-{self.symbol}-{self.timeframe}", daemon=True).start()

    def _count(self, ds: memory.Dataset) -> dict[str, Any]:
        """What the memory says about this moment, counted once per bar."""
        stamp = (float(ds.times[-1]), ds.rows, ds.spread)
        if self._counted is None or self._counted[0] != stamp:
            similar, drivers = look_back(ds)
            self._counted = (stamp, {"similar": similar, "drivers": drivers, "conditions_now": conditions_now(ds, condition_tables(ds)),
                                     "regime_now": regime.snapshot(ds.names, ds.x[-1])})
        return self._counted[1]

    def analyse(self, backend: Any = None, *, now: float | None = None, base: list[dict[str, float]] | None = None,
                spread: float | None = None, fresh: bool = True) -> dict[str, Any]:
        """The view of the bar that just closed. ``now`` is on the bars' clock."""
        # imported late: the learner reads this module's memory
        from addons.trading.quant import rust_trader

        ds = self.dataset(backend, now=now, spread=spread, base=base, stale_ok=not fresh)
        if not ds.rows:
            return {"ok": False, "reason": "memori belum cukup panjang"}
        atr = float(ds.atr[-1])
        if not (math.isfinite(atr) and atr > 0):
            return {"ok": False, "reason": "ATR bar terakhir tidak bisa dihitung"}
        try:
            said = rust_trader.analyse(self.symbol, self.timeframe, backend, now=now, spread=spread, fresh=fresh, dataset=ds)
        except Exception as exc:  # noqa: BLE001 - the history still answers, and the view says why the model did not
            logger.warning(f"[market] {self.symbol} {self.timeframe}: Rust: {type(exc).__name__}: {exc}")
            said = {"ok": False, "reason": f"{type(exc).__name__}: {exc}"[:200]}
        ok = bool(said.get("ok"))
        best = _plan(said.get("best")) if ok else None
        by_side = {side: _plan(said.get(f"best_{side}")) if ok else None for side in ("buy", "sell")}
        return {"ok": True, "symbol": self.symbol, "timeframe": self.timeframe, "decided_at": float(ds.times[-1]),
                "close": float(ds.close[-1]), "atr": atr, "spread": ds.spread, "hold_bars": ds.hold, "rows": int(ds.labelled.sum()),
                "model_ok": ok, "model_reason": "" if ok else str(said.get("reason") or ""),
                "plans": [_plan(p) for p in said.get("plans") or []] if ok else [], "best": best,
                "best_buy": by_side["buy"], "best_sell": by_side["sell"], "take": bool(said.get("take")) if ok else False,
                "threshold_atr": said.get("threshold_atr"),
                "exam": exam_of(*rust_trader.papers(self.symbol, self.timeframe)) if ok else {}, **self._count(ds)}


_markets: dict[tuple[str, str, str], Market] = {}
_markets_lock = threading.Lock()


def get_market(symbol: str, timeframe: str, folder: Path | None = None) -> Market:
    """The one ``Market`` of a symbol and timeframe, shared by the council, the learner and the page."""
    key = (symbol, timeframe, str(folder or memory.FOLDER))
    with _markets_lock:
        found = _markets.pop(key, None) or Market(symbol, timeframe, folder)
        _markets[key] = found                   # the newest use last, so the one unused longest is dropped
        while len(_markets) > MARKETS_MAX:
            del _markets[next(iter(_markets))]
        return found


def compact(view: dict[str, Any]) -> dict[str, Any]:
    """The view in fewer tokens, for the seats. ``model`` is False while there is no Rust model to read."""
    if not view.get("ok"):
        return {"ok": False, "reason": view.get("reason", "")}
    keys = ("plan", "name", "p_target", "ev_atr", "edge_atr", "disagreement")

    def pick(plan: dict[str, Any] | None) -> dict[str, Any] | None:
        return {k: round(v, 3) if isinstance(v := plan.get(k), float) else v for k in keys} if plan else None

    similar = view.get("similar") or {}
    return {"ok": True, "model": bool(view.get("model_ok", bool(view.get("plans")))), "timeframe": view.get("timeframe"),
            "exam": view.get("exam") or {}, "model_would_trade": view.get("take"), "entry_threshold_atr": view.get("threshold_atr"),
            "plans_ranked": [pick(p) for p in view.get("plans") or []], "best_buy": pick(view.get("best_buy")),
            "best_sell": pick(view.get("best_sell")), "similar_past": similar.get("plans", []), "similar_count": similar.get("count"),
            "conditions_now": view.get("conditions_now") or {}, "regime_now": view.get("regime_now") or {},
            "unusual_now": (view.get("drivers") or [])[:6]}


__all__ = ["GROUPS", "Market", "compact", "conditions_now", "condition_tables", "coverage_mask", "exam_of", "get_market", "group_mask",
           "look_back"]
