"""The Rust candle model: quantile gradient-boosted trees (rust/src/candle), in two sizes.

``besar`` (the default): depth-5 trees on 47 columns, four fits averaged per guess, about 12 minutes on a laptop at
the lowest priority, 41 MB. ``cepat``: depth-3 trees on 31 columns, about a minute, 3 MB. Measured 2026-12-06 on the
XAUUSD M5 store (five walk-forward months): besar's total error averaged 98.71% of no brain against cepat's 98.78%,
lower in 4 of 5 months, and no target worse than no brain in any month.

It forecasts what the GPT candle model (candle_lm.py) forecasts, the 10%, 50% and 90% guesses of the next 12 M5
candles' close, high and low in ATR, and sits the same exam on the same newest bars. Each of its 108 small models is
blended with the guess without a brain by a weight picked on held-out training bars, and that weight is 0 when the
trees did not win there in both halves; middle guesses only get trees for candles 1 to 3. So where the model cannot
tell, it says what no brain says instead of inventing a direction.

Training also scores the same recipe on the four months before the exam, each trained only on what came before it
(``walk_forward``), so the panel shows whether the gain holds month after month and not on one lucky stretch.

A new fit only replaces the saved model when it does better on the same exam bars, against the same guess without
a brain (``squidwings candle score``); otherwise the saved one stays and the try is noted in ``status.json``.

The GPT uses this model as its starting point (candle_lm ARCH 5): it learns corrections on top of these guesses.

    .venv/bin/python -m addons.trading.quant.candle_boost train          # sync the M5 store, train, exam, walk-forward
    .venv/bin/python -m addons.trading.quant.candle_boost train --profile cepat   # the small one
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
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

from addons.trading.quant import freedata, m5store
from brain.utils.platform_compat import low_priority_kwargs

RUNS = Path(__file__).resolve().parents[1] / "data" / "candle_lm"
SIZE = "boost"
HORIZON = 12
WARMUP_BARS = 288 + 14 + 2        # candle_lm.WARMUP_BARS: bars before the first one with every feature
TAIL_BARS = WARMUP_BARS + 300     # what a forecast reads
FOLDS = 4
PROFILES = ("besar", "cepat")
PROFILE = "besar"
TRAIN_TIMEOUT_S = 3600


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
def training_csv(instrument: str, proxy_bars: int, folder: Path) -> tuple[Path, int]:
    """The file a fit reads: the newest ``proxy_bars`` proxy bars older than the real store's first bar (free PAXG history on
    the MT4 clock and price level, see freedata), then the real store. Returns (path, proxy bars in front). Without proxy
    bars, or when there is no proxy history, it is the store itself."""
    store = m5store.STORE / f"{instrument}.csv"
    if proxy_bars <= 0:
        return store, 0
    real = m5store.load(instrument)
    if not real:
        return store, 0
    extra = [b for b in freedata.load_proxy(instrument) if b[0] < real[0][0]][-proxy_bars:]
    if not extra:
        return store, 0
    out = folder / "train-with-proxy.csv"
    with open(out, "w", encoding="utf-8") as fh:
        for t, o, h, low, c, v in extra:
            fh.write(f"{int(t)},{o:.10g},{h:.10g},{low:.10g},{c:.10g},{v:.10g}\n")
        fh.write(store.read_text(encoding="utf-8"))
    return out, len(extra)


def train(symbol: str = "XAUUSD", folds: int = FOLDS, threads: int = 0, sync: bool = True,
          profile: str = PROFILE, proxy_bars: int = 0) -> dict[str, Any]:
    """Sync the store, train in Rust at low priority, and keep the new model only when it beats the saved one on the
    same exam. Returns the status (the new model's, or the saved one's with ``last_try``).

    With ``proxy_bars`` the fit also reads that many bars of free proxy history in front of the real ones, and sits
    the very exam the real bars alone sit (``--exam-of``), so keeping it or not is decided on identical bars."""
    if profile not in PROFILES:
        raise ValueError(f"profil: {', '.join(PROFILES)}")
    instrument = m5store.instrument(symbol)
    report = m5store.sync(instrument) if sync else {}
    store = m5store.STORE / f"{instrument}.csv"
    if not store.exists():
        raise SystemExit(f"gudang M5 kosong: jalankan  python -m addons.trading.quant.m5store {instrument}")
    folder = run_dir(instrument)
    folder.mkdir(parents=True, exist_ok=True)
    started = time.time()
    print(f"[candle_boost] {instrument}: latih model Rust {profile} ({folds} periode walk-forward + ujian)"
          f"{', data ' + str(report.get('first')) + ' .. ' + str(report.get('last')) if report else ''}", flush=True)
    binary, current, candidate = _binary(), folder / "model.json", folder / "model.candidate.json"
    fit_file, used_proxy = training_csv(instrument, proxy_bars, folder)
    args = [str(binary), "candle", "fit", str(fit_file), str(candidate), "--profile", profile, "--folds", str(folds),
            "--threads", str(threads)]
    if used_proxy:
        args += ["--exam-of", str(store)]
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=TRAIN_TIMEOUT_S, check=False,
                              **low_priority_kwargs(19))
        if done.returncode != 0:
            raise RuntimeError(f"latih Rust gagal: {(done.stderr or done.stdout).strip()[:500]}")
        summary = json.loads(done.stdout)
        new_loss = float((summary.get("exam") or {}).get("loss", math.inf))
        old_loss = _saved_loss(binary, current, store, candidate)
        at, wall = time.strftime("%Y-%m-%d %H:%M:%S"), round(time.time() - started, 2)
        kept_new = new_loss < old_loss
        ab = {"candidate_loss": new_loss, "saved_loss": None if math.isinf(old_loss) else old_loss, "kept": kept_new,
              "proxy_bars": used_proxy, "profile": profile}
        if kept_new:
            candidate.replace(current)
            result = {**summary, "size": SIZE, "profile": profile, "instrument": instrument, "running": False, "at": at,
                      "wall_seconds": wall, "replaced_loss": None if math.isinf(old_loss) else old_loss,
                      "proxy_bars": used_proxy, "ab": ab}
        else:
            result = {**status(instrument), "last_try": {"at": at, "profile": profile, "loss": new_loss,
                                                         "saved_loss": old_loss, "wall_seconds": wall,
                                                         "proxy_bars": used_proxy}, "ab": ab}
    finally:
        candidate.unlink(missing_ok=True)
        if used_proxy:
            fit_file.unlink(missing_ok=True)
    _write_json(folder / "status.json", result)
    with open(folder / "log.jsonl", "a", encoding="utf-8") as log:
        exam = summary.get("exam") or {}
        log.write(json.dumps({"at": at, "profile": profile, "kept": "baru" if kept_new else "lama", "saved_loss": old_loss,
                              "new_loss": new_loss, "proxy_bars": used_proxy, "wall_seconds": wall,
                              "bars": (summary.get("trained") or {}).get("bars"),
                              **{k: exam.get(k) for k in ("score", "band_score", "loss", "edge", "band_edge", "gain_avg_points")},
                              "walk_forward": [{k: w.get(k) for k in ("from", "to", "score", "band_score", "loss")}
                                               for w in summary.get("walk_forward") or []]}) + "\n")
    if kept_new:
        _print_summary(result)
        if not math.isinf(old_loss):
            print(f"[candle_boost] model lama diganti: error total {old_loss:.3%} jadi {new_loss:.3%} pada bar ujian yang sama",
                  flush=True)
    else:
        print(f"[candle_boost] model lama tetap dipakai: error total {old_loss:.3%}, yang baru {new_loss:.3%} pada bar ujian "
              "yang sama", flush=True)
    return result


def _saved_loss(binary: Path, current: Path, store: Path, candidate: Path) -> float:
    """The saved model's total exam error on the candidate's exam bars, against the candidate's guess without a brain;
    infinite when there is none or it can no longer be read (an older design), so the candidate takes its place."""
    if not current.exists():
        return math.inf
    done = subprocess.run([str(binary), "candle", "score", str(current), str(store), str(candidate)], capture_output=True,
                          text=True, timeout=TRAIN_TIMEOUT_S, check=False, **low_priority_kwargs(19))
    if done.returncode != 0:
        print(f"[candle_boost] model lama tidak terbaca ({(done.stderr or '').strip()[:200]}): diganti", flush=True)
        return math.inf
    return float(json.loads(done.stdout).get("loss", math.inf))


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
        raise FileNotFoundError(f"belum ada model Rust di {path.parent}: latih dulu")
    if len(bars) < WARMUP_BARS + 1:
        raise ValueError(f"butuh {WARMUP_BARS + 1} bar M5, baru ada {len(bars)}")
    found = guesses(path, bars[-TAIL_BARS:])
    st = status(instrument)
    return package(found["quantiles"], int(found["time"]), float(found["close"]), float(found["unit"]) / float(found["close"]),
                   st.get("exam") or {}, {"instrument": instrument, "size": SIZE, "epoch": None,
                                          "profile": profile_of(st), "walk_forward": walk_forward_line(st)})


def profile_of(st: dict[str, Any]) -> str:
    """The saved model's size (cepat when it was made before there were two)."""
    return str(st.get("profile") or (st.get("trained") or {}).get("profile") or "cepat")


