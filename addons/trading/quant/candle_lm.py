"""A GPT-style model for M5 candles that learns straight from how far its guesses land from the real prices.

What it guesses: for each of the next ``horizon`` candles (k = 1..12) the close, the high and the low, measured from
the current close in ATR, as three numbers each: the middle guess (median) and a 10%-90% band.

How it learns: the loss is the error of the guess against the real value, divided by the error of the guess without a
brain (the training data's own median for that candle). So the training number reads like the exam: 1.00 is "no better
than not thinking", 0.95 is "5% closer". The middle guess uses the absolute error, the band the pinball loss of its
quantile.

Where it starts (ARCH 6): at the Rust model's guesses (``candle_boost``, kept in the run folder as ``base.json``). The
network adds corrections to them and starts at exactly zero, so epoch 0 sits the exam with the Rust model's score.
On the bars the Rust model was trained on, its own guesses are better than they will ever be on new bars (gold M5:
96.6% of the brainless error there against 98.7% on the exam), so corrections learnt on them do not hold. The GPT
therefore trains on out-of-fold guesses (``base_oof.f32``: each bar guessed by Rust trees that never saw it,
``squidwings candle oof``); on newer bars the Rust model never saw, it gets the Rust model's own guess.

Which version is kept: the one with the lowest ``loss`` (all three guesses) on the check bars, the stretch just before
the exam, and only while its middle error there is at most ``MAX_GAP`` (0.010) above its error on the training bars:
a version that learnt the training bars by heart is not kept. The exam is never used to choose, so its score is honest
and compares fairly with the Rust model's. Without the Rust program it starts at the guess without a brain instead.

The exam per candle (the newest 10% of the bars, never trained on): ``closeness = 100% - error in ATR`` (100% exact, 0%
off by one ATR, about $6 on gold M5, or more) next to the same score of the brainless guess, the error in dollars, how
much of the real high-low range the guessed range covers, the direction against always guessing the more common side,
and how often the real close fell inside the 10-90% band (80% when the band is honest).

Fast epochs: an epoch is one pass over every training bar (each bar scored once), with a context of 128 bars (the bigger
timeframes come in as features), so an epoch takes seconds and a run can do thousands. Against memorising 60k bars:
mirrored samples (up becomes down, high becomes low: twice the data), noise on the inputs, dropout, an averaged (EMA)
copy of the weights for the exam, the best kept apart; ``patience`` epochs without a better exam send it back to the
best at half the learning rate, and when that stops helping it starts again from the best at the full rate (a warm
restart: a new path, while the best only changes when the exam improves). So it keeps learning on a closed market too,
on the bars up to the last one; new bars join every 15 minutes.

    .venv/bin/python -m addons.trading.quant.candle_lm train --fresh       # from zero; until stopped (Ctrl+C or kill saves)
    .venv/bin/python -m addons.trading.quant.candle_lm train               # carry on from best.pt (the most accurate version)
    .venv/bin/python -m addons.trading.quant.candle_lm status              # the exam per candle
    .venv/bin/python -m addons.trading.quant.candle_lm forecast            # the next 12 candles from the newest bars

Files: ``addons/trading/data/candle_lm/<INSTRUMENT>-<size>/`` (best.pt = only the most accurate version, base.json = the
Rust model it starts from, log.jsonl, status.json).
"""

from __future__ import annotations

import argparse
import contextlib
import copy
import json
import math
import os
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F  # noqa: N812
from numpy.lib.stride_tricks import sliding_window_view
from torch import nn
from torch.optim.swa_utils import AveragedModel

from addons.trading.quant import m5store
from brain.config.paths import log_file
from brain.utils.platform_compat import lower_own_priority

ARCH = 6                     # bump when a checkpoint of the previous design can no longer be loaded
RUNS = Path(__file__).resolve().parents[1] / "data" / "candle_lm"
ATR_N, H1, H4, DAY = 14, 12, 48, 288
WARMUP_BARS = DAY + ATR_N + 2
N_FEATURES = 19
CLIP = 10.0
QUANTILES = (0.1, 0.5, 0.9)
Q_WEIGHT = (0.5, 1.0, 0.5)
BAND_EDGE = 0.98             # the 10% and 90% guesses this much closer than no brain: the band passed (rust/src/candle/exam.rs)
SKIP = 16                    # the first bars of a window have too little behind them to be scored
MAX_GAP = 0.010              # a version whose check error is further above its training error learnt by heart (owner)
MIRROR_NEGATE = [0, 1, 2, 3, 11, 12, 13, 14, 15, 16, 18]   # features that flip sign when up becomes down
SYNC_EVERY_S = 900
# Benchmark 2026-11-22 (Core 5 120U, base): 2 threads 1.05 s/step, 3-4 = 1.3-1.6 (E-cores drag), 10 = 0.85.
# The user keeps all-but-two cores; --threads 2 or CANDLE_LM_THREADS=2 is the light choice.
DEFAULT_THREADS = max(1, (os.cpu_count() or 2) - 2)
LOG_MAX_BYTES = 3_000_000    # log.jsonl past this is thinned (an epoch is ~750 bytes; a long run would grow it for ever)
LOG_RECENT = 1500            # ... keeping these last epochs whole,
LOG_OLDER = 750              # about this many older ones spread evenly, and up to this many older best epochs
TEXT_LOG_MAX_BYTES = 4_000_000   # candle_lm.log past this keeps its last TEXT_LOG_KEEP_BYTES
TEXT_LOG_KEEP_BYTES = 1_000_000
CROWDED = 100               # parameters per training bar past which the lab warns that the size outgrows the data
NEWS_GAIN = 0.0005           # a best is told on Telegram when its exam gains this much (0.05 points) on the last told
SAVE_BEST_EVERY_S = 120      # only best.pt is written (no last.pt), and at most this often while it keeps improving


def _go_light(threads: int) -> int:
    """Run as a background guest: lowest CPU and disk priority (full speed while the laptop is idle), no compile swarm."""
    n = threads or int(os.environ.get("CANDLE_LM_THREADS") or 0) or DEFAULT_THREADS
    torch.set_num_threads(n)
    with contextlib.suppress(RuntimeError):                      # only allowed before any parallel work
        torch.set_num_interop_threads(1)
    os.environ.setdefault("TORCHINDUCTOR_COMPILE_THREADS", "1")
    lower_own_priority(19)                                       # CLI runs too, not only the panel's niced start
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["ionice", "-c", "3", "-p", str(os.getpid())], check=False, capture_output=True, timeout=5)
    return n


@dataclass
class Config:
    size: str = "base"
    arch: int = ARCH
    ctx: int = 128
    d_model: int = 192
    layers: int = 4
    heads: int = 6
    dropout: float = 0.15
    horizon: int = 12
    batch: int = 64
    lr: float = 1e-3
    weight_decay: float = 0.05
    warmup_steps: int = 200
    ema_decay: float = 0.99
    input_noise: float = 0.05
    mirror: float = 0.5             # share of the training samples shown mirrored
    patience: int = 25              # epochs without a better exam before going back to the best at half the rate
    min_lr_scale: float = 1 / 32    # below this the run starts again from the best at the full rate
    val_fraction: float = 0.10


SIZES = {
    "fast": dict(ctx=96, d_model=128, layers=3, heads=4, dropout=0.1, batch=64),
    "base": dict(ctx=128, d_model=192, layers=4, heads=6, dropout=0.15, batch=64),
    "large": dict(ctx=128, d_model=384, layers=7, heads=8, dropout=0.2, batch=64, lr=5e-4),   # 12.4M (owner: 12.5M)
    "xl": dict(ctx=512, d_model=384, layers=8, heads=8, dropout=0.25, batch=16, lr=3e-4),
}


def make_config(size: str, **overrides: Any) -> Config:
    return Config(size=size, **{**SIZES[size], **overrides})


