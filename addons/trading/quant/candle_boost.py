"""The fast candle model: quantile gradient-boosted trees in Rust (rust/src/candle), trained in under a minute.

It forecasts what the GPT candle model (candle_lm.py) forecasts, the 10%, 50% and 90% guesses of the next 12 M5
candles' close, high and low in ATR, and sits the same exam on the same newest bars. Each of its 108 small models is
blended with the guess without a brain by a weight picked on held-out training bars, and that weight is 0 when the
trees did not win there in both halves; middle guesses only get trees for candles 1 to 3. So where the model cannot
tell, it says what no brain says instead of inventing a direction.

Training also scores the same recipe on the four months before the exam, each trained only on what came before it
(``walk_forward``), so the panel shows whether the gain holds month after month and not on one lucky stretch.

The GPT uses this model as its starting point (candle_lm ARCH 5): it learns corrections on top of these guesses.

    .venv/bin/python -m addons.trading.quant.candle_boost train          # sync the M5 store, train, exam, walk-forward
    .venv/bin/python -m addons.trading.quant.candle_boost status         # the exam and each walk-forward month
    .venv/bin/python -m addons.trading.quant.candle_boost forecast       # the next 12 candles from the newest bars

Files: ``addons/trading/data/candle_lm/<INSTRUMENT>-boost/`` (model.json, status.json, log.jsonl).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import m5store
from brain.utils.platform_compat import low_priority_kwargs

RUNS = Path(__file__).resolve().parents[1] / "data" / "candle_lm"
SIZE = "boost"
HORIZON = 12
WARMUP_BARS = 288 + 14 + 2        # candle_lm.WARMUP_BARS: bars before the first one with every feature
TAIL_BARS = WARMUP_BARS + 300     # what a forecast reads
FOLDS = 4
TRAIN_TIMEOUT_S = 1800


def run_dir(instrument: str) -> Path:
    return RUNS / f"{instrument}-{SIZE}"


def model_path(instrument: str) -> Path:
    return run_dir(instrument) / "model.json"


def _binary() -> Path:
    """The Rust program, rebuilt first when rust/src is newer (so a fresh checkout trains with the current code)."""
    from brain.utils import rust_worker

    rust_worker.build(wait=True)
    path = rust_worker.binary_path()
    if not path.exists():
        raise RuntimeError(f"program Rust belum dibangun ({rust_worker.last_error() or 'cargo tidak ada'}): "
                           "jalankan ./linux.sh setup")
    return path


# ── training ──────────────────────────────────────────────────────────────────
def train(symbol: str = "XAUUSD", folds: int = FOLDS, threads: int = 0, sync: bool = True) -> dict[str, Any]:
    """Sync the store, train in Rust at low priority, keep the model and its exam. Returns the summary."""
    instrument = m5store.instrument(symbol)
    report = m5store.sync(instrument) if sync else {}
    store = m5store.STORE / f"{instrument}.csv"
    if not store.exists():
        raise SystemExit(f"gudang M5 kosong: jalankan  python -m addons.trading.quant.m5store {instrument}")
    folder = run_dir(instrument)
    folder.mkdir(parents=True, exist_ok=True)
    started = time.time()
    print(f"[candle_boost] {instrument}: latih di Rust ({folds} periode walk-forward + ujian)"
          f"{', data ' + str(report.get('first')) + ' .. ' + str(report.get('last')) if report else ''}", flush=True)
    target = folder / "model.json"
    args = [str(_binary()), "candle", "fit", str(store), str(target), "--folds", str(folds), "--threads", str(threads)]
    done = subprocess.run(args, capture_output=True, text=True, timeout=TRAIN_TIMEOUT_S, check=False,
                          **low_priority_kwargs(19))
    if done.returncode != 0:
        raise RuntimeError(f"latih Rust gagal: {(done.stderr or done.stdout).strip()[:500]}")
    summary = json.loads(done.stdout)
    status = {**summary, "size": SIZE, "instrument": instrument, "running": False,
              "at": time.strftime("%Y-%m-%d %H:%M:%S"), "wall_seconds": round(time.time() - started, 2)}
    _write_json(folder / "status.json", status)
    with open(folder / "log.jsonl", "a", encoding="utf-8") as log:
        exam = summary.get("exam") or {}
        log.write(json.dumps({"at": status["at"], "bars": (summary.get("trained") or {}).get("bars"),
                              **{k: exam.get(k) for k in ("score", "band_score", "loss", "edge", "band_edge", "gain_avg_points")},
                              "walk_forward": [{k: w.get(k) for k in ("from", "to", "score", "band_score", "loss")}
                                               for w in summary.get("walk_forward") or []]}) + "\n")
    _print_summary(status)
    return status


def _write_json(path: Path, value: dict[str, Any]) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(value, indent=1, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def status(symbol: str = "XAUUSD") -> dict[str, Any]:
    folder = run_dir(m5store.instrument(symbol))
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {"running": False, "note": f"belum ada model di {folder}"}


def walk_forward_line(st: dict[str, Any]) -> str | None:
    """'pita lebih akurat di 5 dari 5 periode, ...': how the gain held over the walk-forward months."""
    periods = st.get("walk_forward") or []
    if not periods:
        return None
    band = sum(1 for p in periods if (p.get("band_score") or 9) < 1)
    loss = sum(1 for p in periods if (p.get("loss") or 9) < 1)
    never_worse = sum(1 for p in periods if all((g or 0) >= 0 for g in p.get("gain_points") or []))
    n = len(periods)
    return (f"walk-forward {n} periode ({periods[0].get('from', '')[:10]} .. {periods[-1].get('to', '')[:10]}): pita lebih akurat "
            f"di {band} dari {n}, error total lebih kecil di {loss} dari {n}, tidak ada candle yang lebih buruk di {never_worse} dari {n}")


def _print_summary(st: dict[str, Any]) -> None:
    exam = st.get("exam") or {}
    print(f"[candle_boost] {st.get('kept')} dari {st.get('models')} model kecil dipakai, latih {st.get('wall_seconds')} s", flush=True)
    print(f"ujian: {exam.get('verdict')}", flush=True)
    line = walk_forward_line(st)
    if line:
        print(line, flush=True)
    print("   periode                 | error tengah | pita 10-90% | error total | selisih rata-rata", flush=True)
    for p in st.get("walk_forward") or []:
        print(f"   {p.get('from', '')[:10]} .. {p.get('to', '')[:10]} | {p.get('score', 0):12.2%} | {p.get('band_score', 0):11.2%} | "
              f"{p.get('loss', 0):11.2%} | {p.get('gain_avg_points', 0):+.3f}", flush=True)


# ── forecast ──────────────────────────────────────────────────────────────────
def p_up(q10: float, q50: float, q90: float) -> float:
    """P(move > 0) from three quantiles, the distribution taken as straight lines between them."""
    pts = [(q10, 0.1), (q50, 0.5), (q90, 0.9)]
    if q10 >= 0:
        return 0.9 + 0.1 * min(1.0, q10 / max(q90 - q10, 1e-9))
    if q90 <= 0:
        return 0.1 * max(0.0, 1 + q90 / max(q90 - q10, 1e-9))
    (a, pa), (b, pb) = (pts[0], pts[1]) if q50 > 0 else (pts[1], pts[2])
    return 1 - (pa + (pb - pa) * (0 - a) / max(b - a, 1e-9))


def package(q: list[list[float]], last_time: int, close: float, atr: float, exam: dict[str, Any],
            meta: dict[str, Any]) -> dict[str, Any]:
    """The forecast both models give the panel, the scenarios and the LLM: ``q`` is [targets][10%, 50%, 90%] in ATR
    (targets per candle: close, high, low), ``atr`` the ATR as a share of ``close``."""
    horizon = len(q) // 3
    price = lambda r: round(close * math.exp(float(r) * atr), 3)   # noqa: E731
    scored = {c["candle"]: c for c in exam.get("per_candle", [])}
    candles, open_ = [], close
    for k in range(horizon):
        c_q, h_q, l_q = q[k * 3], q[k * 3 + 1], q[k * 3 + 2]
        c_ = price(c_q[1])
        candles.append({"candle": k + 1, "time": last_time + 300 * (k + 1), "open": open_,
                        "high": max(price(h_q[1]), open_, c_), "low": min(price(l_q[1]), open_, c_), "close": c_,
                        "close_p10_p90": [price(c_q[0]), price(c_q[2])], "high_p90": price(h_q[2]), "low_p10": price(l_q[0]),
                        "p_up": round(p_up(*(float(v) for v in c_q)), 3),
                        "exam_closeness": scored.get(k + 1, {}).get("closeness"),
                        "exam_no_brain": scored.get(k + 1, {}).get("closeness_no_brain")})
        open_ = c_
    return {**meta, "last_bar_time": last_time, "close": close, "atr_price": round(atr * close, 3), "candles": candles,
            "quantiles_atr": [[[round(float(v), 4) for v in q[k * 3 + j]] for j in range(3)] for k in range(horizon)],
            "exam": {k: exam.get(k) for k in ("score", "band_score", "loss", "closeness_avg", "gain_avg_points", "edge",
                                              "band_edge", "verdict")},
            "exam_per_candle": exam.get("per_candle", []),
            "note": "Peluang, bukan kepastian. exam_closeness = seberapa dekat model ini di ujian untuk candle itu."}


def guesses(path: Path, bars: np.ndarray, out: Path | None = None, timeout: float = 120.0) -> dict[str, Any]:
    """The Rust worker's forecast with the model at ``path`` for the newest of ``bars`` (``quantiles``, ``close``,
    ``unit`` = one ATR in price, ``time``); with ``out``, every bar's guesses written there as float32."""
    from brain.utils import rust_worker
    from brain.utils.native_worker import WorkerError

    args: dict[str, Any] = {"model": str(path), "bars": np.asarray(bars, dtype=np.float64).tolist()}
    if out is not None:
        args["out"] = str(out)
    try:
        return rust_worker.candle_predict(args, timeout)
    except WorkerError as exc:
        raise RuntimeError(f"worker Rust: {exc}") from exc


