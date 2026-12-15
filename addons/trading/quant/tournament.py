"""Fast, massive training: many candidate networks run side by side, the weak ones are dropped early, the best few are kept.

Training one network after another in one process wastes this machine twice: the matrices are small, so one BLAS thread
runs them about 3x faster than all threads fighting over them, and the other cores sit idle. A tournament instead runs
many single-thread processes (low priority, ``Pool``) and uses successive halving:

* a *candidate* is one network with its own optional groups, layer sizes, learning rate, dropout, weight decay, batch
  size and recency weighting; the first two are the settings the classic training used (the plain and the full set), so
  the tournament can never end below them;
* every rung trains each survivor from scratch for more epochs and ranks them on the validation rows; the worse two
  thirds are dropped (the best plain candidate is always kept, so a richer set must still beat it by ``GROUP_MARGIN``);
* the champion's settings train the final ensemble (several seeds, in parallel), calibrated on the validation rows;
* the exam rows take no part in any choice here: the caller sits the exam afterwards.

``refit`` trains the champion's settings again on every row for the same number of epochs, like the classic path.
"""

from __future__ import annotations

import math
import multiprocessing
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import asdict, dataclass
from typing import Any

import numpy as np

from addons.trading.quant import neural
from brain.utils.platform_compat import lower_own_priority

THREAD_ENV = ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "VECLIB_MAXIMUM_THREADS", "NUMEXPR_NUM_THREADS")
RUNG_EPOCHS = (6, 18, 54)         # a rung trains each survivor from scratch for this many epochs
KEEP_SHARE = 1 / 3                # share that survives a rung
MIN_KEEP = 2
LR_CHOICES = (5e-4, 1e-3, 2e-3)
DROPOUT_CHOICES = (0.1, 0.2, 0.3)
DECAY_CHOICES = (1e-4, 1e-3, 3e-3)
BATCH_CHOICES = (128, 256)
GROUP_MARGIN = 0.002              # the validation loss a richer set of groups must win by (the classic rule)


