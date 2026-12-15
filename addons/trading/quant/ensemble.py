"""The ensemble: many voters, one answer, and weights that keep changing with what each voter has earned.

A *voter* gives a score in -1..1 for each bar (positive: price up over the next hold, negative: down, 0: no opinion):

* rule voters read one measurement of the memory (trend, momentum, MACD, RSI and stochastic read backwards, the day's
  open, the regime rule, the daily regime, seasonality, real yields, the dollar, the CFTC positioning);
* rollback voters are the weights ``rollback`` kept because they paid on rolled-back dates. A saved network never saw any row
  from its date on, so its calls on every later row are honest history, except the weeks it was picked for;
* live voters (the brain, the candle models) have only the calls they made while running, kept in the ledger.

Weights are not set by hand. The stack is a ridge logistic regression of "did price rise over the next hold" on the voters'
scores, fitted again on every call that has matured (``refresh``), each row weighted by how big the move was and how recent.
A voter whose weight is within one standard error of zero is muted; one that earned a negative weight reads backwards.
A voter with no history has no weight until it earns one. ``walk_forward`` rehearses all this on the past: at each step the
weights are fitted only on rows whose outcomes were known then, the next rows are called, and the calls are traded one position
at a time with the real results of the reference plan; it is compared with always buying, always selling and an equal vote.

The answer abstains when it has too few voters with a weight, when its probability is inside the neutral zone, or when its own
rehearsal lost money.
"""

from __future__ import annotations

import contextlib
import json
import math
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import memory, replay, rollback
from brain.utils.cache import cache
from brain.utils.logger import get_logger

LIVE_VOTERS = ("brain", "candle_boost", "candle_lm")
LAMBDA = 6.0                 # ridge on the voters' weights
BIAS_LAMBDA = 150.0          # ... and a much heavier one on the drift, so a falling market does not become "always sell"
WINDOW = 2500                # matured rows the weights are fitted on
HALF_LIFE = 1200.0           # rows: the weight of an old row halves after this many
MIN_FIT_ROWS = 300
MUTE_Z = 1.0                 # weight / standard error below this: the voter is muted
MARGIN = 0.04                # the probability must be this far from 0.5 to call a side
MIN_ACTIVE = 3               # voters with a weight and an opinion
REFRESH_EVERY = 48           # rows between two fits in the rehearsal
MIN_TRADES = 20
TRUST_T = 1.0                # the rehearsal's profit must be this many standard errors above zero to be trusted: luck passes "above zero"
STALE_S = 3600.0
logger = get_logger(__name__)
_scores = cache("trading-ensemble-scores", max_entries=24)
_lock = threading.Lock()


# ── rule voters ──────────────────────────────────────────────────────────────
def _col(ds: Any, name: str) -> np.ndarray | None:
    if name not in ds.names:
        return None
    return np.asarray(np.nan_to_num(ds.x[:, ds.names.index(name)], nan=0.0), dtype=float)


def _squash(a: np.ndarray, scale: float) -> np.ndarray:
    return np.tanh(a / scale)


RULES: tuple[tuple[str, str, Callable[[Any], np.ndarray | None]], ...] = (
    ("trend", "Tren EMA 9/21/50/200", lambda d: _combine(d, ("ema9_21", "ema21_slope", "ema50_200"), 1.5)),
    ("momentum", "Momentum 8 bar", lambda d: _scaled(d, "ret_8", 1.0)),
    ("momentum_slow", "Momentum 34 bar", lambda d: _scaled(d, "ret_34", 1.0)),
    ("macd", "MACD", lambda d: _scaled(d, "macd_hist", 0.6)),
    ("rsi_balik", "RSI dibaca terbalik", lambda d: _neg(_scaled(d, "rsi14", 0.4))),
    ("stoch_balik", "Stochastic dibaca terbalik", lambda d: _neg(_col(d, "stoch14"))),
    ("rentang20", "Posisi di rentang 20 bar", lambda d: _col(d, "place20")),
    ("buka_hari", "Jarak ke open hari ini", lambda d: _scaled(d, "day_open_dist", 3.0)),
    ("aturan_rezim", "Aturan kuant M5", lambda d: _diff(d, "rg_rule_buy", "rg_rule_sell")),
    ("arah_rezim", "Arah tren rezim", lambda d: _product(d, "rg_trend_dir", "rg_p_trend")),
    ("harian", "Rezim harian D1", lambda d: _diff(d, "dl_p_bull", "dl_p_bear")),
    ("musiman", "Musiman jam ini", lambda d: _scaled(d, "cy_seas_drift", 1.0)),
    ("imbal_riil", "Imbal riil 10 tahun naik = emas turun", lambda d: _neg(_scaled(d, "mc_ry10_d5", 0.15))),
    ("dolar", "Dolar (DXY) naik = emas turun", lambda d: _neg(_scaled(d, "mc_dxy_r5", 1.0))),
    ("posisi_cot", "Posisi dana besar (CFTC)", lambda d: _col(d, "mc_cot_net")),
)