def predict(bars: np.ndarray, symbol: str = "XAUUSD") -> dict[str, Any]:
    """The next 12 candles after ``bars`` ([N, 6] t,o,h,l,c,v M5, oldest first), in candle_lm.predict's format."""
    instrument = m5store.instrument(symbol)
    path = model_path(instrument)
    if not path.exists():
        raise FileNotFoundError(f"belum ada model cepat di {path.parent}: latih dulu")
    if len(bars) < WARMUP_BARS + 1:
        raise ValueError(f"butuh {WARMUP_BARS + 1} bar M5, baru ada {len(bars)}")
    found = guesses(path, bars[-TAIL_BARS:])
    st = status(instrument)
    return package(found["quantiles"], int(found["time"]), float(found["close"]), float(found["unit"]) / float(found["close"]),
                   st.get("exam") or {}, {"instrument": instrument, "size": SIZE, "epoch": None,
                                          "walk_forward": walk_forward_line(st)})


def base_guesses(bars: np.ndarray, path: Path) -> np.ndarray:
    """Every bar's guesses, float32 [N, targets, 3] in ATR: the start the GPT learns its corrections from."""
    with tempfile.TemporaryDirectory(prefix="candle-base-") as tmp:
        out = Path(tmp) / "base.f32"
        found = guesses(path, bars, out, timeout=600)
        targets = int(found["horizon"]) * 3
        return np.fromfile(out, dtype="<f4").reshape(len(bars), targets, 3)