# ── settings the lab page edits ───────────────────────────────────────────────
# settings.json in the run folder holds the user's choices. When each one takes effect:
#   LIVE: read again after every epoch of a running trainer (the optimiser, the samples and the dropout follow at once);
#   RESTART: on the next start, weights kept (the exam split moves, so the best is scored again);
#   FRESH: the shape of the network, only when it starts from zero.
# RUN holds how the process runs (threads, time and epoch limits, compile); the panel's Start reads it.
LIVE_KEYS = ("lr", "weight_decay", "warmup_steps", "batch", "input_noise", "mirror", "dropout", "ema_decay", "patience",
             "min_lr_scale")
RESTART_KEYS = ("val_fraction",)
FRESH_KEYS = ("ctx", "d_model", "layers", "heads")
RUN_KEYS = ("threads", "hours", "epochs", "compile")
LIMITS: dict[str, tuple[float, float, type]] = {
    "lr": (1e-5, 1e-2, float), "weight_decay": (0.0, 0.5, float), "warmup_steps": (1, 5000, int), "batch": (8, 256, int),
    "input_noise": (0.0, 0.5, float), "mirror": (0.0, 1.0, float), "dropout": (0.0, 0.5, float),
    "ema_decay": (0.9, 0.9999, float), "patience": (1, 500, int), "min_lr_scale": (1 / 1024, 0.5, float),
    "val_fraction": (0.05, 0.3, float),
    "ctx": (32, 1024, int), "d_model": (64, 768, int), "layers": (1, 16, int), "heads": (1, 16, int),
    "threads": (0, 64, int), "hours": (0.0, 720.0, float), "epochs": (0, 1_000_000, int),
}


def clean_settings(values: dict[str, Any], size: str) -> dict[str, Any]:
    """Only known keys, inside their limits, with a network shape that can be built. Raises ValueError otherwise."""
    out: dict[str, Any] = {}
    for key, raw in values.items():
        if key == "compile":
            if raw is not None and not isinstance(raw, bool):
                raise ValueError("compile: true, false atau kosong (otomatis)")
            out[key] = raw
            continue
        if key not in LIMITS:
            raise ValueError(f"setelan tidak dikenal: {key}")
        if raw is None or raw == "":
            continue
        low, high, kind = LIMITS[key]
        try:
            value = kind(raw) if kind is float else int(float(raw))
        except (TypeError, ValueError):
            raise ValueError(f"{key}: bukan angka") from None
        if not (low <= value <= high) or (kind is float and not math.isfinite(value)):
            raise ValueError(f"{key}: harus {low:g} sampai {high:g}")
        out[key] = value
    shape = {**SIZES.get(size, SIZES["base"]), **{k: out[k] for k in FRESH_KEYS if k in out}}
    d, heads = int(shape["d_model"]), int(shape["heads"])
    if d % heads or (d // heads) % 2:
        raise ValueError(f"d_model {d} harus habis dibagi heads {heads}, dengan hasil genap")
    return out


def settings_path(folder: Path) -> Path:
    return folder / "settings.json"


def read_settings(folder: Path) -> tuple[dict[str, Any], float]:
    """(the saved values, the file's mtime) or ({}, 0) when nothing was saved."""
    path = settings_path(folder)
    with contextlib.suppress(OSError, ValueError):
        return dict(json.loads(path.read_text(encoding="utf-8")).get("values") or {}), path.stat().st_mtime
    return {}, 0.0


def write_settings(folder: Path, values: dict[str, Any]) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    tmp = settings_path(folder).with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"values": values, "saved_at": time.strftime("%Y-%m-%d %H:%M:%S")}, indent=1), encoding="utf-8")
    tmp.replace(settings_path(folder))


def send_control(folder: Path, cmd: str) -> None:
    """Ask a running trainer to do something after its current epoch: reset_lr (full rate again) or save (write
    best.pt now)."""
    if cmd not in ("reset_lr", "save"):
        raise ValueError("perintah: reset_lr atau save")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "control.json").write_text(json.dumps({"cmd": cmd, "at": time.time()}), encoding="utf-8")


def _take_control(folder: Path) -> str | None:
    path = folder / "control.json"
    with contextlib.suppress(OSError, ValueError):
        cmd = json.loads(path.read_text(encoding="utf-8")).get("cmd")
        path.unlink(missing_ok=True)
        return cmd if isinstance(cmd, str) else None
    return None


def _apply_live(cfg: Config, model: nn.Module, ema: Any, values: dict[str, Any]) -> list[str]:
    """Put the LIVE settings into the running config, the dropout layers and the EMA. Returns what changed."""
    changed = []
    for key in LIVE_KEYS:
        if key in values and getattr(cfg, key) != values[key]:
            changed.append(f"{key} {getattr(cfg, key):g}→{values[key]:g}")
            setattr(cfg, key, values[key])
    if any(c.startswith("dropout") for c in changed):
        for module in model.modules():
            if isinstance(module, nn.Dropout):
                module.p = cfg.dropout
            if isinstance(module, Block):
                module.p = cfg.dropout
    if any(c.startswith("ema_decay") for c in changed):
        ema.avg_fn = _ema_fn(cfg.ema_decay)
    return changed


# ── data ──────────────────────────────────────────────────────────────────────
def _prev_mean(x: np.ndarray, w: int) -> np.ndarray:
    """mean of x[i-w:i] at every i (nan before there are w values)."""
    c = np.concatenate([[0.0], np.cumsum(x)])
    out = np.full(len(x), np.nan)
    out[w:] = (c[w:-1] - c[:-w - 1]) / w
    return out


def _rolling(x: np.ndarray, w: int, fn: Any) -> np.ndarray:
    """fn over x[i-w+1:i+1] (this bar included), nan before there are w values."""
    out = np.full(len(x), np.nan)
    if len(x) >= w:
        out[w - 1:] = fn(sliding_window_view(x, w), axis=1)
    return out