def _scaled(d: Any, name: str, scale: float) -> np.ndarray | None:
    a = _col(d, name)
    return None if a is None else _squash(a, scale)


def _neg(a: np.ndarray | None) -> np.ndarray | None:
    return None if a is None else -a


def _diff(d: Any, a: str, b: str) -> np.ndarray | None:
    x, y = _col(d, a), _col(d, b)
    return None if x is None or y is None else np.clip(x - y, -1, 1)


def _product(d: Any, a: str, b: str) -> np.ndarray | None:
    x, y = _col(d, a), _col(d, b)
    return None if x is None or y is None else np.clip(x * y, -1, 1)


def _combine(d: Any, names: tuple[str, ...], scale: float) -> np.ndarray | None:
    parts = [a for a in (_col(d, n) for n in names) if a is not None]
    return _squash(np.asarray(sum(parts) / len(parts), dtype=float), scale) if parts else None


def rule_scores(ds: Any) -> dict[str, np.ndarray]:
    """Each rule voter's score on every row of the memory; voters whose measurements are not there are left out."""
    out: dict[str, np.ndarray] = {}
    for name, _label, fn in RULES:
        values = fn(ds)
        if values is not None and np.isfinite(values).all() and float(np.std(values)) > 1e-9:
            out[name] = np.clip(values, -1, 1)
    return out


def labels() -> dict[str, str]:
    return {name: label for name, label, _ in RULES} | {"brain": "Otak numpy", "candle_boost": "Model candle (Rust)",
                                                         "candle_lm": "Model GPT candle"}


# ── networks as voters ───────────────────────────────────────────────────────
def wave_score(wave: Any, x: np.ndarray, first: int = 0) -> np.ndarray:
    """A network's score for each row from ``first`` on (rows before it get 0): how much better its best buy plan is than its
    best sell plan, after the networks' disagreement is taken off, squashed to -1..1."""
    from addons.trading.quant import neural

    out = np.zeros(len(x))
    if first >= len(x):
        return out
    members = wave.proba_members(x[first:])
    edge = wave.ev(members.mean(axis=0)) - neural.CAUTION * wave.ev(members).std(axis=0)
    buy = np.array([p[0] > 0 for p in memory.PLANS])
    out[first:] = np.tanh((edge[:, buy].max(axis=1) - edge[:, ~buy].max(axis=1)) / 0.5)
    return out


def brain_score(view: dict[str, Any] | None) -> float | None:
    """The numpy brain's live score from ``Brain.analyse``: the same squash of its best buy and best sell edge."""
    if not view or not view.get("ok"):
        return None
    try:
        return float(np.tanh((float(view["best_buy"]["edge_atr"]) - float(view["best_sell"]["edge_atr"])) / 0.5))
    except (KeyError, TypeError, ValueError):
        return None


_waves = cache("trading-ensemble-waves", max_entries=16)


def _wave(symbol: str, timeframe: str, ident: str) -> Any:
    wave = _waves.get((symbol, timeframe, ident))
    if wave is None:
        try:
            wave = rollback.load_wave(symbol, timeframe, ident)
        except (OSError, ValueError, KeyError):
            return None
        _waves.set((symbol, timeframe, ident), wave)
    return wave