def default_workers() -> int:
    """Processes for training: ``TRADING_TRAIN_WORKERS`` (0 runs in this process), else half the cores, at most six, so
    the laptop stays usable."""
    raw = os.getenv("TRADING_TRAIN_WORKERS", "").strip()
    if raw.isdigit():
        return int(raw)
    return max(1, min(6, (os.cpu_count() or 2) // 2))


def _init_worker() -> None:
    lower_own_priority(19)              # best effort: a system that refuses still trains, just not politely


def _call(fn: Callable[[Any], Any], job: Any) -> Any:
    try:
        return fn(job)
    except Exception as exc:  # noqa: BLE001 - one failed job must not stop the others; it is reported with its result
        return {"error": f"{type(exc).__name__}: {str(exc)[:200]}"}


class Pool:
    """Worker processes with one BLAS thread each, low priority. ``workers=0`` runs every job in this process."""

    def __init__(self, workers: int | None = None) -> None:
        self.workers = default_workers() if workers is None else max(0, int(workers))
        self.notes: list[str] = []
        self._executor: ProcessPoolExecutor | None = None
        self._env: dict[str, str | None] = {}

    def __enter__(self) -> Pool:
        if self.workers > 0:
            for key in THREAD_ENV:                      # children read these when numpy loads, so they run on one thread
                self._env[key] = os.environ.get(key)
                os.environ[key] = "1"
            self._executor = ProcessPoolExecutor(max_workers=self.workers, mp_context=multiprocessing.get_context("spawn"),
                                                 initializer=_init_worker)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._executor is not None:
            self._executor.shutdown(wait=True, cancel_futures=True)
        for key, old in self._env.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old

    def map(self, fn: Callable[[Any], Any], jobs: Sequence[Any]) -> list[Any]:
        """The result of ``fn(job)`` for each job, in order; a job that raised gives ``{"error": ...}``."""
        if self._executor is None or len(jobs) == 0:
            return [_call(fn, job) for job in jobs]
        try:
            futures = [self._executor.submit(_call, fn, job) for job in jobs]
            return [f.result() for f in futures]
        except BrokenProcessPool:
            self.notes.append("proses pelatih macet; sisa pekerjaan dijalankan satu per satu di proses utama")
            self._executor = None
            return [_call(fn, job) for job in jobs]


# ── candidates ───────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Spec:
    ident: int
    variant: int                 # index into the variants the caller gave: which optional groups are left out
    hidden: tuple[int, ...]
    lr: float
    dropout: float
    decay: float
    batch: int
    recency: bool
    seed: int

    def knobs(self) -> dict[str, Any]:
        return {"hidden": tuple(self.hidden), "lr": self.lr, "dropout": self.dropout, "decay": self.decay, "batch": self.batch}

    def label(self) -> str:
        return (f"v{self.variant} {'-'.join(str(h) for h in self.hidden)} lr {self.lr:g} do {self.dropout:g} "
                f"wd {self.decay:g} b{self.batch}{' recency' if self.recency else ''}")


def hidden_options(rows: int) -> list[tuple[int, ...]]:
    """The size this machine would use for this many rows, and smaller ones: a noisy target often prefers a small net."""
    base = neural.hidden_for(rows)
    options = [base, tuple(max(16, h // 2) for h in base), tuple(max(16, h // 4) for h in base)]
    if len(base) > 2:
        options.append(base[1:])
    seen: list[tuple[int, ...]] = []
    for option in options:
        if option not in seen:
            seen.append(option)
    return seen


def sample_specs(count: int, rows: int, variants: int, seed: int) -> list[Spec]:
    """``count`` candidates: the two the classic training used first (plain set, full set), then random ones."""
    rng = np.random.default_rng(seed)
    base = neural.hidden_for(rows)
    specs = [Spec(0, 0, base, neural.LEARNING_RATE, neural.DROPOUT, neural.WEIGHT_DECAY, neural.BATCH, False, seed)]
    if variants > 1:
        specs.append(Spec(1, 1, base, neural.LEARNING_RATE, neural.DROPOUT, neural.WEIGHT_DECAY, neural.BATCH, False, seed + 1))
    options = hidden_options(rows)
    while len(specs) < count:
        k = len(specs)
        specs.append(Spec(k, int(rng.integers(variants)), options[int(rng.integers(len(options)))],
                          float(rng.choice(LR_CHOICES)), float(rng.choice(DROPOUT_CHOICES)), float(rng.choice(DECAY_CHOICES)),
                          int(rng.choice(BATCH_CHOICES)), bool(rng.integers(2)), seed + 1000 + k))
    return specs[:count]


# ── the worker ───────────────────────────────────────────────────────────────
_data: dict[str, Any] = {}


def _loaded(path: str) -> dict[str, Any]:
    if _data.get("path") != path:
        with np.load(path, allow_pickle=False) as f:
            _data.clear()
            _data.update({k: f[k] for k in f.files})
            _data["path"] = path
    return _data


def run_job(job: dict[str, Any]) -> dict[str, Any]:
    """Train one network for one candidate and report its validation loss (and its weights when asked)."""
    d = _loaded(job["data"])
    spec = job["spec"]
    started = time.perf_counter()
    x, y = d["x"], d["y"]
    w = neural.recency_weights(len(x)) if spec["recency"] else np.ones(len(x))
    mask = np.asarray(job["mask"], dtype=bool)
    wave = neural.prepare(x, y, d["res"], names=[str(n) for n in d["names"]], mask=mask, weights=w)
    z = wave.standardise(x)
    has_val = bool(job.get("validate", True)) and "xv" in d and len(d["xv"])
    zv = wave.standardise(d["xv"]) if has_val else None
    net = neural.train_net(z, y, zv, d["yv"] if has_val else None, seed=int(spec["seed"]) + int(job.get("member", 0)) * 101,
                           epochs=int(job["epochs"]), weights=w, budget_s=float(job["budget_s"]), hidden=tuple(spec["hidden"]),
                           lr=float(spec["lr"]), dropout=float(spec["dropout"]), decay=float(spec["decay"]),
                           batch=int(spec["batch"]), patience=int(job.get("patience", neural.PATIENCE)))
    out: dict[str, Any] = {"ident": int(spec["ident"]), "val_loss": float(net.val_loss), "epochs": int(net.epochs),
                           "seconds": round(time.perf_counter() - started, 2)}
    if job.get("weights"):
        out["layers"] = [(w_.astype(np.float32), b_.astype(np.float32)) for w_, b_ in zip(net.weights, net.biases, strict=True)]
    return out


def _net_of(layers: Iterable[tuple[np.ndarray, np.ndarray]], epochs: int, val_loss: float) -> neural.Net:
    pairs = list(layers)
    return neural.Net([w for w, _ in pairs], [b for _, b in pairs], epochs=epochs, val_loss=val_loss)


def _write(folder: str, name: str, **arrays: Any) -> str:
    path = os.path.join(folder, name)
    np.savez(path, **arrays)
    return path if path.endswith(".npz") else path + ".npz"


# ── the tournament ───────────────────────────────────────────────────────────
def run(x: np.ndarray, y: np.ndarray, res: np.ndarray, train: slice, val: slice, *, names: list[str],
        variants: list[tuple[tuple[str, ...], np.ndarray]], members: int = neural.MEMBERS, workers: int | None = None,
        candidates: int | None = None, budget_s: float | None = None, seed: int = 7, rungs: Sequence[int] = RUNG_EPOCHS,
        deadline_s: float | None = None, progress: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Find the champion settings on the validation rows and train the final ensemble with them.

    ``variants`` are (groups left out, column mask) pairs, the plain set first. Returns the graded ensemble
    (``Brainwave``, calibrated on the validation rows), the champion and its mask, how many epochs it ran, and the board.
    """
    say = progress or (lambda text: None)
    started = time.perf_counter()
    budget = neural.capacity()["budget_s"] if budget_s is None else budget_s
    pool_size = default_workers() if workers is None else workers
    count = candidates or max(12, min(48, max(1, pool_size) * 4))
    specs = sample_specs(count, train.stop - (train.start or 0), len(variants), seed)
    folder = tempfile.mkdtemp(prefix="tournament-")
    board: dict[int, dict[str, Any]] = {s.ident: {"id": s.ident, "config": s.label(), "left_out": list(variants[s.variant][0]),
                                                  "rungs": [], "status": "dibuang"} for s in specs}
    cpu = 0.0
    notes: list[str] = []
    try:
        xt, xv = np.asarray(x[train], dtype=np.float32), np.asarray(x[val], dtype=np.float32)
        yt, yv = np.asarray(y[train], dtype=np.int8), np.asarray(y[val], dtype=np.int8)
        rt, rv = np.asarray(res[train], dtype=np.float32), np.asarray(res[val], dtype=np.float32)
        data = _write(folder, "search", x=xt, y=yt, res=rt, xv=xv, yv=yv, names=np.array(names))
        with Pool(pool_size) as pool:
            alive = list(specs)
            for r, epochs in enumerate(rungs):
                if deadline_s is not None and time.perf_counter() - started > deadline_s and r:
                    notes.append(f"batas waktu turnamen habis sebelum babak {r + 1}")
                    break
                say(f"turnamen babak {r + 1}/{len(rungs)}: {len(alive)} jaringan, {epochs} epoch")
                jobs = [{"data": data, "spec": asdict(s), "mask": variants[s.variant][1].tolist(), "epochs": epochs,
                         "budget_s": budget} for s in alive]
                results = pool.map(run_job, jobs)
                scored: list[tuple[float, Spec]] = []
                for s, out in zip(alive, results, strict=True):
                    if "error" in out or not math.isfinite(out.get("val_loss", math.nan)):
                        board[s.ident]["rungs"].append({"epochs": epochs, "error": out.get("error", "loss tidak terhingga")})
                        continue
                    cpu += out["seconds"]
                    board[s.ident]["rungs"].append({"epochs": epochs, "val_loss": round(out["val_loss"], 5), "seconds": out["seconds"]})
                    scored.append((out["val_loss"], s))
                scored.sort(key=lambda t: t[0])
                if not scored:
                    raise RuntimeError("tidak satu pun jaringan di turnamen berhasil dilatih: " + "; ".join(
                        str(o.get("error")) for o in results[:2]))
                if r == len(rungs) - 1:
                    alive = [s for _, s in scored]
                    break
                keep = max(MIN_KEEP, math.ceil(len(scored) * KEEP_SHARE))
                survivors = [s for _, s in scored[:keep]]
                plain = next((s for _, s in scored if s.variant == 0), None)
                if plain is not None and plain not in survivors:
                    survivors.append(plain)
                alive = survivors
            ranked = [s for s in alive if board[s.ident]["rungs"] and "val_loss" in board[s.ident]["rungs"][-1]]
            ranked.sort(key=lambda s: board[s.ident]["rungs"][-1]["val_loss"])
            champion = ranked[0]
            plain_best = next((s for s in ranked if s.variant == 0), None)
            if (plain_best is not None and champion.variant != 0 and board[champion.ident]["rungs"][-1]["val_loss"]
                    > board[plain_best.ident]["rungs"][-1]["val_loss"] - GROUP_MARGIN):
                champion = plain_best           # the richer set did not beat the plain one by the margin
            mask = variants[champion.variant][1]
            say(f"juara: {champion.label()}; melatih {members} jaringan akhir")
            jobs = [{"data": data, "spec": asdict(champion), "mask": mask.tolist(), "epochs": neural.EPOCHS, "budget_s": budget,
                     "weights": True, "member": k} for k in range(members)]
            finals = pool.map(run_job, jobs)
            notes.extend(pool.notes)
        good = [f for f in finals if "layers" in f]
        if not good:
            raise RuntimeError("jaringan akhir gagal dilatih: " + str(finals[0].get("error")))
        cpu += sum(f["seconds"] for f in good)
        w = neural.recency_weights(len(xt)) if champion.recency else np.ones(len(xt))
        wave = neural.prepare(xt, yt, rt, names=names, mask=mask, weights=w)
        wave.nets = [_net_of(f["layers"], f["epochs"], f["val_loss"]) for f in good]
        neural.finish(wave, xv, yv, rv)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        _data.clear()                   # workers=0 trains in this process: do not keep the arrays of a finished run
    board[champion.ident]["status"] = "juara"
    for s in alive:
        if board[s.ident]["status"] != "juara":
            board[s.ident]["status"] = "lolos sampai akhir"
    final_rows = sorted(board.values(), key=lambda b: (b["rungs"][-1].get("val_loss", 9.0) if b["rungs"] else 9.0))
    wall = time.perf_counter() - started
    return {"graded": wave, "champion": asdict(champion), "left_out": variants[champion.variant][0], "mask": mask,
            "epochs": max(10, int(np.median([net.epochs for net in wave.nets]))), "spec": champion,
            "board": final_rows[:12], "candidates": len(specs), "dropped": sum(1 for b in board.values() if b["status"] == "dibuang"),
            "baseline": specs[1] if len(specs) > 1 and len(variants) > 1 else specs[0],
            "workers": pool_size, "seconds": round(wall, 1), "cpu_seconds": round(cpu, 1),
            "speedup": round(cpu / wall, 1) if wall > 0 else None, "notes": notes}


def refit(x: np.ndarray, y: np.ndarray, res: np.ndarray, *, names: list[str], mask: np.ndarray, spec: Spec, epochs: int,
          members: int = neural.MEMBERS, workers: int | None = None, budget_s: float | None = None) -> neural.Brainwave:
    """The champion's settings trained again on every row for the same number of epochs (no validation rows left)."""
    budget = neural.capacity()["budget_s"] if budget_s is None else budget_s
    folder = tempfile.mkdtemp(prefix="tournament-")
    try:
        data = _write(folder, "all", x=np.asarray(x, dtype=np.float32), y=np.asarray(y, dtype=np.int8),
                      res=np.asarray(res, dtype=np.float32), names=np.array(names))
        jobs = [{"data": data, "spec": asdict(spec), "mask": mask.tolist(), "epochs": epochs, "budget_s": budget,
                 "weights": True, "member": k, "validate": False} for k in range(members)]
        with Pool(workers) as pool:
            outs = pool.map(run_job, jobs)
        good = [o for o in outs if "layers" in o]
        if not good:
            raise RuntimeError("pelatihan ulang gagal: " + str(outs[0].get("error")))
        xa = np.asarray(x, dtype=np.float32)
        w = neural.recency_weights(len(xa)) if spec.recency else np.ones(len(xa))
        wave = neural.prepare(xa, np.asarray(y, dtype=np.int8), np.asarray(res, dtype=np.float32), names=names, mask=mask, weights=w)
        wave.nets = [_net_of(o["layers"], o["epochs"], math.nan) for o in good]
        return wave
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        _data.clear()


__all__ = ["Pool", "Spec", "run", "refit", "default_workers", "run_job", "sample_specs", "hidden_options"]
