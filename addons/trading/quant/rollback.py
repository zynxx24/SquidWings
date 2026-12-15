"""Rollback trials: roll the data back to a date, train only on what was known then, trade the weeks after it, and keep the
weights only when that trading made money.

A trial is a rehearsal of what a retraining would have done. For a chosen date the networks are trained on the rows
whose outcomes were finished before it (a gap of one hold keeps the future out), calibrated on the stretch just before
the date, and then trade the rows after it, one position at a time (``replay``), with the real results of each plan after
the spread. A trial that ends in profit (and took enough trades) saves its weights; a loss is thrown away. Several dates
tell whether the way the brain is trained pays in general, or only on the stretch it happened to be graded on.

Settings can be compared on the same dates (``specs``): the tournament's champion against the classic defaults, so a
change is kept only when it did better on identical rolled-back weeks. The rows after ``until`` (the exam) are never
shown to a trial, so the exam stays an honest last check of everything chosen here.

Saved weights live in ``addons/trading/data/weights/<symbol>-<timeframe>/`` (``TRADING_WEIGHTS_DIR`` moves them); the
best few are kept, older or incompatible ones are deleted. They are loaded again as voters of the ensemble.

    .venv/bin/python -m addons.trading.quant.rollback run --symbol XAUUSD --timeframe M15 [--from 2026-06-01] [--k 6]
    .venv/bin/python -m addons.trading.quant.rollback saved --symbol XAUUSD --timeframe M15
"""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import shutil
import tempfile
import time
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import neural, replay, tournament