def _stamp(moment: Any) -> str:
    import datetime as dt

    try:
        return dt.datetime.fromtimestamp(float(moment), dt.UTC).strftime("%d %b %Y")
    except (TypeError, ValueError, OSError, OverflowError):
        return "?"


def candle_votes(candle: dict[str, Any] | None) -> dict[str, float]:
    """The candle model's live score (the Rust trees or the GPT, by its size): how far the 6th and 12th candle's chance of
    closing higher is from a coin toss, as -1..1. None of its guesses before now exist, so its weight is learnt from the ledger."""
    if not candle or not candle.get("ok"):
        return {}
    by = {c.get("candle"): c.get("p_up") for c in candle.get("candles") or []}
    chances = [float(by[k]) for k in (6, 12) if by.get(k) is not None]
    if not chances:
        return {}
    name = "candle_boost" if candle.get("size") == "boost" else "candle_lm"
    return {name: max(-1.0, min(1.0, 2.0 * (sum(chances) / len(chances) - 0.5)))}


def rollback_scores(ds: Any, symbol: str, timeframe: str) -> tuple[dict[str, np.ndarray], list[dict[str, Any]]]:
    """Each kept rollback network as a voter. It never saw a row from its date on, so its scores there are honest history,
    except the weeks it was picked for, which are zeroed so a choice made on them cannot teach the stack."""
    out: dict[str, np.ndarray] = {}
    infos: list[dict[str, Any]] = []
    for meta in rollback.saved_weights(symbol, timeframe, ds.names):
        name = f"rb_{meta['id']}"
        key = (symbol, timeframe, meta["id"], len(ds.times), float(ds.times[-1]) if len(ds.times) else 0.0)
        got = _scores.get(key)
        if got is None:
            wave = _wave(symbol, timeframe, meta["id"])
            if wave is None:
                continue
            begin = int(np.searchsorted(ds.times, float(meta.get("from", 0.0)), side="left"))
            got = wave_score(wave, ds.x, begin)
            window_end = int(np.searchsorted(ds.times, float(meta.get("to", 0.0)), side="right")) + ds.hold
            got[begin:min(window_end, len(got) - 1)] = 0.0
            _scores.set(key, got)
        out[name] = got
        infos.append({"name": name, "id": meta["id"], "label": f"Bobot uji mundur {_stamp(meta.get('from'))}",
                      "sum_r": meta.get("sum_r"), "from": meta.get("from"), "to": meta.get("to")})
    return out, infos


def rollback_last(ds: Any, symbol: str, timeframe: str) -> dict[str, float]:
    """The kept rollback networks' scores on the newest row only: all the live view needs."""
    out: dict[str, float] = {}
    for meta in rollback.saved_weights(symbol, timeframe, ds.names):
        wave = _wave(symbol, timeframe, meta["id"])
        if wave is not None and len(ds.times):
            out[f"rb_{meta['id']}"] = float(wave_score(wave, ds.x[-1:], 0)[-1])
    return out


# ── the ledger of live calls ─────────────────────────────────────────────────
def ledger_path(symbol: str, timeframe: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in symbol)[:32]
    return memory.FOLDER / "ensemble" / f"ledger-{safe}-{timeframe}.jsonl"


def _tail(path: Path, size: int = 4000) -> str:
    """The last ``size`` bytes of a file: the ledger grows by a line per bar, so it is never read whole just to look at its end."""
    with path.open("rb") as fh:
        fh.seek(0, 2)
        fh.seek(max(0, fh.tell() - size))
        return fh.read().decode("utf-8", "replace")


def record(symbol: str, timeframe: str, when: float, scores: dict[str, float], p_up: float | None, side: str | None) -> bool:
    """Keep one live call (once per bar) so the live voters have a history the weights can be fitted on."""
    path = ledger_path(symbol, timeframe)
    with _lock:
        with contextlib.suppress(OSError):
            if path.exists() and f'"t": {int(when)},' in _tail(path):
                return False
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"t": int(when), "scores": {k: round(v, 4) for k, v in scores.items()},
                                 "p_up": None if p_up is None else round(p_up, 4), "side": side}) + "\n")
    return True