def base_guesses(bars: np.ndarray, path: Path, oof: Path | None = None) -> np.ndarray:
    """Every bar's guesses, float32 [N, targets, 3] in ATR: the start the GPT learns its corrections from. With ``oof``
    (made by ``out_of_fold`` for this model), the bars it covers take its out-of-fold guesses."""
    _binary()           # a trainer started while the program is being rebuilt waits for it; the worker call alone answers "belum tersedia"
    with tempfile.TemporaryDirectory(prefix="candle-base-") as tmp:
        out = Path(tmp) / "base.f32"
        found = guesses(path, bars, out, timeout=600)
        targets = int(found["horizon"]) * 3
        base = np.fromfile(out, dtype="<f4").reshape(len(bars), targets, 3)
    if oof is not None:
        meta = json.loads(oof.with_suffix(".json").read_text(encoding="utf-8"))
        covered = int(meta["bars"])
        if covered > len(bars) or float(bars[covered - 1, 0]) != float(meta["last_time"]):
            raise RuntimeError(f"tebakan out-of-fold di {oof} bukan untuk bar ini: mulai ulang dari nol (--fresh)")
        base[:covered] = np.fromfile(oof, dtype="<f4").reshape(covered, targets, 3)
    return base


def oof_ready(instrument: str) -> bool:
    """Whether the saved model's out-of-fold guesses are made for this very model (a newer model needs its own)."""
    folder = run_dir(instrument)
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        made_for = int(json.loads((folder / "oof.json").read_text(encoding="utf-8"))["model_mtime_ns"])
        return (folder / "oof.f32").exists() and made_for == model_path(instrument).stat().st_mtime_ns
    return False