WEIGHTS = Path(os.getenv("TRADING_WEIGHTS_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "weights")
KEEP_WEIGHTS = 8                 # saved weights kept per symbol and timeframe, the most profitable
MAX_AGE_DAYS = 90.0
MIN_TRADES = 8                   # a trial with fewer trades proves nothing
MIN_TRAIN_ROWS = 600
FIRST_SHARE = 0.4                # the earliest date leaves at least this share of the rows to train on
WINDOW_SHARE = 0.06              # a trial trades this share of the rows (about three weeks of M15 in the store)
DEFAULT_K = 6
TRIAL_EPOCHS = 40
TRIAL_MEMBERS = 2
TRIAL_PATIENCE = 8
PASS_SHARE = 0.5                 # settings pass when at least this share of the dates ended in profit ...
PREFER_Z = 1.0                   # ... and the other settings must win by this many standard errors to replace them


def enabled() -> bool:
    return os.getenv("TRADING_ROLLBACK", "on").strip().lower() not in ("off", "0", "false", "no")


# ── dates ────────────────────────────────────────────────────────────────────
def feasible(start: int, hold: int, window: int, until: int) -> bool:
    """A date works when enough rows are left to train on (after the validation stretch and two gaps of one hold) and its
    window, with the look-ahead of its results, ends before ``until``."""
    return start - 2 * hold - max(150, int(0.15 * start)) >= MIN_TRAIN_ROWS and start + window + hold <= until


def trial_starts(rows: int, hold: int, until: int, k: int = DEFAULT_K, window: int | None = None,
                 first_share: float = FIRST_SHARE) -> list[int]:
    """Row numbers where the trading of each trial starts: ``k`` windows spread over the rows, none touching the rows after
    ``until`` (their results look ``hold`` rows ahead), the earliest leaving ``first_share`` of the rows to train on."""
    window = window or max(40, int(rows * WINDOW_SHARE))
    last = until - hold - window
    first = max(int(rows * first_share), MIN_TRAIN_ROWS)
    if last < first or k < 1:
        return []
    spread = [last] if k == 1 else [int(round(first + (last - first) * i / (k - 1))) for i in range(k)]
    return [s for s in sorted(set(spread)) if feasible(s, hold, window, until)]


def row_at(times: np.ndarray, moment: float) -> int:
    """The first row decided at or after ``moment`` (seconds)."""
    return int(np.searchsorted(times, moment, side="left"))


def parse_moment(text: str | float) -> float:
    """Seconds for a date such as ``2026-06-01`` or ``2026-06-01 14:00`` (taken as the chart's clock), or a number."""
    if isinstance(text, (int, float)):
        return float(text)
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        with contextlib.suppress(ValueError):
            return dt.datetime.strptime(text.strip(), fmt).replace(tzinfo=dt.UTC).timestamp()
    raise ValueError(f"tanggal tidak dikenal: {text!r} (pakai 2026-06-01 atau 2026-06-01 14:00)")


# ── one trial, in a worker ───────────────────────────────────────────────────
def run_trial(job: dict[str, Any]) -> dict[str, Any]:
    """Train on what was known before ``start``, then trade rows ``start`` to ``end`` one position at a time."""
    d = tournament._loaded(job["data"])
    spec = job["spec"]
    hold, start, end = int(job["hold"]), int(job["start"]), int(job["end"])
    began = time.perf_counter()
    n_val = max(150, int(0.15 * start))
    val_lo, val_hi = start - hold - n_val, start - hold
    train_hi = val_lo - hold
    x, y, res, times = d["x"], d["y"], d["res"], d["times"]
    if train_hi < MIN_TRAIN_ROWS or end > len(x):
        return {"error": f"terlalu sedikit baris sebelum tanggal ini ({train_hi})"}
    mask = np.asarray(job["mask"], dtype=bool)
    weights = neural.recency_weights(train_hi) if spec["recency"] else np.ones(train_hi)
    wave = neural.prepare(x[:train_hi], y[:train_hi], res[:train_hi], names=[str(n) for n in d["names"]], mask=mask, weights=weights)
    z, zv = wave.standardise(x[:train_hi]), wave.standardise(x[val_lo:val_hi])
    for m in range(int(job["members"])):
        wave.nets.append(neural.train_net(z, y[:train_hi], zv, y[val_lo:val_hi], seed=int(spec["seed"]) + 97 * m,
                                          epochs=int(job["epochs"]), weights=weights, budget_s=float(job["budget_s"]),
                                          hidden=tuple(spec["hidden"]), lr=float(spec["lr"]), dropout=float(spec["dropout"]),
                                          decay=float(spec["decay"]), batch=int(spec["batch"]), patience=TRIAL_PATIENCE))
    neural.finish(wave, x[val_lo:val_hi], y[val_lo:val_hi], res[val_lo:val_hi])
    choice, edge = neural.edges(wave, x[start:end])
    stats = replay.run_sequence(edge > wave.threshold, choice, res[start:end], hold)
    static_plan = int(res[:train_hi].mean(axis=0).argmax())            # the yardstick: always the plan that paid in training
    always = replay.run_sequence(np.ones(end - start, dtype=bool), np.full(end - start, static_plan), res[start:end], hold)
    stats.pop("rows", None)
    always.pop("rows", None)
    out: dict[str, Any] = {**stats, "start": start, "end": end, "from": float(times[start]), "to": float(times[end - 1]),
                           "train_rows": train_hi, "val_rows": n_val, "threshold": wave.threshold,
                           "threshold_profitable": bool(wave.threshold_profitable), "temperature": round(float(wave.temperature), 3),
                           "static_plan": neural.plan_name(static_plan), "static_sum_r": always["sum_r"],
                           "seconds": round(time.perf_counter() - began, 1)}
    out["profit"] = bool(stats["trades"] >= MIN_TRADES and stats["sum_r"] > 0)
    if out["profit"] and job.get("keep_weights"):
        out["arrays"] = neural.to_arrays(wave)
    return out


# ── the weight store ─────────────────────────────────────────────────────────
def names_hash(names: Sequence[str]) -> str:
    return hashlib.sha1("|".join(names).encode()).hexdigest()[:12]


def store_dir(symbol: str, timeframe: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in symbol)[:32]
    return WEIGHTS / f"{safe}-{timeframe}"


def save_weights(symbol: str, timeframe: str, arrays: dict[str, np.ndarray], meta: dict[str, Any]) -> str:
    folder = store_dir(symbol, timeframe)
    folder.mkdir(parents=True, exist_ok=True)
    ident = f"{int(meta['saved_at'])}-{meta['label']}-{meta['start']}"
    save: Any = np.savez_compressed        # numpy's stub reads **arrays as its allow_pickle flag
    save(folder / f"{ident}.npz", **arrays)
    (folder / f"{ident}.json").write_text(json.dumps({**meta, "id": ident}, ensure_ascii=False, default=float), encoding="utf-8")
    return ident


def saved_weights(symbol: str, timeframe: str, names: Sequence[str] | None = None) -> list[dict[str, Any]]:
    """What is kept, best first. With ``names`` only the weights that read the same measurements."""
    folder = store_dir(symbol, timeframe)
    out = []
    for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        with contextlib.suppress(OSError, ValueError):
            meta = json.loads(path.read_text(encoding="utf-8"))
            if (folder / f"{meta['id']}.npz").exists() and (names is None or meta.get("names_hash") == names_hash(names)):
                out.append(meta)
    return sorted(out, key=lambda m: -float(m.get("sum_r", 0)))


def load_wave(symbol: str, timeframe: str, ident: str) -> neural.Brainwave:
    folder = store_dir(symbol, timeframe)
    meta = json.loads((folder / f"{ident}.json").read_text(encoding="utf-8"))
    with np.load(folder / f"{ident}.npz") as data:
        return neural.from_arrays({k: data[k] for k in data.files}, list(meta["names"]), {})


def prune(symbol: str, timeframe: str, names: Sequence[str] | None = None, keep: int = KEEP_WEIGHTS) -> list[str]:
    """Delete saved weights that are too old, read other measurements than the current ones, or are not among the ``keep``
    most profitable. Returns what was deleted."""
    folder = store_dir(symbol, timeframe)
    metas = saved_weights(symbol, timeframe)
    good = {m["id"] for m in saved_weights(symbol, timeframe, names)} if names is not None else {m["id"] for m in metas}
    fresh = [m for m in metas if m["id"] in good and time.time() - float(m.get("saved_at", 0)) < MAX_AGE_DAYS * 86400]
    kept = {m["id"] for m in fresh[:keep]}
    gone = []
    for m in metas:
        if m["id"] not in kept:
            for suffix in (".json", ".npz"):
                (folder / f"{m['id']}{suffix}").unlink(missing_ok=True)
            gone.append(m["id"])
    return gone


# ── a set of trials ──────────────────────────────────────────────────────────
def summarise(trials: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [t for t in trials if "error" not in t]
    if not ok:
        return {"dates": 0, "profitable": 0, "share": 0.0, "total_r": 0.0, "trades": 0, "avg_r": 0.0, "worst_r": 0.0,
                "static_total_r": 0.0, "passed": False, "verdict": "tidak ada tanggal yang bisa diuji"}
    total, trades = sum(t["sum_r"] for t in ok), sum(t["trades"] for t in ok)
    wins = sum(1 for t in ok if t["profit"])
    share = wins / len(ok)
    passed = share >= PASS_SHARE and total > 0
    return {"dates": len(ok), "profitable": wins, "share": round(share, 3), "total_r": round(total, 3), "trades": trades,
            "avg_r": round(total / trades, 4) if trades else 0.0, "worst_r": round(min(t["sum_r"] for t in ok), 3),
            "static_total_r": round(sum(t["static_sum_r"] for t in ok), 3), "passed": passed,
            "verdict": (f"lolos: untung di {wins} dari {len(ok)} tanggal, total {total:+.1f} ATR" if passed else
                        f"belum lolos: untung di {wins} dari {len(ok)} tanggal, total {total:+.1f} ATR")}


def prefer(by_label: dict[str, list[dict[str, Any]]], default: str = "juara") -> str:
    """The settings that did better on the same dates: another label replaces ``default`` only when its paired
    advantage over the dates is at least ``PREFER_Z`` standard errors and its total is higher."""
    base = {t["start"]: t["sum_r"] for t in by_label.get(default, []) if "error" not in t}
    best, best_z = default, 0.0
    for label, trials in by_label.items():
        if label == default:
            continue
        other = {t["start"]: t["sum_r"] for t in trials if "error" not in t}
        common = sorted(base.keys() & other.keys())
        if len(common) < 3:
            continue
        diff = np.array([other[s] - base[s] for s in common])
        se = float(diff.std(ddof=1)) / math.sqrt(len(diff))
        z = float(diff.mean()) / se if se > 0 else (math.inf if diff.mean() > 0 else 0.0)
        if diff.sum() > 0 and z >= PREFER_Z and z > best_z:
            best, best_z = label, z
    return best


def run(x: np.ndarray, y: np.ndarray, res: np.ndarray, times: np.ndarray, *, names: list[str], mask: np.ndarray,
        specs: dict[str, tournament.Spec], hold: int, until: int, symbol: str = "", timeframe: str = "", k: int = DEFAULT_K,
        starts: Sequence[int] | None = None, window: int | None = None, members: int = TRIAL_MEMBERS,
        epochs: int = TRIAL_EPOCHS, workers: int | None = None, budget_s: float = 60.0, save: bool = True,
        default: str = "juara", masks: dict[str, np.ndarray] | None = None) -> dict[str, Any]:
    """Run every ``specs`` setting on the same rolled-back dates and report which dates paid.

    ``x``, ``y``, ``res``, ``times`` are the labelled rows in time order; rows from ``until`` on are never written to a
    worker. ``starts`` are chosen row numbers (else ``k`` dates spread over the rows). Profitable trials of the preferred
    settings are saved to the weight store when ``save``."""
    began = time.perf_counter()
    rows = until
    window = window or max(40, int(rows * WINDOW_SHARE))
    chosen = list(starts) if starts is not None else trial_starts(rows, hold, until, k, window)
    chosen = [s for s in chosen if feasible(s, hold, window, until)]
    if not chosen:
        return {"ok": False, "reason": f"terlalu sedikit baris ({rows}) untuk uji mundur: perlu sekitar {int(MIN_TRAIN_ROWS / FIRST_SHARE)}",
                "starts": [], "labels": {}, "trials": {}, "saved": []}
    folder = tempfile.mkdtemp(prefix="rollback-")
    try:
        data = tournament._write(folder, "rows", x=np.asarray(x[:until], dtype=np.float32), y=np.asarray(y[:until], dtype=np.int8),
                                 res=np.asarray(res[:until], dtype=np.float32), times=np.asarray(times[:until], dtype=float),
                                 names=np.array(names))
        jobs, owners = [], []
        for label, spec in specs.items():
            for s in chosen:
                jobs.append({"data": data, "spec": asdict(spec), "mask": (masks or {}).get(label, mask).tolist(), "hold": hold,
                             "start": s, "end": s + window, "members": members, "epochs": epochs, "budget_s": budget_s,
                             "keep_weights": save})
                owners.append(label)
        with tournament.Pool(workers) as pool:
            outs = pool.map(run_trial, jobs)
            notes = list(pool.notes)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    by_label: dict[str, list[dict[str, Any]]] = {label: [] for label in specs}
    for label, out in zip(owners, outs, strict=True):
        by_label[label].append(out)
    winner = prefer(by_label, default if default in specs else next(iter(specs)))
    saved: list[str] = []
    if save and symbol:
        for trial in by_label[winner]:
            arrays = trial.pop("arrays", None)
            if arrays is not None and "error" not in trial:
                meta = {"saved_at": time.time(), "label": winner, "symbol": symbol, "timeframe": timeframe,
                        "start": trial["start"], "from": trial["from"], "to": trial["to"], "trades": trial["trades"],
                        "sum_r": trial["sum_r"], "avg_r": trial["avg_r"], "win_rate": trial["win_rate"], "t_stat": trial["t_stat"],
                        "train_rows": trial["train_rows"], "names": names, "names_hash": names_hash(names),
                        "spec": asdict(specs[winner]), "static_sum_r": trial["static_sum_r"]}
                saved.append(save_weights(symbol, timeframe, arrays, meta))
        prune(symbol, timeframe, names)
    for trials in by_label.values():
        for trial in trials:
            trial.pop("arrays", None)
    labels = {label: summarise(trials) for label, trials in by_label.items()}
    return {"ok": True, "starts": chosen, "window": window, "chosen": winner, "labels": labels, "trials": by_label, "saved": saved,
            "notes": notes, "seconds": round(time.perf_counter() - began, 1), "until": until, "hold": hold,
            "verdict": labels[winner]["verdict"]}


def evaluate(ds: Any, mask: np.ndarray, specs: dict[str, tournament.Spec], *, until_row: int | None = None, symbol: str = "",
             timeframe: str = "", **options: Any) -> dict[str, Any]:
    """``run`` over a ``memory.Dataset``: its labelled rows, up to ``until_row`` (default all of them)."""
    rows = np.flatnonzero(ds.labelled)
    return run(ds.x[rows], ds.cls[rows].astype(int), ds.result[rows], ds.times[rows], names=ds.names, mask=mask, specs=specs,
               hold=ds.hold, until=len(rows) if until_row is None else until_row, symbol=symbol or ds.symbol,
               timeframe=timeframe or ds.timeframe, **options)


def main() -> None:
    from addons.trading.quant import brain as brain_mod

    ap = argparse.ArgumentParser(prog="rollback", description="Uji mundur: latih sebelum tanggal, trading sesudahnya, simpan bobot yang untung")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--symbol", default="XAUUSD")
    r.add_argument("--timeframe", default="M15")
    r.add_argument("--k", type=int, default=DEFAULT_K)
    r.add_argument("--from", dest="start", default="", help="tanggal awal uji, mis. 2026-06-01 (kosong: tersebar otomatis)")
    r.add_argument("--workers", type=int, default=None)
    s = sub.add_parser("saved")
    s.add_argument("--symbol", default="XAUUSD")
    s.add_argument("--timeframe", default="M15")
    a = ap.parse_args()
    if a.cmd == "saved":
        print(json.dumps(saved_weights(a.symbol, a.timeframe), indent=1, ensure_ascii=False, default=float))
        return
    brain = brain_mod.get_brain(a.symbol, a.timeframe)
    ds = brain.dataset(None)
    rows = np.flatnonzero(ds.labelled)
    until = int(len(rows) * 0.85) - ds.hold                    # the exam rows stay unseen
    names = ds.names
    mask, _ = brain_mod.coverage_mask(names, ds.x[rows][:until], ds.times[rows][:until])
    variants = brain_mod.variant_masks(names, mask)
    base = neural.hidden_for(until)
    spec = tournament.Spec(0, 0, base, neural.LEARNING_RATE, neural.DROPOUT, neural.WEIGHT_DECAY, neural.BATCH, False, 7)
    starts = None
    if a.start:
        first = row_at(ds.times[rows], parse_moment(a.start))
        starts = trial_starts(until, ds.hold, until, a.k)
        starts = [s for s in starts if s >= first] or [first]
    report = evaluate(ds, variants[0][1], {"juara": spec}, until_row=until, symbol=a.symbol, timeframe=a.timeframe, k=a.k,
                      starts=starts, workers=a.workers)
    print(json.dumps(report, indent=1, ensure_ascii=False, default=float))


__all__ = ["run", "evaluate", "run_trial", "trial_starts", "feasible", "prefer", "summarise", "saved_weights", "load_wave", "prune", "enabled",
           "save_weights", "names_hash", "store_dir", "parse_moment", "row_at"]

if __name__ == "__main__":
    main()