def ledger_scores(symbol: str, timeframe: str, times: np.ndarray) -> dict[str, np.ndarray]:
    """The live voters' recorded scores, placed on the rows they were made for (0 where nothing was recorded)."""
    path = ledger_path(symbol, timeframe)
    if not path.exists():
        return {}
    where = {int(t): i for i, t in enumerate(times)}
    out: dict[str, np.ndarray] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        with contextlib.suppress(ValueError, KeyError):
            row = json.loads(line)
            i = where.get(int(row["t"]))
            if i is not None:
                for name, value in row["scores"].items():
                    if name in LIVE_VOTERS:
                        out.setdefault(name, np.zeros(len(times)))[i] = float(value)
    return out


# ── the stack ────────────────────────────────────────────────────────────────
def fit_logistic(S: np.ndarray, up: np.ndarray, w: np.ndarray, lam: float = LAMBDA, bias_lam: float = BIAS_LAMBDA,
                 iters: int = 14) -> tuple[np.ndarray, float, np.ndarray]:
    """Weights, drift and standard errors of a ridge logistic regression (Newton steps), rows weighted by ``w``."""
    n, k = S.shape
    X = np.hstack([S, np.ones((n, 1))])
    w = w / max(float(w.mean()), 1e-12)
    pen = np.full(k + 1, lam)
    pen[-1] = bias_lam
    beta = np.zeros(k + 1)
    hess = np.eye(k + 1)
    for _ in range(iters):
        p = 1.0 / (1.0 + np.exp(-np.clip(X @ beta, -30, 30)))
        grad = X.T @ (w * (p - up)) + pen * beta
        hess = (X * (w * p * (1 - p))[:, None]).T @ X + np.diag(pen) + 1e-9 * np.eye(k + 1)
        step = np.linalg.solve(hess, grad)
        beta -= step
        if float(np.abs(step).max()) < 1e-7:
            break
    se = np.sqrt(np.maximum(np.diag(np.linalg.inv(hess)), 0.0))
    return beta[:-1], float(beta[-1]), se[:-1]


def fit_rows(S: np.ndarray, ret: np.ndarray, last: int, window: int = WINDOW, half_life: float = HALF_LIFE
             ) -> dict[str, Any] | None:
    """Weights fitted on the rows up to ``last`` (exclusive) whose move is known, newest ``window`` of them."""
    lo = max(0, last - window)
    r = ret[lo:last]
    keep = np.isfinite(r)
    if int(keep.sum()) < MIN_FIT_ROWS:
        return None
    Sx = S[lo:last][keep]
    age = (last - 1 - np.arange(lo, last))[keep]
    w = np.clip(np.abs(r[keep]), 0.05, 2.0) * 0.5 ** (age / half_life)
    beta, bias, se = fit_logistic(Sx, (r[keep] > 0).astype(float), w)
    z = np.abs(beta) / np.maximum(se, 1e-9)
    live = (z >= MUTE_Z) & (np.abs(Sx).sum(axis=0) > 0)
    return {"beta": np.where(live, beta, 0.0), "raw": beta, "bias": bias, "se": se, "z": z, "muted": ~live, "rows": int(keep.sum())}


def probability(S: np.ndarray, fit: dict[str, Any]) -> np.ndarray:
    return np.asarray(1.0 / (1.0 + np.exp(-np.clip(S @ fit["beta"] + fit["bias"], -30, 30))), dtype=float)


def walk_forward(S: np.ndarray, ret: np.ndarray, hold: int, first: int | None = None, refit_every: int = REFRESH_EVERY
                 ) -> np.ndarray:
    """P(up) for each row from weights fitted only on rows whose move was known at that row: the rehearsal."""
    n = len(S)
    p = np.full(n, np.nan)
    start = max(MIN_FIT_ROWS + hold, first or 0)
    for i in range(start, n, refit_every):
        fit = fit_rows(S, ret, i - hold)
        if fit is not None:
            end = min(n, i + refit_every)
            p[i:end] = probability(S[i:end], fit)
    return p