def _back(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(len(x), np.nan)
    out[n:] = x[:-n]
    return out


def features(bars: np.ndarray) -> dict[str, np.ndarray]:
    """bars: [N, 6] t,o,h,l,c,v. Per-bar features (bar i uses bars <= i only), and what the targets are made from."""
    t, o, h, low, c, v = (bars[:, k] for k in range(6))
    prev = np.concatenate([[o[0]], c[:-1]])
    tr = np.maximum(h, prev) - np.minimum(low, prev)
    rel_atr = _prev_mean(tr, ATR_N) / prev                       # known before bar i opens
    rel_atr = np.where(rel_atr > 0, rel_atr, np.nan)
    move = lambda x: np.log(x / prev) / rel_atr                  # noqa: E731
    r_o, r_h, r_l, r_c = move(o), move(h), move(low), move(c)
    lv = np.log1p(v)
    lv_mean = _prev_mean(lv, DAY)
    lv_std = np.sqrt(np.maximum(_prev_mean(lv * lv, DAY) - lv_mean ** 2, 1e-6))
    la = np.log(rel_atr)
    la_mean = _prev_mean(np.nan_to_num(la, nan=0.0), DAY)
    minute = (t % 86400) / 86400 * 2 * math.pi
    dow = ((t // 86400 + 3) % 7) / 7 * 2 * math.pi               # 1970-01-01 was a Thursday
    gap = np.log1p(np.maximum(0.0, np.diff(t, prepend=t[0] - 300) / 300 - 1))
    atr_c = c * rel_atr                                          # one ATR in price, at this bar
    ret = lambda n: np.log(c / _back(c, n)) / rel_atr / math.sqrt(n)   # noqa: E731  - a random walk's move is ~sqrt(n)

    def place(n: int) -> np.ndarray:                             # -1 at the low of the last n bars, +1 at the high
        hi, lo = _rolling(h, n, np.max), _rolling(low, n, np.min)
        placed: np.ndarray = 2 * (c - lo) / np.maximum(hi - lo, 1e-9) - 1
        return placed

    day_key = t // 86400
    first = np.r_[True, day_key[1:] != day_key[:-1]]
    day_open = o[np.maximum.accumulate(np.where(first, np.arange(len(t)), 0))]
    width_h4 = np.log(np.maximum(_rolling(h, H4, np.max) - _rolling(low, H4, np.min), 1e-9) / atr_c) - math.log(math.sqrt(H4))
    x = np.stack([r_o, r_h, r_l, r_c, (lv - lv_mean) / lv_std, la - la_mean,
                  np.sin(minute), np.cos(minute), np.sin(dow), np.cos(dow), gap,
                  ret(3), ret(H1), ret(H4), ret(DAY), place(H4), place(DAY), width_h4,
                  (c - day_open) / atr_c / 10], axis=1)
    x = np.clip(np.nan_to_num(x, nan=0.0, posinf=CLIP, neginf=-CLIP), -CLIP, CLIP).astype(np.float32)
    return {"x": x, "r_c": r_c, "rel_atr": rel_atr, "close": c, "high": h, "low": low, "t": t}


def future_moves(f: dict[str, np.ndarray], horizon: int) -> tuple[np.ndarray, np.ndarray]:
    """[N, horizon*3]: candle k's close, high and low from bar i's close, in the ATR known at bar i; and that ATR in price."""
    n = len(f["close"])
    atr = np.r_[f["rel_atr"][1:], np.nan]                        # the ATR of bar i+1, made of bars <= i
    raw = np.full((n, horizon, 3), np.nan)
    c = f["close"]
    for k in range(1, horizon + 1):
        for j, series in enumerate((c, f["high"], f["low"])):
            raw[:-k, k - 1, j] = np.log(series[k:] / c[:-k]) / atr[:-k]
    return raw.reshape(n, horizon * 3), atr * c


def mirror(x: torch.Tensor, y: torch.Tensor, base: torch.Tensor, horizon: int
           ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor]:
    """Up becomes down: price moves flip sign and high and low swap places, in the features, the targets and the
    starting guesses (whose 10% and 90% swap too)."""
    xm = x.clone()
    xm[..., MIRROR_NEGATE] *= -1
    xm[..., [1, 2]] = xm[..., [2, 1]]
    ym = -y.view(*y.shape[:-1], horizon, 3)[..., [0, 2, 1]]
    bm = -base.view(*base.shape[:-2], horizon, 3, 3)[..., [0, 2, 1], :].flip(-1)
    return xm, ym.reshape(y.shape), bm.reshape(base.shape)


def brainless_stats(raw: np.ndarray) -> dict[str, list[float]]:
    """The guess without a brain per target, from training rows only: median, its mean error, and the 10% and 90%."""
    median = np.nanmedian(raw, axis=0)
    return {"median": median.tolist(), "scale": np.nanmean(np.abs(raw - median), axis=0).tolist(),
            "q10": np.nanquantile(raw, 0.1, axis=0).tolist(), "q90": np.nanquantile(raw, 0.9, axis=0).tolist()}


class Dataset:
    """Features, targets, starting guesses and the train/exam split of one instrument's M5 store.

    ``base`` [N, targets, 3] is where the network starts on each bar (the Rust model's guesses); without it, the
    guess without a brain on every bar."""

    def __init__(self, bars: np.ndarray, cfg: Config, stats: dict[str, list[float]] | None = None,
                 base: np.ndarray | None = None) -> None:
        f = features(bars)
        self.cfg, self.n = cfg, len(bars)
        self.x = f["x"]
        raw, self.unit = future_moves(f, cfg.horizon)
        self.valid = np.isfinite(raw) & np.isfinite(self.unit)[:, None]
        self.y = np.nan_to_num(raw).astype(np.float32)
        self.n_targets = cfg.horizon * 3
        self.offset = np.repeat(np.arange(1, cfg.horizon + 1), 3)      # target j looks this many bars ahead
        self.start, self.train_end, self.check_start, self.val_start = split(self.n, cfg.ctx, cfg.val_fraction)
        if self.train_end - self.start < cfg.ctx * 4:
            raise ValueError(f"terlalu sedikit bar ({self.n}) untuk ctx {cfg.ctx}")
        if stats is None:                                              # the brainless guess and its error, from training only
            stats = brainless_stats(raw[self.start:self.train_end])
        self.stats = stats
        if base is None:
            base = np.broadcast_to(np.stack([stats["q10"], stats["median"], stats["q90"]], -1), (self.n, self.n_targets, 3))
        self.base = np.ascontiguousarray(base, dtype=np.float32)

    def gather(self, starts: np.ndarray, masked_from: int | None = None, skip: int = 0
               ) -> tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor, np.ndarray]:
        """Features, targets, which targets count, starting guesses [B, ctx, targets, 3], and the bar numbers."""
        idx = starts[:, None] + np.arange(self.cfg.ctx)[None, :]
        ok = self.valid[idx].copy()                                     # [B, ctx, targets]
        if masked_from is not None:                                     # no target may look into the exam
            ok &= idx[..., None] + self.offset[None, None, :] < masked_from
        ok[:, :skip] = False
        return (torch.from_numpy(self.x[idx]), torch.from_numpy(self.y[idx]), torch.from_numpy(ok),
                torch.from_numpy(self.base[idx]), idx)

    def epoch(self, rng: np.random.Generator) -> list[np.ndarray]:
        """Batches of window starts that score every training bar once, tiled from a random offset, shuffled."""
        stride = self.cfg.ctx - SKIP
        starts = np.arange(self.start + int(rng.integers(0, stride)), self.train_end - self.cfg.ctx + 1, stride)
        rng.shuffle(starts)
        return [starts[i:i + self.cfg.batch] for i in range(0, len(starts), self.cfg.batch)]

    def windows(self, first: int, end: int) -> list[tuple[np.ndarray, np.ndarray]]:
        """Windows whose newest half covers bars first..end once (the older half is context only), with the first bar
        each one scores. A last window ends on bar end - 1, so the newest bars are scored too, and only once."""
        half, ctx = self.cfg.ctx // 2, self.cfg.ctx
        starts = np.arange(first - half, end - ctx + 1, half)
        if starts[-1] + ctx < end:
            starts = np.append(starts, end - ctx)
        scored_from = np.maximum(starts + half, np.r_[first, starts[:-1] + ctx])
        return [(starts[i:i + 64], scored_from[i:i + 64]) for i in range(0, len(starts), 64)]

    def val_windows(self) -> list[tuple[np.ndarray, np.ndarray]]:
        return self.windows(self.val_start, self.n)

    def check_windows(self) -> list[tuple[np.ndarray, np.ndarray]]:
        return self.windows(self.check_start, self.val_start)


# ── model ─────────────────────────────────────────────────────────────────────
class RMSNorm(nn.Module):
    def __init__(self, d: int, eps: float = 1e-6) -> None:
        super().__init__()
        self.eps, self.weight = eps, nn.Parameter(torch.ones(d))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return x * torch.rsqrt(x.pow(2).mean(-1, keepdim=True) + self.eps) * self.weight


def _rope(n: int, dim: int, base: float = 10000.0) -> tuple[torch.Tensor, torch.Tensor]:
    inv = 1.0 / base ** (torch.arange(0, dim, 2).float() / dim)
    ang = torch.outer(torch.arange(n).float(), inv)
    return ang.cos(), ang.sin()


def _apply_rope(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    a, b = x[..., 0::2], x[..., 1::2]
    return torch.stack([a * cos - b * sin, a * sin + b * cos], -1).flatten(-2)


class Block(nn.Module):
    def __init__(self, cfg: Config) -> None:
        super().__init__()
        d, self.h = cfg.d_model, cfg.heads
        hidden = int(math.ceil(8 * d / 3 / 64) * 64)
        self.n1, self.n2 = RMSNorm(d), RMSNorm(d)
        self.qkv, self.out = nn.Linear(d, 3 * d, bias=False), nn.Linear(d, d, bias=False)
        self.w1, self.w3, self.w2 = nn.Linear(d, hidden, bias=False), nn.Linear(d, hidden, bias=False), nn.Linear(hidden, d, bias=False)
        self.p = cfg.dropout
        self.drop = nn.Dropout(cfg.dropout)

    def forward(self, x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
        b, n, d = x.shape
        q, k, v = self.qkv(self.n1(x)).view(b, n, 3, self.h, d // self.h).permute(2, 0, 3, 1, 4)
        q, k = _apply_rope(q, cos, sin), _apply_rope(k, cos, sin)
        a = F.scaled_dot_product_attention(q, k, v, is_causal=True, dropout_p=self.p if self.training else 0.0)
        x = x + self.drop(self.out(a.transpose(1, 2).reshape(b, n, d)))
        y = self.n2(x)
        out: torch.Tensor = x + self.drop(self.w2(F.silu(self.w1(y)) * self.w3(y)))
        return out


class CandleGPT(nn.Module):
    """Gives [B, n, targets, 3]: the 10%, 50% and 90% guesses of each target, in ATR from the current close, as
    corrections (in brainless errors) added to the starting guesses ``base`` and put back in order."""

    # Buffers (register_buffer): typed here so the type checker knows they are tensors.
    cos: torch.Tensor
    sin: torch.Tensor
    scale: torch.Tensor
    brainless: torch.Tensor

    def __init__(self, cfg: Config, stats: dict[str, list[float]]) -> None:
        super().__init__()
        self.cfg = cfg
        d = cfg.d_model
        self.targets = cfg.horizon * 3
        self.inp = nn.Linear(N_FEATURES, d)
        self.drop = nn.Dropout(cfg.dropout)
        self.blocks = nn.ModuleList(Block(cfg) for _ in range(cfg.layers))
        self.norm = RMSNorm(d)
        self.head = nn.Linear(d, self.targets * 3)
        cos, sin = _rope(cfg.ctx, d // cfg.heads)
        self.register_buffer("cos", cos, persistent=False)
        self.register_buffer("sin", sin, persistent=False)
        self.register_buffer("scale", torch.tensor(stats["scale"], dtype=torch.float32))
        self.register_buffer("brainless", torch.tensor(np.stack([stats["q10"], stats["median"], stats["q90"]], -1),
                                                       dtype=torch.float32))
        for name, p in self.named_parameters():
            if p.dim() == 2:
                std = 0.02 / math.sqrt(2 * cfg.layers) if name.endswith(("out.weight", "w2.weight")) else 0.02
                nn.init.normal_(p, 0.0, std)
            elif name.endswith("bias"):
                nn.init.zeros_(p)
        nn.init.zeros_(self.head.weight)                    # start exactly at the starting guesses
        nn.init.zeros_(self.head.bias)

    def forward(self, x: torch.Tensor, base: torch.Tensor) -> torch.Tensor:
        b, n, _ = x.shape
        h = self.drop(self.inp(x))
        cos, sin = self.cos[:n], self.sin[:n]
        for block in self.blocks:
            h = block(h, cos, sin)
        out = self.head(self.norm(h)).view(b, n, self.targets, 3)
        q: torch.Tensor = torch.sort(base + self.scale[:, None] * out, dim=-1).values
        return q


def n_params(model: nn.Module) -> int:
    return sum(p.numel() for p in model.parameters())


def ratio_loss(q: torch.Tensor, y: torch.Tensor, ok: torch.Tensor, scale: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """The pinball loss of each quantile over the brainless error, and the middle guess's error ratio (for the log)."""
    e = (y.unsqueeze(-1) - q) / scale[:, None]                      # [B, n, T, 3]
    tau = torch.tensor(QUANTILES, dtype=q.dtype)
    pin = torch.maximum(tau * e, (tau - 1) * e) * torch.tensor(Q_WEIGHT, dtype=q.dtype)
    m = ok.to(q.dtype)
    count = m.sum().clamp(min=1)
    loss = (pin.sum(-1) * m).sum() / count / (0.5 * sum(Q_WEIGHT))
    ratio = (e[..., 1].abs() * m).sum() / count
    return loss, ratio


# ── exam ──────────────────────────────────────────────────────────────────────
@torch.no_grad()
def evaluate(model: nn.Module, data: Dataset, part: str = "exam") -> dict[str, Any]:
    """Closeness per candle ahead, next to the same score of the guess without a brain, on the exam or on the check
    bars (``part="check"``, whose targets never reach into the exam)."""
    was = model.training
    model.eval()
    hor, half, T = data.cfg.horizon, data.cfg.ctx // 2, data.n_targets  # noqa: N806
    base = torch.tensor(data.stats["median"], dtype=torch.float64)
    brainless = torch.tensor(np.stack([data.stats["q10"], data.stats["median"], data.stats["q90"]], -1), dtype=torch.float64)
    scale = torch.tensor(data.stats["scale"], dtype=torch.float64).clamp(min=1e-9)[:, None]
    tau, weight = torch.tensor(QUANTILES, dtype=torch.float64), torch.tensor(Q_WEIGHT, dtype=torch.float64)
    pins = {k: 0.0 for k in ("band", "band_b", "loss", "loss_b", "loss_r")}
    sums = {k: torch.zeros(T, dtype=torch.float64) for k in ("err", "err_b", "close", "close_b", "usd", "usd_b", "inband", "n")}
    per_k = {k: torch.zeros(hor, dtype=torch.float64) for k in ("iou", "iou_b", "hit", "dir_n", "ups", "n")}
    windows, masked_from = (data.val_windows(), None) if part == "exam" else (data.check_windows(), data.val_start)
    for starts, scored_from in windows:
        x, y, ok, start, idx = data.gather(starts, masked_from, skip=half)
        ok &= torch.from_numpy(idx >= scored_from[:, None])[..., None]
        q = model(x, start).double()
        y = y.double()
        unit = torch.nan_to_num(torch.from_numpy(data.unit[idx]))[..., None]
        m = ok.double()
        # Pinball loss in brainless errors (rust/src/candle/exam.rs), for the model, no brain and the starting guesses
        # (the Rust model, or no brain), whose score on these same windows is what the model has to beat.
        for key, guess in (("", q), ("_b", brainless), ("_r", torch.sort(start.double(), dim=-1).values)):
            e = (y.unsqueeze(-1) - guess) / scale
            pin = torch.maximum(tau * e, (tau - 1) * e)
            if key != "_r":
                pins["band" + key] += float(((pin[..., 0] + pin[..., 2]) * m).sum())
            pins["loss" + key] += float(((pin * weight).sum(-1) * m).sum())
        err, err_b = (q[..., 1] - y).abs(), (base - y).abs()
        for key, value in (("err", err), ("err_b", err_b), ("close", (1 - err).clamp(min=0)), ("close_b", (1 - err_b).clamp(min=0)),
                           ("usd", err * unit), ("usd_b", err_b * unit), ("inband", ((q[..., 0] <= y) & (y <= q[..., 2])).double())):
            sums[key] += (value * m).sum((0, 1))
        sums["n"] += m.sum((0, 1))
        mid, y3, b3 = q[..., 1].view(*q.shape[:2], hor, 3), y.view(*y.shape[:2], hor, 3), base.view(hor, 3)
        ok3 = ok.view(*ok.shape[:2], hor, 3).all(-1)
        lo_a, hi_a = y3[..., 2], y3[..., 1]
        for key, (lo_p, hi_p) in (("iou", (torch.minimum(mid[..., 2], mid[..., 0]), torch.maximum(mid[..., 1], mid[..., 0]))),
                                  ("iou_b", (b3[:, 2].expand_as(lo_a), b3[:, 1].expand_as(hi_a)))):
            inter = (torch.minimum(hi_p, hi_a) - torch.maximum(lo_p, lo_a)).clamp(min=0)
            union = (torch.maximum(hi_p, hi_a) - torch.minimum(lo_p, lo_a)).clamp(min=1e-9)
            per_k[key] += torch.where(ok3, inter / union, 0.0).sum((0, 1))
        moved = ok3 & (y3[..., 0] != 0)
        per_k["hit"] += (((mid[..., 0] > 0) == (y3[..., 0] > 0)) & moved).double().sum((0, 1))
        per_k["dir_n"] += moved.double().sum((0, 1))
        per_k["ups"] += ((y3[..., 0] > 0) & moved).double().sum((0, 1))
        per_k["n"] += ok3.double().sum((0, 1))
    model.train(was)
    n = sums["n"].clamp(min=1)
    mean = {k: (sums[k] / n).view(hor, 3) for k in sums if k != "n"}
    per_candle = []
    for k in range(hor):
        dn, cnt = max(1.0, float(per_k["dir_n"][k])), max(1.0, float(per_k["n"][k]))
        share = float(per_k["ups"][k]) / dn
        per_candle.append({
            "candle": k + 1,
            "closeness": round(100 * float(mean["close"][k].mean()), 2),
            "closeness_no_brain": round(100 * float(mean["close_b"][k].mean()), 2),
            "gain_points": round(100 * float(mean["close"][k].mean() - mean["close_b"][k].mean()), 3),
            "error_usd_close": round(float(mean["usd"][k, 0]), 3),
            "error_usd_close_no_brain": round(float(mean["usd_b"][k, 0]), 3),
            "range_overlap": round(100 * float(per_k["iou"][k]) / cnt, 2),
            "range_overlap_no_brain": round(100 * float(per_k["iou_b"][k]) / cnt, 2),
            "direction_hit": round(100 * float(per_k["hit"][k]) / dn, 2),
            "direction_majority": round(100 * max(share, 1 - share), 2),
            "band_80_hit": round(100 * float(mean["inband"][k, 0]), 1),
        })
    rel = float(sums["err"].sum() / sums["err_b"].sum())        # the model's error as a share of the brainless error
    edge = rel < 0.99 and per_candle[0]["gain_points"] > 0
    band = pins["band"] / max(pins["band_b"], 1e-12)
    band_edge = band <= BAND_EDGE
    lines = ", ".join(f"+{c['candle']}: {c['closeness']:.1f}% ({c['gain_points']:+.2f})" for c in per_candle[:3])
    return {"score": round(rel, 5), "edge": edge, "band_score": round(band, 5), "band_edge": band_edge,
            "loss": round(pins["loss"] / max(pins["loss_b"], 1e-12), 5),
            "start_loss": round(pins["loss_r"] / max(pins["loss_b"], 1e-12), 5),
            "closeness_avg": round(float(np.mean([c["closeness"] for c in per_candle])), 3),
            "gain_avg_points": round(float(np.mean([c["gain_points"] for c in per_candle])), 3),
            "per_candle": per_candle, "exam_bars": int(sums["n"][0]),
            "verdict": (f"{'LEBIH DEKAT' if edge else 'belum lebih dekat'} dari tebakan tanpa otak: error {rel:.2%} "
                        f"dari error tanpa otak; kedekatan {lines} poin vs tanpa otak; pita 10-90%: {band:.2%} dari tanpa otak"
                        f"{' (teruji)' if band_edge else ''}")}


# ── training ──────────────────────────────────────────────────────────────────
def run_dir(instrument: str, size: str) -> Path:
    return RUNS / f"{instrument}-{size}"


def split(n: int, ctx: int, val_fraction: float) -> tuple[int, int, int, int]:
    """Where training starts and ends, and where the check and the exam start, for ``n`` bars."""
    start = WARMUP_BARS
    exam_bars = max(ctx, int((n - start) * val_fraction))
    val_start = n - exam_bars                                        # the exam: scored, never chosen on
    check_start = val_start - exam_bars                              # the check: where versions are compared
    return start, check_start - ctx, check_start, val_start         # a gap of one window between train and check


def train_bars(status: dict[str, Any]) -> int | None:
    """How many bars a run learns from: written by the trainer, else worked out from its bar count and settings."""
    if status.get("train_bars"):
        return int(status["train_bars"])
    cfg = status.get("config") or {}
    if not (status.get("bars") and cfg.get("ctx") and cfg.get("val_fraction")):
        return None
    start, end, _, _ = split(int(status["bars"]), int(cfg["ctx"]), float(cfg["val_fraction"]))
    return max(0, end - start)


def _pct(x: float) -> str:
    return f"{100 * x:.3f}".replace(".", ",") + "%"


def tell(text: str) -> None:
    """One message to the owner's Telegram about a run (the trainer inherits the token from the server's .env).
    Never stops training: a failure is printed to the log. CANDLE_TELEGRAM=0 keeps the trainer quiet."""
    if os.getenv("CANDLE_TELEGRAM", "1").strip().lower() in {"0", "off", "false", "no"}:
        return
    try:
        import asyncio

        from brain.agent.team_outputs import send_telegram

        asyncio.run(send_telegram(text))
    except Exception as exc:  # noqa: BLE001 - no Telegram, no network: the run goes on
        print(f"[candle_lm] kabar Telegram tidak terkirim: {exc}", flush=True)


class News:
    """What a run tells the owner: the best version moving ahead of or behind its starting model on the same exam
    bars (what decides which model the panel serves), a real gain while ahead, and the end of the run."""

    def __init__(self, title: str, start_name: str, exam: dict[str, Any] | None) -> None:
        self.title, self.start_name = title, start_name
        self.ahead = self._ahead(exam)
        self.told = float((exam or {}).get("loss", 1.0))

    @staticmethod
    def _ahead(exam: dict[str, Any] | None) -> bool:
        return exam is not None and float(exam["loss"]) < float(exam.get("start_loss", 1.0))

    def _versus(self, exam: dict[str, Any]) -> str:
        return f"ujian {_pct(exam['loss'])} vs {self.start_name} {_pct(exam.get('start_loss', 1.0))} di bar yang sama"

    def best(self, epoch: int, exam: dict[str, Any]) -> str | None:
        ahead, loss = self._ahead(exam), float(exam["loss"])
        text = None
        if ahead and not self.ahead:
            text = f"{self.title}: versi terbaik baru (epoch {epoch}) mengalahkan {self.start_name}. {self._versus(exam)}."
        elif self.ahead and not ahead:
            text = (f"{self.title}: versi terbaik baru (epoch {epoch}) dipilih di data cek, tapi di ujian kalah dari "
                    f"{self.start_name}: {self._versus(exam)}. Panel kembali ke model yang ujiannya lebih baik.")
        elif ahead and loss <= self.told - NEWS_GAIN:
            text = f"{self.title}: makin baik (epoch {epoch}). {self._versus(exam)}."
        self.ahead = ahead
        if text:
            self.told = loss
        return text

    def end(self, epoch: int, why: str, best_epoch: int, exam: dict[str, Any] | None) -> str:
        found = f" Versi terbaik: epoch {best_epoch}, {self._versus(exam)}." if exam else ""
        return f"{self.title} berhenti di epoch {epoch} ({why}).{found}"


def trim_epoch_log(path: Path, max_bytes: int = LOG_MAX_BYTES, recent: int = LOG_RECENT, older: int = LOG_OLDER) -> bool:
    """Keeps log.jsonl bounded on a run of many epochs: the last ``recent`` epochs whole, ``older`` earlier ones spread
    evenly (the lab's chart keeps its shape) plus up to ``older`` earlier best epochs, and the per-candle detail of the
    last 20 bests only.
    Written atomically; True when it was thinned."""
    try:
        if path.stat().st_size <= max_bytes:
            return False
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    head, tail = lines[:-recent] if recent else lines, lines[-recent:] if recent else []
    every = max(1, math.ceil(len(head) / max(1, older)))
    rows: list[tuple[int, str, bool]] = []
    for i, line in enumerate(head):
        try:
            rows.append((i, line, bool(json.loads(line).get("best"))))
        except ValueError:
            continue                                                 # a line cut off by a crash
    best_kept = {i for i, _, best in rows if best}
    best_kept = set(sorted(best_kept)[-older:]) if older else set()  # the newest older bests; the rest thin like any
    kept = [line for i, line, _ in rows if i in best_kept or i % every == 0]
    out, bests = [], 0
    for line in reversed(kept + tail):
        if '"per_candle"' in line:
            bests += 1
            if bests > 20:
                with contextlib.suppress(ValueError):
                    row = json.loads(line)
                    row.pop("per_candle", None)
                    line = json.dumps(row)
        out.append(line)
    tmp = path.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(reversed(out)) + "\n", encoding="utf-8")
    tmp.replace(path)
    return True


def trim_text_log(stream: Any, path: Path, max_bytes: int = TEXT_LOG_MAX_BYTES, keep: int = TEXT_LOG_KEEP_BYTES) -> bool:
    """When this process prints into ``path`` (the lab starts the trainer with its output there) and the file passed
    ``max_bytes``, keeps the last ``keep`` bytes from a line start, in place: the output was opened for appending, so
    the next line lands at the new end. True when it was cut."""
    try:
        stream.flush()
        mine = os.fstat(stream.fileno())
        if not os.path.samestat(mine, os.stat(path)) or mine.st_size <= max_bytes:
            return False
        with open(path, "r+b") as f:
            f.seek(-keep, os.SEEK_END)
            rest = f.read()
            rest = rest[rest.find(b"\n") + 1:]
            f.seek(0)
            f.write(rest)
            f.truncate()
    except (OSError, ValueError, AttributeError):
        return False                                                 # not a file, closed, or gone: nothing to keep small
    return True


def _lr(cfg: Config, step: int, scale: float) -> float:
    return cfg.lr * scale * min(1.0, (step + 1) / cfg.warmup_steps)


def _save(path: Path, payload: dict[str, Any]) -> None:
    tmp = path.with_suffix(".tmp")
    torch.save(payload, tmp)
    tmp.replace(path)


def _load_bars(symbol: str, sync: bool) -> tuple[np.ndarray, dict[str, Any]]:
    report = m5store.sync(symbol) if sync else {}
    bars = np.array(m5store.load(symbol), dtype=np.float64)
    if len(bars) == 0:
        raise SystemExit("gudang M5 kosong: jalankan  python -m addons.trading.quant.m5store XAUUSD")
    return bars, report


def _optimizer(model: nn.Module, cfg: Config) -> torch.optim.Optimizer:
    decay = [p for p in model.parameters() if p.dim() >= 2]
    rest = [p for p in model.parameters() if p.dim() < 2]
    return torch.optim.AdamW([{"params": decay, "weight_decay": cfg.weight_decay}, {"params": rest, "weight_decay": 0.0}],
                             lr=cfg.lr, betas=(0.9, 0.95))


def _ema_fn(decay: float) -> Any:
    """An EMA whose decay grows from 0.1 to ``decay``, so the average follows the model from the first steps."""
    def avg(averaged: torch.Tensor, current: torch.Tensor, n: torch.Tensor) -> torch.Tensor:
        d = min(decay, (1 + float(n)) / (10 + float(n)))
        return d * averaged + (1 - d) * current
    return avg


def _rust_start(instrument: str, folder: Path, threads: int) -> bool:
    """Copies the Rust model a new run starts from into ``folder`` (base.json) with its out-of-fold guesses
    (base_oof.f32), training or making them first when missing; False when Rust is not available."""
    from addons.trading.quant import candle_boost

    try:
        if not candle_boost.model_path(instrument).exists():
            candle_boost.train(instrument, sync=False)
        print("[candle_lm] tebakan Rust out-of-fold: tiap bar ditebak pohon yang tidak pernah melihatnya "
              "(sekali per model Rust, bisa belasan menit)", flush=True)
        oof = candle_boost.out_of_fold(instrument, threads)
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        print(f"[candle_lm] model Rust tidak tersedia ({exc}): mulai dari tebakan tanpa otak", flush=True)
        return False
    shutil.copyfile(candle_boost.model_path(instrument), folder / "base.json")
    shutil.copyfile(oof, folder / "base_oof.f32")
    shutil.copyfile(oof.with_suffix(".json"), folder / "base_oof.json")
    return True


def _print_exam(exam: dict[str, Any], every: int = 1) -> None:
    print("   candle | dekat   tanpa otak  selisih | error $ tanpa otak | range  tanpa otak | arah  mayoritas | pita80", flush=True)
    for c in exam["per_candle"][::every]:
        print(f"   +{c['candle']:<6} | {c['closeness']:5.1f}%  {c['closeness_no_brain']:5.1f}%  {c['gain_points']:+6.2f} | "
              f"{c['error_usd_close']:6.2f}  {c['error_usd_close_no_brain']:6.2f}   | {c['range_overlap']:5.1f}% {c['range_overlap_no_brain']:5.1f}%"
              f"      | {c['direction_hit']:5.1f}% {c['direction_majority']:5.1f}% | {c['band_80_hit']:5.1f}%", flush=True)


def train(symbol: str = "XAUUSD", size: str = "base", hours: float = 0.0, epochs: int = 0, threads: int = 0,
          fresh: bool = False, seed: int = 0, compile_model: bool | None = None, overrides: dict[str, Any] | None = None) -> None:
    name = m5store.instrument(symbol)
    folder = run_dir(name, size)
    folder.mkdir(parents=True, exist_ok=True)
    threads = _go_light(threads)
    torch.manual_seed(seed)
    best_path = folder / "best.pt"
    for leftover in folder.glob("*.tmp"):                            # a save cut off half way
        leftover.unlink(missing_ok=True)
    if fresh:                                                        # from zero: the old run leaves nothing behind
        for old in folder.iterdir():
            if old.is_dir() and old.name.startswith("old-"):
                shutil.rmtree(old, ignore_errors=True)
            elif old.name in ("last.pt", "best.pt", "log.jsonl", "status.json"):
                old.unlink(missing_ok=True)
    state = None if fresh or not best_path.exists() else torch.load(best_path, weights_only=False)
    if state and state["config"].get("arch") != ARCH:
        raise SystemExit(f"checkpoint di {folder} dari desain model lama: tambahkan --fresh untuk mulai ulang")
    saved, settings_mtime = read_settings(folder)
    if state:                                                        # weights kept: the shape stays, the rest may change
        cfg = Config(**{**state["config"], **{k: saved[k] for k in (*LIVE_KEYS, *RESTART_KEYS) if k in saved},
                        **{k: v for k, v in (overrides or {}).items() if k not in FRESH_KEYS}})
    else:
        cfg = make_config(size, **{k: saved[k] for k in (*LIVE_KEYS, *RESTART_KEYS, *FRESH_KEYS) if k in saved},
                          **(overrides or {}))
    _take_control(folder)                                            # a request left over from an earlier run
    bars, report = _load_bars(name, sync=True)
    base_file, oof_file = folder / "base.json", folder / "base_oof.f32"
    if state is None:                                                # from zero: start at the current Rust model
        for old in (base_file, oof_file, oof_file.with_suffix(".json")):
            old.unlink(missing_ok=True)
        _rust_start(name, folder, threads)
    use_base = base_file.exists() if state is None else state.get("base") == "boost"
    if use_base and not (base_file.exists() and oof_file.exists()):
        raise SystemExit(f"base.json atau base_oof.f32 hilang di {folder}: tambahkan --fresh untuk mulai ulang")

    def start_guesses(new_bars: np.ndarray) -> np.ndarray | None:
        from addons.trading.quant import candle_boost

        return candle_boost.base_guesses(new_bars, base_file, oof_file) if use_base else None

    if state:
        stats = state["stats"]
    elif use_base:
        from addons.trading.quant import candle_boost

        stats = candle_boost.stats(base_file)
    else:
        stats = None
    data = Dataset(bars, cfg, stats, start_guesses(bars))
    model = CandleGPT(cfg, data.stats)
    ema = AveragedModel(model, avg_fn=_ema_fn(cfg.ema_decay), use_buffers=True)
    opt = _optimizer(model, cfg)
    step, epoch, best, lr_scale, bad, restarts = 0, 0, float("inf"), 1.0, 0, 0
    best_state: dict[str, torch.Tensor] | None = None
    best_exam: dict[str, Any] | None = None
    best_at = (0, 0)                                                 # epoch and step of the best version
    if state:                                                        # resume from the most accurate version
        model.load_state_dict(state["model"])
        ema.module.load_state_dict(state["model"])
        best_state = {k: v.detach().clone() for k, v in state["model"].items()}
        best_exam = evaluate(ema.module, data)                       # scored again: the windows move with new bars
        best = evaluate(ema.module, data, "check")["loss"]
        run: dict[str, Any] = {}
        with contextlib.suppress(OSError, ValueError):
            run = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        epoch = int(run.get("epoch") or state.get("epoch") or 0)
        step = int(run.get("step") or state.get("step") or 0)
        lr_scale, restarts = float(run.get("lr_scale") or 1.0), int(run.get("restarts") or 0)
        best_at = (int(state.get("epoch") or 0), int(state.get("step") or 0))
    rng = np.random.default_rng(seed + epoch)
    news = News(f"Training GPT {size} ({name})", "Rust" if use_base else "tanpa otak", best_exam)
    if compile_model is None:
        compile_model = cfg.size in ("large", "xl")
    forward: Any = model
    if compile_model:
        try:
            forward = torch.compile(model)
        except Exception as exc:  # noqa: BLE001 - compiling is only for speed
            print(f"[candle_lm] torch.compile gagal, jalan tanpa compile: {exc}", flush=True)
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    steps_per_epoch = len(data.epoch(np.random.default_rng(0)))
    applied: list[str] = []
    print(f"[candle_lm] {name} {size}: {n_params(model) / 1e6:.2f}M parameter, ctx {cfg.ctx}, {data.n} bar M5 "
          f"({report.get('first')} .. {report.get('last')}), latih {data.train_end - data.start} bar, "
          f"cek {data.val_start - data.check_start} bar, ujian {data.n - data.val_start} bar, "
          f"{steps_per_epoch} langkah/epoch, {threads} thread; {'lanjut dari epoch ' + str(epoch) if state else 'mulai dari nol'}, "
          f"titik mulai: {'model Rust' if use_base else 'tebakan tanpa otak'}", flush=True)

    stop = {"now": False}

    def _stop(*_: Any) -> None:
        stop["now"] = True
        print("[candle_lm] berhenti, menyimpan...", flush=True)

    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    deadline = time.time() + hours * 3600 if hours > 0 else float("inf")
    start_epoch = epoch
    synced_at = best_saved_at = time.time()
    best_dirty = state is not None                                   # resumed: best.pt gets the exam scored again above
    last_table = -10**9

    def save_best(exam: dict[str, Any]) -> None:
        _save(best_path, {"config": asdict(cfg), "stats": data.stats, "model": best_state, "epoch": best_at[0], "step": best_at[1],
                          "exam": exam, "instrument": name, "bars": data.n, "base": "boost" if use_base else "none"})

    def rebase(new_bars: np.ndarray) -> None:
        """New bars move the check and the exam forward: score the best weights again so 'better' still means better."""
        nonlocal data, best, best_exam, best_dirty
        data = Dataset(new_bars, cfg, data.stats, start_guesses(new_bars))
        if best_state is not None:
            probe = copy.deepcopy(ema.module)
            probe.load_state_dict(best_state)
            best, best_exam = evaluate(probe, data, "check")["loss"], evaluate(probe, data)
            best_dirty = True                                        # best.pt carries the exam of the new windows

    if best_state is None:                                           # from zero: the starting point is the first best
        best_exam = evaluate(ema.module, data)
        best, best_dirty = evaluate(ema.module, data, "check")["loss"], True
        best_state = {k: v.detach().clone() for k, v in ema.module.state_dict().items()}
        print(f"[candle_lm] epoch 0 (titik mulai): {best_exam['verdict']}", flush=True)
    model.train()
    while not stop["now"] and time.time() < deadline and (epochs <= 0 or epoch - start_epoch < epochs):
        if time.time() - synced_at > SYNC_EVERY_S:
            synced_at = time.time()
            with contextlib.suppress(Exception):
                new_bars, rep = _load_bars(name, sync=True)
                if len(new_bars) != data.n:
                    rebase(new_bars)
                    print(f"[candle_lm] data baru: {rep.get('added', 0)} bar ditambah, total {data.n}", flush=True)
        began, losses, ratios = time.time(), [], []
        for starts in data.epoch(rng):
            if stop["now"] or time.time() >= deadline:
                break
            for group in opt.param_groups:
                group["lr"] = _lr(cfg, step, lr_scale)
            x, y, ok, start, _ = data.gather(starts, data.train_end, skip=SKIP)
            if cfg.mirror > 0:
                flip = torch.rand(x.shape[0]) < cfg.mirror
                if flip.any():
                    xm, ym, sm = mirror(x[flip], y[flip], start[flip], cfg.horizon)
                    x, y, start = x.clone(), y.clone(), start.clone()
                    x[flip], y[flip], start[flip] = xm, ym, sm
            x = x + cfg.input_noise * torch.randn_like(x)
            loss, ratio = ratio_loss(forward(x, start), y, ok, model.scale)
            opt.zero_grad(set_to_none=True)
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            opt.step()
            ema.update_parameters(model)
            losses.append(loss.item())
            ratios.append(ratio.item())
            step += 1
        if not losses:
            break
        epoch += 1
        train_ratio = float(np.mean(ratios))
        check, exam = evaluate(ema.module, data, "check"), evaluate(ema.module, data)
        gap = check["score"] - train_ratio                         # how much worse on bars it did not learn from
        improved = check["loss"] < best and gap <= MAX_GAP          # all three guesses, and not learnt by heart
        if improved:
            best, bad, best_exam, best_dirty = check["loss"], 0, exam, True
            best_at = (epoch, step)
            best_state = {k: v.detach().clone() for k, v in ema.module.state_dict().items()}
            message = news.best(epoch, exam)
            if message:
                tell(message)
        else:
            bad += 1
        note = ""
        if bad >= cfg.patience and best_state is not None:          # going nowhere: back to the best, slower
            lr_scale, bad = lr_scale / 2, 0
            model.load_state_dict(best_state)
            ema.module.load_state_dict(best_state)
            opt = _optimizer(model, cfg)
            note = f" | kembali ke versi terbaik, LR x{lr_scale:g}"
            if lr_scale < cfg.min_lr_scale:                         # stuck at the slowest rate: a new path from the best
                lr_scale, restarts = 1.0, restarts + 1
                note = f" | mentok: mulai lagi dari versi terbaik dengan LR penuh (ke-{restarts})"
        cmd = _take_control(folder)
        if cmd == "reset_lr":
            lr_scale, bad = 1.0, 0
            note += " | LR kembali penuh (dari panel)"
        elif cmd == "save" and best_exam is not None:
            best_dirty, best_saved_at = True, 0.0
        saved, mtime = read_settings(folder)
        if mtime and mtime != settings_mtime:
            settings_mtime = mtime
            changed = _apply_live(cfg, model, ema, saved)
            if changed:
                for group in opt.param_groups[:1]:
                    group["weight_decay"] = cfg.weight_decay
                applied = changed
                note += " | setelan baru: " + ", ".join(changed)
        row = {"epoch": epoch, "step": step, "lr": round(_lr(cfg, step, lr_scale), 8), "train_ratio": round(train_ratio, 5),
               "check_score": check["score"], "check_band": check["band_score"], "check_loss": check["loss"],
               "gap": round(gap, 5),
               "train_loss": round(float(np.mean(losses)), 5), "seconds": round(time.time() - began, 2), "bars": data.n,
               **{k: v for k, v in exam.items() if k != "per_candle"}, "best": improved, "at": time.strftime("%Y-%m-%d %H:%M:%S")}
        with open(folder / "log.jsonl", "a", encoding="utf-8") as out:
            out.write(json.dumps({**row, **({"per_candle": exam["per_candle"]} if improved else {})}) + "\n")
        trim_epoch_log(folder / "log.jsonl")
        trim_text_log(sys.stdout, log_file("candle_lm.log"))
        if best_dirty and best_exam is not None and (time.time() - best_saved_at > SAVE_BEST_EVERY_S or note):
            save_best(best_exam)
            best_dirty, best_saved_at = False, time.time()
        (folder / "status.json").write_text(json.dumps({**row, "per_candle": exam["per_candle"],
                                                        "best_score": (best_exam or {}).get("score"),
                                                        "best_loss": (best_exam or {}).get("loss"), "best_check": round(best, 5),
                                                        "max_gap": MAX_GAP,
                                                        "base": "boost" if use_base else "none",
                                                        "best_exam": best_exam, "params": n_params(model), "size": size,
                                                        "train_bars": data.train_end - data.start,
                                                        "lr_scale": lr_scale, "restarts": restarts, "running": True,
                                                        "config": asdict(cfg), "threads": threads, "pid": os.getpid(),
                                                        "started_at": started_at, "steps_per_epoch": len(data.epoch(np.random.default_rng(0))),
                                                        "best_at": {"epoch": best_at[0], "step": best_at[1]},
                                                        "applied": applied, "settings_mtime": settings_mtime,
                                                        "limit": {"hours": hours, "epochs": epochs,
                                                                  "deadline": None if deadline == float("inf") else deadline,
                                                                  "start_epoch": start_epoch}}, indent=1),
                                            encoding="utf-8")
        print(f"[candle_lm] epoch {epoch} | latih: error {train_ratio:.2%} dari tanpa otak | cek: {check['score']:.2%}, "
              f"total {check['loss']:.2%}, selisih cek-latih {gap:+.3f}{' (terlalu hafal)' if gap > MAX_GAP else ''} | "
              f"ujian: {exam['score']:.2%}, "
              f"pita {exam['band_score']:.2%}, total {exam['loss']:.2%}, "
              f"kedekatan {exam['closeness_avg']:.2f}% ({exam['gain_avg_points']:+.3f} poin)"
              f"{' ★ terbaik' if improved else ''}{note} [{row['seconds']:.1f}s]", flush=True)
        if (improved and epoch - last_table >= 20) or epoch % 100 == 0:
            _print_exam(exam, every=1 if improved else 3)
            last_table = epoch
    if best_dirty and best_exam is not None:
        save_best(best_exam)
    with contextlib.suppress(OSError, ValueError):
        status_now = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        (folder / "status.json").write_text(json.dumps({**status_now, "running": False}, indent=1), encoding="utf-8")
    print("[candle_lm] tersimpan:", folder, flush=True)
    why = ("dihentikan" if stop["now"] else "batas waktu tercapai" if time.time() >= deadline
           else "jumlah epoch tercapai")
    tell(news.end(epoch, why, best_at[0], best_exam))


# ── forecast ──────────────────────────────────────────────────────────────────
def load_model(symbol: str = "XAUUSD", size: str = "base") -> tuple[CandleGPT, dict[str, Any]]:
    folder = run_dir(m5store.instrument(symbol), size)
    path = folder / "best.pt"
    if not path.exists():
        raise FileNotFoundError(f"belum ada model di {folder}: latih dulu")
    state = torch.load(path, weights_only=False)
    if state["config"].get("arch") != ARCH:
        raise FileNotFoundError(f"model di {folder} dari desain lama: latih ulang dengan --fresh")
    model = CandleGPT(Config(**state["config"]), state["stats"])
    model.load_state_dict(state["model"])
    model.eval()
    return model, state


@torch.no_grad()
def forecast(symbol: str = "XAUUSD", size: str = "base", sync: bool = True) -> dict[str, Any]:
    """The next ``horizon`` candles from the store's newest bars."""
    model, state = load_model(symbol, size)
    bars, _ = _load_bars(symbol, sync=sync)
    result: dict[str, Any] = predict(model, state, bars)  # Any without torch installed
    return result


@torch.no_grad()
def predict(model: CandleGPT, state: dict[str, Any], bars: np.ndarray) -> dict[str, Any]:
    """The next ``horizon`` candles after ``bars`` ([N, 6] t,o,h,l,c,v M5, oldest first): the middle guess and the 10-90%
    band of each price, the same in ATR (``quantiles_atr``: per candle [close, high, low] x [10%, 50%, 90%]), and the exam."""
    from addons.trading.quant import candle_boost

    cfg = model.cfg
    if len(bars) < cfg.ctx + WARMUP_BARS:
        raise ValueError(f"butuh {cfg.ctx + WARMUP_BARS} bar M5, baru ada {len(bars)}")
    tail = bars[-(cfg.ctx + WARMUP_BARS):]
    f = features(tail)
    start = model.brainless.expand(1, cfg.ctx, -1, -1).clone()    # only the newest bar's start matters
    if state.get("base") == "boost":
        base_file = run_dir(str(state.get("instrument")), cfg.size) / "base.json"
        found = candle_boost.guesses(base_file, tail)
        start[0, -1] = torch.tensor(found["quantiles"], dtype=torch.float32)
    q = model(torch.from_numpy(f["x"][-cfg.ctx:]).unsqueeze(0), start)[0, -1].double()   # [targets, 3]
    close = float(tail[-1, 4])
    prev = tail[-ATR_N - 1:-1, 4]
    atr = float((np.maximum(tail[-ATR_N:, 2], prev) - np.minimum(tail[-ATR_N:, 3], prev)).mean() / close)
    return candle_boost.package(q.tolist(), int(tail[-1, 0]), close, atr, state.get("exam") or {},
                                {"instrument": state.get("instrument"), "size": cfg.size, "epoch": state.get("epoch")})


def status(symbol: str = "XAUUSD", size: str = "base") -> dict[str, Any]:
    folder = run_dir(m5store.instrument(symbol), size)
    with contextlib.suppress(OSError, ValueError):
        data = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    return {"running": False, "note": f"belum ada run di {folder}"}


def main() -> None:
    ap = argparse.ArgumentParser(prog="candle_lm", description="Model transformer candle M5")
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("train")
    t.add_argument("--symbol", default="XAUUSD")
    t.add_argument("--size", default="base", choices=list(SIZES))
    t.add_argument("--hours", type=float, default=0.0, help="0 = sampai dihentikan")
    t.add_argument("--epochs", type=int, default=0, help="0 = tanpa batas")
    t.add_argument("--threads", type=int, default=0, help=f"0 = {DEFAULT_THREADS} thread (atau CANDLE_LM_THREADS); 2 = ringan")
    t.add_argument("--no-mirror", action="store_true", help="tanpa sampel cermin (naik jadi turun)")
    t.add_argument("--compile", dest="compile", action="store_true", default=None, help="paksa torch.compile (default: hanya large/xl)")
    t.add_argument("--no-compile", dest="compile", action="store_false", help="jangan pakai torch.compile")
    t.add_argument("--fresh", action="store_true", help="mulai dari nol (file lama dihapus)")
    for cmd in ("forecast", "status"):
        p = sub.add_parser(cmd)
        p.add_argument("--symbol", default="XAUUSD")
        p.add_argument("--size", default="base", choices=list(SIZES))
        p.add_argument("--json", action="store_true")
    a = ap.parse_args()
    if a.cmd == "train":
        try:
            train(a.symbol, a.size, a.hours, a.epochs, a.threads, a.fresh, compile_model=a.compile,
                  overrides={"mirror": 0.0} if a.no_mirror else None)
        except Exception as exc:
            tell(f"Training GPT {a.size} ({a.symbol}) gagal: {type(exc).__name__}: {str(exc)[:300]}. "
                 "Lihat log di Lab model.")
            raise
        return
    if a.cmd == "forecast":
        out = forecast(a.symbol, a.size)
        if a.json:
            print(json.dumps(out, indent=1, ensure_ascii=False))
            return
        print(f"{out['instrument']} {out['size']} epoch {out['epoch']}  close {out['close']}  ATR ${out['atr_price']}")
        print(f"ujian: {out['exam'].get('verdict')}")
        print(" candle | open      high      low       close     (10%-90%)            naik | dekat di ujian (tanpa otak)")
        for c in out["candles"]:
            print(f"  +{c['candle']:<4} | {c['open']:<9} {c['high']:<9} {c['low']:<9} {c['close']:<9} "
                  f"({c['close_p10_p90'][0]}-{c['close_p10_p90'][1]})  {c['p_up']:.0%} | "
                  f"{c['exam_closeness']}% ({c['exam_no_brain']}%)")
        return
    st = status(a.symbol, a.size)
    if a.json or "per_candle" not in st:
        print(json.dumps(st, indent=1, ensure_ascii=False))
        return
    state = "jalan" if st.get("running") else "berhenti"
    print(f"epoch {st['epoch']} ({state}, mulai ulang {st.get('restarts') or 0} kali) | ujian terbaik: error total "
          f"{st.get('best_loss', 0):.2%} dari tanpa otak, tengah {st.get('best_score', 0):.2%}")
    best = st.get("best_exam") or st
    print(f"versi terbaik: {best.get('verdict')}")
    _print_exam(best)


if __name__ == "__main__":
    main()