def stats(path: Path) -> dict[str, list[float]]:
    """The brainless guesses the model was trained with (median, scale, q10, q90 per target)."""
    model = json.loads(path.read_text(encoding="utf-8"))
    return {k: list(model["stats"][k]) for k in ("median", "scale", "q10", "q90")}


def main() -> None:
    ap = argparse.ArgumentParser(prog="candle_boost", description="Model candle cepat (Rust)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--symbol", default="XAUUSD")
    t.add_argument("--folds", type=int, default=FOLDS, help="periode walk-forward sebelum ujian (0 = tanpa)")
    t.add_argument("--threads", type=int, default=0, help="0 = semua core (dengan prioritas terendah)")
    t.add_argument("--no-sync", action="store_true", help="jangan sinkronkan gudang M5 dulu")
    for cmd in ("forecast", "status"):
        p = sub.add_parser(cmd)
        p.add_argument("--symbol", default="XAUUSD")
        p.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd == "train":
        try:
            train(a.symbol, a.folds, a.threads, sync=not a.no_sync)
        except (RuntimeError, subprocess.TimeoutExpired) as exc:
            print(f"[candle_boost] {exc}", file=sys.stderr, flush=True)
            raise SystemExit(1) from exc
        return
    if a.cmd == "status":
        st = status(a.symbol)
        if a.json or "exam" not in st:
            print(json.dumps(st, indent=1, ensure_ascii=False))
            return
        _print_summary(st)
        return
    bars = np.array(m5store.load(m5store.instrument(a.symbol)), dtype=np.float64)
    out = predict(bars, a.symbol)
    if a.json:
        print(json.dumps(out, indent=1, ensure_ascii=False))
        return
    print(f"{out['instrument']} cepat (Rust)  close {out['close']}  ATR ${out['atr_price']}")
    print(f"ujian: {out['exam'].get('verdict')}")
    for c in out["candles"]:
        print(f"  +{c['candle']:<3} close {c['close']:<10} ({c['close_p10_p90'][0]}-{c['close_p10_p90'][1]})  "
              f"high90 {c['high_p90']}  low10 {c['low_p10']}  naik {c['p_up']:.0%}")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