def trade(p: np.ndarray, res: np.ndarray, hold: int, margin: float = MARGIN) -> dict[str, Any]:
    """Trade the calls one position at a time with the reference plan of each side."""
    buy, sell = (memory.PLANS.index((side, *memory.REFERENCE)) for side in (1, -1))
    take = np.isfinite(p) & (np.abs(p - 0.5) > margin)
    plan = np.where(p > 0.5, buy, sell)
    out = replay.run_sequence(take, plan, res, hold)
    out.pop("rows", None)
    return out


def rehearse(S: np.ndarray, names: list[str], ret: np.ndarray, res: np.ndarray, hold: int, rows: int | None = None
             ) -> dict[str, Any]:
    """Walk-forward the stack over the past and trade it, against always buying, always selling and an equal vote."""
    p = walk_forward(S, ret, hold)
    known = np.isfinite(p)
    if not known.any():
        return {"ok": False, "reason": "terlalu sedikit baris yang hasilnya sudah diketahui untuk menguji ensemble"}
    buy, sell = (memory.PLANS.index((side, *memory.REFERENCE)) for side in (1, -1))
    n = len(p)
    first = int(np.argmax(known))
    span = slice(first, n)
    vote = np.where(known, 0.5 + 0.5 * np.tanh(S.sum(axis=1) / max(1, S.shape[1]) * 3), np.nan)
    always_buy = replay.run_sequence(known, np.full(n, buy), res, hold)
    always_sell = replay.run_sequence(known, np.full(n, sell), res, hold)
    for d in (always_buy, always_sell):
        d.pop("rows", None)
    valid = known & np.isfinite(ret) & (np.abs(p - 0.5) > MARGIN)
    hit = float(((p[valid] > 0.5) == (ret[valid] > 0)).mean()) if valid.any() else None
    brier = float(np.mean((p[known & np.isfinite(ret)] - (ret[known & np.isfinite(ret)] > 0)) ** 2)) if (known & np.isfinite(ret)).any() else None
    ensemble = trade(p, res, hold)
    return {"ok": True, "rows": int(known.sum()), "from_row": first, "margin": MARGIN, "ensemble": ensemble,
            "equal_vote": trade(vote, res, hold, 0.08), "always_buy": always_buy, "always_sell": always_sell,
            "hit_rate": None if hit is None else round(hit, 3), "brier": None if brier is None else round(brier, 4),
            "voters": names, "trusted": bool(ensemble["trades"] >= MIN_TRADES and (ensemble["t_stat"] or 0.0) >= TRUST_T),
            "beats_static": bool(ensemble["avg_r"] > max(always_buy["avg_r"], always_sell["avg_r"])),
            "window": [int(span.start), int(span.stop)]}


# ── one symbol and timeframe ─────────────────────────────────────────────────
def state_path(symbol: str, timeframe: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in symbol)[:32]
    return memory.FOLDER / "ensemble" / f"weights-{safe}-{timeframe}.json"


def stack(ds: Any, symbol: str, timeframe: str) -> tuple[list[str], np.ndarray, list[dict[str, Any]]]:
    """Every voter's scores on every row of the memory: (names, rows x voters matrix, kept rollback weights)."""
    columns = rule_scores(ds)
    rb, infos = rollback_scores(ds, symbol, timeframe)
    columns.update(rb)
    for name, values in ledger_scores(symbol, timeframe, ds.times).items():
        columns[name] = values
    names = list(columns)
    return names, (np.column_stack([columns[n] for n in names]) if names else np.zeros((len(ds.times), 0))), infos