def out_of_fold(instrument: str, threads: int = 0) -> Path:
    """The saved model's out-of-fold guesses (oof.f32, with oof.json): each bar it was trained on guessed by the same
    recipe trained without it, five times over (about as long as training the model). Made once per model."""
    folder, model = run_dir(instrument), model_path(instrument)
    out, meta = folder / "oof.f32", folder / "oof.json"
    stamp = model.stat().st_mtime_ns
    if oof_ready(instrument):
        return out
    proxy = int(status(instrument).get("proxy_bars") or 0)
    source, in_front = training_csv(instrument, proxy, folder)
    if in_front != proxy:
        raise RuntimeError("model Rust ini dilatih dengan riwayat proxy yang kini tidak ada: latih ulang model Rust")
    raw = out.with_suffix(".all") if in_front else out
    try:
        done = subprocess.run([str(_binary()), "candle", "oof", str(model), str(source), str(raw), "--threads", str(threads)],
                              capture_output=True, text=True, timeout=TRAIN_TIMEOUT_S, check=False, **low_priority_kwargs(19))
        if done.returncode != 0:
            raise RuntimeError(f"tebakan out-of-fold Rust gagal: {(done.stderr or done.stdout).strip()[:500]}")
        report = json.loads(done.stdout)
        if in_front:                                    # keep the real bars' guesses: the GPT reads the real store only
            per_bar = int(report["horizon"]) * 3 * 3 * 4
            with open(raw, "rb") as src, open(out, "wb") as dst:
                src.seek(in_front * per_bar)
                shutil.copyfileobj(src, dst, 1 << 22)
            report["bars"] = int(report["bars"]) - in_front
    finally:
        if in_front:
            raw.unlink(missing_ok=True)
            source.unlink(missing_ok=True)
    rows = m5store.load(instrument)
    _write_json(meta, {**report, "model_mtime_ns": stamp, "last_time": float(rows[int(report["bars"]) - 1][0]),
                       "proxy_bars": in_front})
    return out


def stats(path: Path) -> dict[str, list[float]]:
    """The brainless guesses the model was trained with (median, scale, q10, q90 per target)."""
    model = json.loads(path.read_text(encoding="utf-8"))
    return {k: list(model["stats"][k]) for k in ("median", "scale", "q10", "q90")}


def main() -> None:
    ap = argparse.ArgumentParser(prog="candle_boost", description="Model candle Rust")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--symbol", default="XAUUSD")
    t.add_argument("--folds", type=int, default=FOLDS, help="periode walk-forward sebelum ujian (0 = tanpa)")
    t.add_argument("--threads", type=int, default=0, help="0 = semua core (dengan prioritas terendah)")
    t.add_argument("--no-sync", action="store_true", help="jangan sinkronkan gudang M5 dulu")
    t.add_argument("--profile", choices=PROFILES, default=PROFILE, help="besar (bawaan, sekitar 12 menit) atau cepat")
    t.add_argument("--proxy-bars", type=int, default=0,
                   help="bar riwayat proxy gratis di depan data nyata (ujian tetap bar nyata yang sama); 0 = tanpa")
    for cmd in ("forecast", "status"):
        p = sub.add_parser(cmd)
        p.add_argument("--symbol", default="XAUUSD")
        p.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd == "train":
        try:
            train(a.symbol, a.folds, a.threads, sync=not a.no_sync, profile=a.profile, proxy_bars=a.proxy_bars)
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
    print(f"{out['instrument']} Rust {out.get('profile')}  close {out['close']}  ATR ${out['atr_price']}")
    print(f"ujian: {out['exam'].get('verdict')}")
    for c in out["candles"]:
        print(f"  +{c['candle']:<3} close {c['close']:<10} ({c['close_p10_p90'][0]}-{c['close_p10_p90'][1]})  "
              f"high90 {c['high_p90']}  low10 {c['low_p10']}  naik {c['p_up']:.0%}")


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUNBUFFERED", "1")
    main()