def refresh(ds: Any, symbol: str, timeframe: str) -> dict[str, Any]:
    """Fit the weights on every matured call and rehearse them on the past; keep the result for ``view``."""
    started = time.perf_counter()
    names, S, infos = stack(ds, symbol, timeframe)
    if not names:
        out = {"ok": False, "reason": "belum ada suara: memori tidak punya pengukuran untuk pemilih aturan"}
        _save_state(symbol, timeframe, out)
        return out
    ret = replay.forward_return(ds.close, ds.atr, ds.hold)
    last = len(ds.times)
    fit = fit_rows(S, ret, last - ds.hold)
    if fit is None:
        out = {"ok": False, "reason": f"baru {int(np.isfinite(ret).sum())} baris dengan hasil; ensemble butuh {MIN_FIT_ROWS}"}
        _save_state(symbol, timeframe, out)
        return out
    res = ds.result
    rehearsal = rehearse(S, names, ret, res, ds.hold)
    names_label = labels() | {i["name"]: i["label"] for i in infos}
    voters = [{"name": n, "label": names_label.get(n, n), "weight": round(float(fit["beta"][i]), 4), "raw": round(float(fit["raw"][i]), 4),
               "z": round(float(fit["z"][i]), 2), "muted": bool(fit["muted"][i])} for i, n in enumerate(names)]
    out = {"ok": True, "symbol": symbol, "timeframe": timeframe, "fitted_at": time.time(), "rows": fit["rows"], "bias": round(fit["bias"], 4),
           "voters": voters, "rollback_voters": infos, "labels": {i["name"]: i["label"] for i in infos}, "rehearsal": rehearsal, "hold": ds.hold,
           "last_time": float(ds.times[-1]) if last else 0.0, "names": names, "beta": [float(b) for b in fit["beta"]],
           "seconds": round(time.perf_counter() - started, 1)}
    _save_state(symbol, timeframe, out)
    return out


def _save_state(symbol: str, timeframe: str, state: dict[str, Any]) -> None:
    path = state_path(symbol, timeframe)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, default=float), encoding="utf-8")
    tmp.replace(path)


def load_state(symbol: str, timeframe: str) -> dict[str, Any] | None:
    with contextlib.suppress(OSError, ValueError):
        return dict(json.loads(state_path(symbol, timeframe).read_text(encoding="utf-8")))
    return None


def stale(state: dict[str, Any] | None, ds: Any | None = None) -> bool:
    if not state or not state.get("ok"):
        return True
    if time.time() - float(state.get("fitted_at", 0)) > STALE_S:
        return True
    return bool(ds is not None and len(ds.times) and float(ds.times[-1]) - float(state.get("last_time", 0)) > 6 * 3600)


def view(ds: Any, symbol: str, timeframe: str, *, brain_view: dict[str, Any] | None = None,
         extra: dict[str, float] | None = None, state: dict[str, Any] | None = None, keep: bool = True) -> dict[str, Any]:
    """The ensemble's answer for the last closed bar, voter by voter. Cheap: the weights come from the last ``refresh``."""
    state = state if state is not None else load_state(symbol, timeframe)
    base: dict[str, Any] = {"symbol": symbol, "timeframe": timeframe, "side": None, "p_up": None, "confidence": 0.0}
    if not state or not state.get("ok"):
        return {**base, "ok": False, "abstain": True, "reason": (state or {}).get("reason") or "bobot belum dihitung: jalankan Segarkan",
                "fitted_at": (state or {}).get("fitted_at")}
    if not len(ds.times):
        return {**base, "ok": False, "abstain": True, "reason": "memori kosong"}
    names, beta = state["names"], np.array(state["beta"])
    row = {n: float(v[-1]) for n, v in rule_scores(ds).items()}
    live = dict(extra or {})
    score = brain_score(brain_view)
    if score is not None:
        live.setdefault("brain", score)
    row.update(rollback_last(ds, symbol, timeframe))
    row.update({k: max(-1.0, min(1.0, float(v))) for k, v in live.items() if k in LIVE_VOTERS})
    s = np.array([row.get(n, 0.0) for n in names])
    logit = float(s @ beta + float(state["bias"]))
    p_up = 1.0 / (1.0 + math.exp(-max(-30.0, min(30.0, logit))))
    names_label = labels() | dict(state.get("labels") or {})
    contributions = [{"name": n, "label": names_label.get(n, n), "score": round(float(s[i]), 3), "weight": round(float(beta[i]), 3),
                      "push": round(float(s[i] * beta[i]), 3), "muted": bool(beta[i] == 0.0)} for i, n in enumerate(names)]
    active = sum(1 for c in contributions if c["weight"] != 0.0 and abs(c["score"]) > 0.05)
    rehearsal = state.get("rehearsal") or {}
    side = "buy" if p_up >= 0.5 + MARGIN else "sell" if p_up <= 0.5 - MARGIN else None
    reason = ""
    if active < MIN_ACTIVE:
        reason = f"hanya {active} suara aktif (butuh {MIN_ACTIVE})"
    elif side is None:
        reason = f"peluang naik {p_up:.0%} masih di zona netral"
    elif not rehearsal.get("trusted", False):
        reason = "uji mundur ensemble belum untung, jadi ia menahan diri"
    out = {**base, "ok": True, "p_up": round(p_up, 4), "side": None if reason else side, "raw_side": side,
           "confidence": round(abs(p_up - 0.5) * 2, 3), "abstain": bool(reason), "reason": reason, "active": active,
           "voters": sorted(contributions, key=lambda c: -abs(c["push"])), "fitted_at": state.get("fitted_at"),
           "rehearsal": {k: rehearsal.get(k) for k in ("ensemble", "always_buy", "always_sell", "equal_vote", "hit_rate", "brier",
                                                        "trusted", "beats_static", "rows")},
           "time": float(ds.times[-1]), "hold": ds.hold}
    if keep:
        record(symbol, timeframe, float(ds.times[-1]), {n: row[n] for n in row if n in LIVE_VOTERS}, p_up, out["side"])
    return out


def analyse(symbol: str, timeframe: str, backend: Any = None, *, brain_view: dict[str, Any] | None = None,
            extra: dict[str, float] | None = None, refresh_in_background: bool = True) -> dict[str, Any]:
    """The ensemble's answer now, from the last closed bar; when its weights are old they are refreshed in the background.
    The candle model's live score joins as a voter unless ``extra`` already gives one."""
    from addons.trading.quant import brain as brain_mod
    from addons.trading.quant import candle_view

    brain = brain_mod.get_brain(symbol, timeframe)
    ds = brain.dataset(backend, stale_ok=True)
    state = load_state(symbol, timeframe)
    if refresh_in_background and stale(state, ds):
        refresh_later(ds, symbol, timeframe)
    if brain_view is None and brain.ready:
        with contextlib.suppress(Exception):
            brain_view = brain.analyse(backend)
    votes: dict[str, float] = {}
    with contextlib.suppress(Exception):                    # a missing candle model is no vote, not an error
        votes = candle_votes(candle_view.view(symbol))
    return view(ds, symbol, timeframe, brain_view=brain_view, extra={**votes, **(extra or {})}, state=state)


_refreshing: set[tuple[str, str]] = set()


def is_refreshing(symbol: str, timeframe: str) -> bool:
    with _lock:
        return (symbol, timeframe) in _refreshing


def _spawn(symbol: str, timeframe: str, job: Callable[[], Any]) -> bool:
    """Run ``job`` in a background thread, once at a time per symbol and timeframe; False when one is already going."""
    key = (symbol, timeframe)
    with _lock:
        if key in _refreshing:
            return False
        _refreshing.add(key)

    def work() -> None:
        try:
            job()
        except Exception as exc:  # noqa: BLE001 - the last weights keep answering; the panel shows their age
            logger.warning(f"[ensemble] {symbol} {timeframe}: refresh failed: {exc}")
        finally:
            with _lock:
                _refreshing.discard(key)

    threading.Thread(target=work, name=f"ensemble-{symbol}-{timeframe}", daemon=True).start()
    return True


def refresh_later(ds: Any, symbol: str, timeframe: str) -> bool:
    """Fit the weights on a memory that is already built, in the background."""
    return _spawn(symbol, timeframe, lambda: refresh(ds, symbol, timeframe))


def refresh_in_background(symbol: str, timeframe: str, backend: Any = None) -> bool:
    """Build the memory and fit the weights in the background."""

    def job() -> None:
        from addons.trading.quant import brain as brain_mod

        refresh(brain_mod.get_brain(symbol, timeframe).dataset(backend, stale_ok=True), symbol, timeframe)

    return _spawn(symbol, timeframe, job)


__all__ = ["analyse", "refresh", "refresh_in_background", "is_refreshing", "candle_votes", "view", "walk_forward", "rehearse", "fit_logistic", "fit_rows", "rule_scores", "record",
           "ledger_scores", "load_state", "stale", "rollback_scores", "rollback_last", "stack", "labels", "wave_score", "brain_score", "RULES", "LIVE_VOTERS", "MARGIN"]
