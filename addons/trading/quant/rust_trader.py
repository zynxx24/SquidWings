"""The Rust trading learner: which of the 24 plans to take, chosen by the profit it made on dates it never trained on.

The numpy brain learns to guess whether a plan hits its target (log loss), and the candle model forecasts price. Neither is graded
by money while it learns. This learner is: ``squidwings trade fit`` (rust/src/trade) fits trees to each plan's result in ATR, tries a
small grid of settings on walk-forward folds (train before a date, trade the weeks after it, one position at a time, the result
of every plan after the spread), keeps the setting whose pooled trades are worth the most at their lower confidence bound, and sits
the exam (the newest 15% of the rows, never shown to a fold) once. The live model is that setting trained on every row.

What the panel may believe:

* ``trusted`` needs the exam to pay (at least 20 trades, a positive total, t >= 1, still positive with 0.05 ATR more cost per trade),
  at least half of the walk-forward folds that traded to pay, the average to beat random entries, and the total to beat the one
  fixed plan that paid best on the training rows (in a falling market that is "always sell": a model that cannot beat it adds
  nothing). It is not a proof of a live edge, so the exam also lists what always buying, always selling and a fixed plan earned.
* The columns are the memory's, plus ``pay_buy_*`` and ``pay_sell_*`` (how the reference buy and sell paid over the last rows
  whose outcomes were finished, nothing from the future), minus the ones that only say WHEN until the history spans three years.
* ``forward`` is the saved model traded over the rows decided after its training ended: a test that grows by itself while the EA
  streams, the only number here that is truly out of sample. Every retraining archives its segment in ``forward_log``.
* The ratio: the owner wants 10 trades with at most 3 lost (a win share of 70%, ``TRADING_RUST_WIN_RATIO``). The learner has a second
  head that says how likely a plan is to pay (calibrated on rows it did not train on), the search asks the calls for that chance
  (``pmin``) and measures the share of trades that paid on every walk-forward date, and ``trusted`` also needs the exam to keep it.
  The report says what the model expected to win next to what it won, so a model that is too sure of itself shows.
* The candle AI joins as columns (``candle_features``: its band for the next hour, scaled to the row's ATR), and the setting without
  them is tried beside it: the walk-forward money decides, and ``model.candle`` says which one is live.
* The search never stops (``always``, on unless ``TRADING_RUST_ALWAYS=off`` or paused on the panel): every quarter hour, while the
  machine is quiet, one round asks ``fit`` for the grid, a dozen settings drawn at random (another dozen each round) and the setting
  that is trading now, all on the same folds. The trading setting stays unless a rival clearly beats it, and while it keeps winning
  its model is only trained again on the newest rows every couple of hours. A model is not trusted because a round got lucky: the
  more different settings were tested on (nearly) the same exam, the higher the t that exam must reach (``t_bar``), and the fits keep
  one seed so asking again with another seed is not a way to roll the exam again. ``status.json`` keeps the rounds and which
  settings won them.

Files per symbol and timeframe, in ``data/rust_trader/<SYMBOL>-<TF>/``: ``model.json`` (the Rust model; it carries its own setting,
so a refit needs nothing else), ``report.json`` (the last search), ``status.json``. Switch off with ``TRADING_RUST_PNL=off``.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from statistics import NormalDist
from typing import Any

import numpy as np

from addons.trading.quant import brain as brain_mod
from addons.trading.quant import candle_features, cycles, memory, neural
from brain.utils.logger import get_logger
from brain.utils.platform_compat import low_priority_kwargs

logger = get_logger(__name__)
FOLDER = Path(os.getenv("TRADING_RUST_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "rust_trader")
FRAMES = ("M15", "H1")                 # the timeframes worked on unless TRADING_RUST_SET names others
MIN_ROWS = 1500                        # rows with finished outcomes before a search is worth trying
SEARCH_EVERY_S = 7 * 86400.0           # a full search again after this long
RETRY_S = 3600.0                       # after a try (kept, refused or failed) the next one waits this long
REFIT_EVERY_S = 6 * 3600.0
REFIT_MIN_BARS = 12                    # bars of the timeframe that must have closed since the model's last row
SEARCH_TIMEOUT_S = 3600
REFIT_TIMEOUT_S = 900
FORWARD_TTL_S = 300.0
LIVE_RETRY_S = 30.0                    # a view that could not be made is asked for again after this long, not at every poll (4 s)
MIN_EXAM_TRADES = 20
MIN_T_STAT = 1.0
DEFAULT_RATIO = 0.70                   # 10 trades, at most 3 lost
BLOCK_TRADES = 10
MIN_FORWARD_TRADES = 10                # fewer forward trades say nothing about a model losing
LOG_KEEP = 30
FORWARD_KEEP = 200
EXPLORE_EVERY_S = 900.0                # a search that never stops: one round this long after the last try (one M15 bar)
EXPLORE_EXTRA = 12                     # settings drawn at random beside the grid in every round (a new draw each round)
EXPLORE_REFIT_S = 2 * 3600.0           # the setting that keeps winning has its model trained again on the newest rows after this long
SAME_STATE_ROUNDS = 8                  # rounds on rows that did not change (the market is shut); then the next waits IDLE_GAP_S
IDLE_GAP_S = 4 * 3600.0
ROUND_LOG_KEEP = 40
CHAMPION_KEEP_S = 60 * 86400.0         # a setting that has not won for this long leaves the tally
EXAM_OVERLAP = 0.5                     # settings whose exam overlapped this one by this share were tested on (nearly) the same exam
DEFAULT_LOTS = 0.01
MODES = ("auto", "search", "refit", "explore")
TRAIL_WINDOWS = (100, 400, 1500)       # rows over which the reference plans' recent results are averaged
TRAIL_MIN_ROWS = 20                    # fewer finished rows than this: the column says 0 (nothing known yet)
SLOW_YEARS = 3.0                       # calendar columns that only say WHEN need this many years before they may be read
# the sets of columns a setting may read: the plain candle measurements, and the optional groups left out of each
# (label, optional groups left out, whether the candle AI's columns are read)
VARIANTS: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    ("semua", (), True), ("tanpa candle", (), False), ("polos", tuple(brain_mod.GROUPS), False),
    ("tanpa makro", ("harian", "makro"), False))

_guard = threading.Lock()
_slot = threading.Semaphore(1)   # one search or refit at a time, whoever asked (button or trainer): the machine stays usable
_running: dict[str, dict[str, Any]] = {}
_forward_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_live_cache: dict[str, tuple[float, dict[str, Any]]] = {}
_forward_error: dict[str, tuple[float, str]] = {}          # pair -> (when, why) of the forward scoring that failed; gone once one works
_live_error: dict[str, tuple[float, str, bool]] = {}       # pair -> (when, why, still being prepared) of the view that was not made


def enabled() -> bool:
    return os.getenv("TRADING_RUST_PNL", "on").strip().lower() not in ("off", "0", "false", "no")


def lots() -> float:
    try:
        value = float(os.getenv("TRADING_RUST_LOTS", "").strip() or DEFAULT_LOTS)
    except ValueError:
        return DEFAULT_LOTS
    return value if 0.0 < value <= 100.0 else DEFAULT_LOTS


def ratio() -> float:
    """The share of trades that should pay (``TRADING_RUST_WIN_RATIO``): 0.7 means 10 trades with at most 3 lost; 0 asks nothing."""
    try:
        value = float(os.getenv("TRADING_RUST_WIN_RATIO", "").strip() or DEFAULT_RATIO)
    except ValueError:
        return DEFAULT_RATIO
    return value if 0.0 <= value < 1.0 else DEFAULT_RATIO


def always_env_off() -> bool:
    return os.getenv("TRADING_RUST_ALWAYS", "on").strip().lower() in ("off", "0", "false", "no")


def always() -> bool:
    """Whether the search keeps going on its own: on unless ``TRADING_RUST_ALWAYS=off``, ``TRADING_RUST_PNL=off`` or it was paused."""
    return enabled() and not always_env_off() and not bool(_read_json(FOLDER / "always.json").get("paused"))


def explore_extra() -> int:
    """Settings drawn at random in each round: ``TRADING_RUST_EXPLORE`` (0 to 64), else ``EXPLORE_EXTRA``. 0 still lets the setting that
    trades compete with the grid every round."""
    try:
        value = int(os.getenv("TRADING_RUST_EXPLORE", "").strip() or EXPLORE_EXTRA)
    except ValueError:
        return EXPLORE_EXTRA
    return value if 0 <= value <= 64 else EXPLORE_EXTRA


def always_state() -> dict[str, Any]:
    paused = bool(_read_json(FOLDER / "always.json").get("paused"))
    return {"on": always(), "paused": paused, "env_off": always_env_off(), "every_s": EXPLORE_EVERY_S, "extra": explore_extra(),
            "switch": "TRADING_RUST_ALWAYS=off mematikan pencarian terus-menerus"}


def set_always(on: bool) -> dict[str, Any]:
    """Pause or resume the search that never stops (kept in a file, so it holds across restarts)."""
    _write_json(FOLDER / "always.json", {"paused": not on, "at": time.time()})
    return always_state()


def configured() -> list[tuple[str, str]]:
    """``TRADING_RUST_SET`` (``XAUUSD:M15,XAUUSD:H1``) as pairs; a malformed entry is ignored."""
    out: list[tuple[str, str]] = []
    for item in os.getenv("TRADING_RUST_SET", "").split(","):
        symbol, _, tf = item.strip().partition(":")
        if symbol and tf in memory.TIMEFRAMES and (symbol.upper(), tf) not in out:
            out.append((symbol.upper(), tf))
    return out


def pairs(watched: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """What to learn: the ``TRADING_RUST_SET`` when given, else the watched pairs on the timeframes this learner works on."""
    return configured() or [(s, tf) for s, tf in watched if tf in FRAMES]


# ── places ───────────────────────────────────────────────────────────────────
def key(symbol: str, timeframe: str) -> str:
    return f"{re.sub(r'[^A-Za-z0-9._-]', '_', symbol)}-{timeframe}"


def folder(symbol: str, timeframe: str) -> Path:
    return FOLDER / key(symbol, timeframe)


def _read_json(path: Path) -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        value = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(value, dict):
            return value
    return {}


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(path)


def read_status(symbol: str, timeframe: str) -> dict[str, Any]:
    return _read_json(folder(symbol, timeframe) / "status.json")


def binary() -> Path:
    """The Rust program, rebuilt first when rust/src is newer (so a fresh checkout trains with the current code)."""
    from brain.utils import rust_worker

    rust_worker.build(wait=True)
    path = rust_worker.binary_path()
    if not path.exists():
        raise RuntimeError(f"program Rust belum dibangun ({rust_worker.last_error() or 'cargo tidak ada'}): jalankan ./linux.sh setup")
    return path


def _rust(args: list[str], timeout: float) -> dict[str, Any]:
    done = subprocess.run([str(binary()), "trade", *args], capture_output=True, text=True, timeout=timeout, check=False,
                          **low_priority_kwargs(19))
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout).strip()[-500:] or f"kode keluar {done.returncode}")
    value = json.loads(done.stdout)
    if not isinstance(value, dict):
        raise RuntimeError("jawaban Rust bukan objek")
    return value


# ── the memory as files for Rust ─────────────────────────────────────────────
def usd_per_unit(symbol: str, backend: Any) -> float:
    """Dollars (quote currency) one unit of price is worth at ``TRADING_RUST_LOTS``: the lot size times the contract size."""
    contract = 100.0 if symbol.upper().startswith("XAU") else 100_000.0
    with contextlib.suppress(Exception):
        contract = float(backend.symbol_spec(symbol)["contract_size"]) or contract
    return lots() * contract


def trailing(ds: memory.Dataset) -> tuple[np.ndarray, list[str]]:
    """How the reference buy and the reference sell have paid lately, as columns: the mean result of each over the last W rows
    whose outcomes were already finished at each row (a row's outcome is known ``hold`` rows later, one more is left as margin).
    It tells the trees which side the market has been paying, with nothing from the future in it."""
    n, lag = ds.rows, ds.hold + 1
    index = np.arange(n)
    cols: list[np.ndarray] = []
    names: list[str] = []
    for side, plan in (("buy", memory.PLANS.index((1, *memory.REFERENCE))), ("sell", memory.PLANS.index((-1, *memory.REFERENCE)))):
        total = np.concatenate([[0.0], np.cumsum(np.nan_to_num(ds.result[:, plan].astype(np.float64)))])
        for window in TRAIL_WINDOWS:
            hi = np.maximum(index - lag + 1, 0)                       # the rows 0 .. i - lag are finished
            lo = np.maximum(hi - window, 0)
            known = hi - lo
            cols.append(np.where(known >= min(TRAIL_MIN_ROWS, window), (total[hi] - total[lo]) / np.maximum(known, 1), 0.0))
            names.append(f"pay_{side}_{window}")
    return np.column_stack(cols).astype(np.float32), names


def slow_calendar(names: list[str], times: np.ndarray) -> np.ndarray:
    """Columns that only say WHEN (the place in the month, the moon, the daily series' long cycles). With less than ``SLOW_YEARS`` of
    history each value was seen a few times at most, so the trees would learn which weeks were up and which were down."""
    if len(times) and (float(times[-1]) - float(times[0])) / (365.25 * 86400.0) >= SLOW_YEARS:
        return np.zeros(len(names), dtype=bool)
    return np.array([n in cycles.SLOW_COLUMNS or n.startswith("dl_cy") for n in names], dtype=bool)


def variants(names: list[str], x: np.ndarray, times: np.ndarray) -> list[dict[str, Any]]:
    """The column sets to try, each as 0 and 1 per column; columns known for too few rows or that only memorise dates are out of every
    set, and a set that reads the same columns as an earlier one is dropped."""
    try:
        covered, _ = brain_mod.coverage_mask(names, x, times)
    except ValueError:                      # a memory without the news or live columns has none to leave out
        covered = np.zeros(len(names), dtype=bool)
    covered = covered | slow_calendar(names, times)
    candle = np.array([n.startswith(candle_features.PREFIX) for n in names], dtype=bool)
    out: list[dict[str, Any]] = []
    for label, left_out, with_candle in VARIANTS:
        allowed = ~covered & ~brain_mod.group_mask(names, left_out) & (~candle | with_candle)
        if allowed.any() and not any(np.array_equal(allowed, np.array(v["allowed"], dtype=bool)) for v in out):
            out.append({"label": label, "allowed": allowed.astype(int).tolist()})
    return out


def names_hash(names: list[str]) -> str:
    """A short fingerprint of the columns, so a model is never read with a memory that measures other things."""
    return hashlib.sha1("\n".join(names).encode("utf-8")).hexdigest()[:16]


def _candle(symbol: str, ds: memory.Dataset, backend: Any, want: bool | None) -> tuple[np.ndarray | None, str | None, str]:
    """The candle AI's columns for every row of the memory, the signature of the candle model they came from, and why there are none.
    ``want`` None takes them when they exist; True insists (the caller scores a model that was trained with them); False takes none."""
    if want is False:
        return None, None, ""
    try:
        return candle_features.rows(symbol, ds.times, ds.atr, backend, build=True), candle_features.signature(symbol), ""
    except (candle_features.NotReady, RuntimeError) as exc:
        if want:
            raise ValueError(f"fitur candle tidak tersedia: {exc}") from exc
        return None, None, _plain(str(exc))[:200]


def export(ds: memory.Dataset, symbol: str, backend: Any, into: Path, *, candle: bool | None = None) -> dict[str, Any]:
    """Write the rows with finished outcomes, and the newest row to predict, as the files ``squidwings trade`` reads. ``candle`` None adds
    the candle AI's columns when there are some, True insists on them, False leaves them out (a model trained without them reads no more)."""
    labelled = ds.labelled & np.isfinite(ds.result).all(axis=1) & np.isfinite(ds.atr) & (ds.atr > 0)
    keep = np.flatnonzero(labelled)
    if len(keep) < MIN_ROWS:
        raise ValueError(f"memori {symbol} {ds.timeframe} baru {len(keep)} baris dengan hasil; perlu {MIN_ROWS}")
    extra, extra_names = trailing(ds)
    names = [*ds.names, *extra_names]
    every = np.hstack([ds.x.astype(np.float32), extra])
    cm, cm_sig, cm_note = _candle(symbol, ds, backend, candle)
    if cm is not None:
        names = [*names, *candle_features.NAMES]
        every = np.hstack([every, cm])
    x = np.nan_to_num(every[keep], nan=0.0, posinf=0.0, neginf=0.0)
    into.mkdir(parents=True, exist_ok=True)
    x.tofile(into / "x.f32")
    np.ascontiguousarray(ds.result[keep], dtype=np.float32).tofile(into / "res.f32")
    np.ascontiguousarray(ds.times[keep], dtype=np.float64).tofile(into / "times.f64")
    np.ascontiguousarray(ds.atr[keep], dtype=np.float32).tofile(into / "atr.f32")
    np.nan_to_num(every[-1:], nan=0.0, posinf=0.0, neginf=0.0).tofile(into / "live.f32")
    sets = variants(names, x, ds.times[keep])
    meta = {"rows": int(len(keep)), "features": len(names), "plans": len(memory.PLANS), "hold": int(ds.hold), "names": names,
            "plan_names": [neural.plan_name(p) for p in range(len(memory.PLANS))],
            "ref_buy": memory.PLANS.index((1, *memory.REFERENCE)), "ref_sell": memory.PLANS.index((-1, *memory.REFERENCE)),
            "usd_per_unit": usd_per_unit(symbol, backend), "variants": sets}
    (into / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return {"rows": meta["rows"], "features": meta["features"], "variants": [v["label"] for v in sets],
            "last_time": float(ds.times[keep][-1]), "spread": float(ds.spread), "usd_per_unit": meta["usd_per_unit"],
            "names_hash": names_hash(names), "candle": cm is not None, "candle_sig": cm_sig, "candle_note": cm_note,
            "candle_seen": candle_features.signature(symbol)}


def _live_spread(symbol: str, backend: Any) -> float:
    """Ask less bid of the live price, 0 without one (no backend, or the market is shut)."""
    with contextlib.suppress(Exception):
        tick = backend.tick(symbol) if backend is not None else None
        if tick:
            return max(0.0, float(tick["ask"]) - float(tick["bid"]))
    return 0.0


def _dataset(symbol: str, timeframe: str, backend: Any, status: dict[str, Any], *, stale_ok: bool = False) -> memory.Dataset:
    """The memory as of now. With no live price (the market is shut) the last spread seen stands in, so the cost is not zero.
    The spread is settled before the memory is asked for: asking with none and then again with the known one built the whole
    memory twice."""
    spread = _live_spread(symbol, backend) or float(status.get("spread") or 0.0)
    return brain_mod.get_brain(symbol, timeframe).dataset(backend, spread=spread or None, stale_ok=stale_ok)


# ── what to believe ──────────────────────────────────────────────────────────
def t_bar(trials: int) -> float:
    """The t an exam must reach to count. For one setting tested it is ``MIN_T_STAT``. Every other setting tested on (nearly) the same
    exam makes a lucky t more likely, so the bar rises by what the best of that many models with no skill would reach on average
    (Blom's estimate of the largest of n normal draws). A rough guard, not a proof: what proves a model is its forward result."""
    n = max(1, int(trials))
    return MIN_T_STAT if n == 1 else MIN_T_STAT + NormalDist().inv_cdf((n - 0.375) / (n + 0.25))


def trials_for(book: dict[str, Any], label: str, exam_from: float, exam_to: float) -> int:
    """How many different settings were exam-tested on this exam: ``label`` and every other winner whose last exam overlapped it by
    at least ``EXAM_OVERLAP`` of its length. The same setting winning again counts once, so a search that keeps choosing the same
    setting is not punished and one that chases a new winner every round is."""
    span = max(exam_to - exam_from, 1.0)
    count = 1
    for name, seen in (book.get("champions") or {}).items():
        if name == label or not isinstance(seen, dict):
            continue
        low, high = float(seen.get("from") or 0.0), float(seen.get("to") or 0.0)
        if min(high, exam_to) - max(low, exam_from) >= EXAM_OVERLAP * span:
            count += 1
    return count


def verdict(report: dict[str, Any], trials: int = 1) -> tuple[bool, str]:
    """Whether a search's exam earns the model the right to trade, and the reason in plain words. ``trials`` is how many different
    settings were tested on this exam (``trials_for``): the more, the higher the t it needs."""
    exam = (report.get("exam") or {})
    stats = exam.get("stats") or {}
    walk = report.get("walk_forward") or {}
    trades, total, t_stat = int(stats.get("trades") or 0), float(stats.get("sum_r") or 0.0), stats.get("t_stat")
    if report.get("constant"):
        return False, "pohon tidak menemukan apa pun yang lebih baik dari rata-rata"
    if trades < MIN_EXAM_TRADES:
        return False, f"ujian hanya {trades} transaksi (perlu {MIN_EXAM_TRADES})"
    if total <= 0:
        return False, f"ujian rugi {total:+.1f} R"
    bar = t_bar(trials)
    if t_stat is None or float(t_stat) < bar:
        more = f", perlu {bar:.1f} karena {trials} setelan berbeda sudah diuji pada ujian yang hampir sama" if trials > 1 else ""
        return False, f"untung ujian belum meyakinkan (t {t_stat}{more})"
    if float(stats.get("stress_sum_r") or 0.0) <= 0:
        return False, "untung ujian habis oleh tambahan biaya 0,05 ATR per transaksi"
    played = [f for f in walk.get("folds") or [] if int((f.get("stats") or {}).get("trades") or 0) > 0]
    good = sum(1 for f in played if float((f.get("stats") or {}).get("sum_r") or 0.0) > 0)
    if played and good * 2 < len(played):
        return False, f"uji mundur untung di {good} dari {len(played)} lipatan yang berdagang saja"
    if float(stats.get("avg_r") or 0.0) <= float(exam.get("random_avg_r") or 0.0):
        return False, "rata-rata per transaksi tidak mengalahkan masuk acak"
    asked = float((report.get("ratio") or {}).get("asked") or 0.0)
    won = float(stats.get("win_rate") or 0.0)
    if asked > 0 and won < asked:
        return False, (f"rasio menang ujian {won:.0%} dari {trades} transaksi ({int(stats.get('losses') or 0)} rugi), "
                       f"di bawah {asked:.0%} (10 transaksi, paling banyak {BLOCK_TRADES - round(asked * BLOCK_TRADES)} rugi)")
    fixed = exam.get("static") or {}
    if total <= float(fixed.get("sum_r") or 0.0):
        return False, f"kalah dari satu rencana tetap ({fixed.get('plan')}: {float(fixed.get('sum_r') or 0.0):+.1f} R dibanding {total:+.1f} R), jadi modelnya tidak menambah apa pun"
    ratio_note = f"; menang {won:.0%} ({int(stats.get('wins') or 0)} dari {trades})" if asked > 0 else ""
    return True, (f"ujian untung {total:+.1f} R dari {trades} transaksi (t {float(t_stat):.1f}), lebih dari rencana tetap "
                  f"{float(fixed.get('sum_r') or 0.0):+.1f} R{ratio_note}; uji mundur untung di {good}/{len(played)} lipatan yang berdagang")


def beats(report: dict[str, Any]) -> dict[str, bool]:
    """What the exam's total beat: the trivial rules that need no model."""
    exam = report.get("exam") or {}
    total = float((exam.get("stats") or {}).get("sum_r") or 0.0)
    return {"selalu_jual": total > float(exam.get("always_sell_sum_r") or 0.0), "selalu_beli": total > float(exam.get("always_buy_sum_r") or 0.0),
            "rencana_tetap": total > float((exam.get("static") or {}).get("sum_r") or 0.0), "acak": total > float(exam.get("random_sum_r") or 0.0)}


def losing_forward(forward: dict[str, Any] | None) -> bool:
    stats = (forward or {}).get("stats") or {}
    return int(stats.get("trades") or 0) >= MIN_FORWARD_TRADES and float(stats.get("sum_r") or 0.0) < 0


def slim(forward: dict[str, Any]) -> dict[str, Any]:
    """A forward segment as the log keeps it (without its trade list and curve)."""
    return {k: forward.get(k) for k in ("from", "to", "rows", "stats", "always_buy_sum_r", "always_sell_sum_r", "random_sum_r")} | {
        "model_trained_to": forward.get("model_trained_to")}


def _explore_book(status: dict[str, Any]) -> dict[str, Any]:
    """The record of the search that never stops: how many rounds, what they tried, and which settings won them."""
    book = status.get("explore")
    return dict(book) if isinstance(book, dict) else {"rounds": 0, "tried": 0, "since": None, "same": 0, "seen": None, "champions": {}, "log": []}


def _note_round(symbol: str, timeframe: str, report: dict[str, Any], info: dict[str, Any], result: dict[str, Any], trials: int, ok: bool) -> None:
    """Write down a search that finished (kept, replaced or refused): the winner and its exam, so the next round draws other
    settings, counts the winners tested on the same exam, and the panel can show what the search has been doing."""
    status = read_status(symbol, timeframe)
    book = _explore_book(status)
    now = time.time()
    label = str((report.get("config") or {}).get("label") or "")
    exam = report.get("exam") or {}
    stats = exam.get("stats") or {}
    held = report.get("incumbent") or {}
    champions = dict(book.get("champions") or {})
    if label:
        was = champions.get(label) if isinstance(champions.get(label), dict) else {}
        champions[label] = {"n": int((was or {}).get("n") or 0) + 1, "from": exam.get("from_ts"), "to": exam.get("to_ts"), "last": now}
    champions = {k: v for k, v in champions.items() if isinstance(v, dict) and now - float(v.get("last") or 0.0) < CHAMPION_KEEP_S}
    search = report.get("search") or {}
    entry = {"at": now, "champion": label, "kept": bool(result.get("kept")), "stayed": bool(result.get("stayed")), "ok": ok,
             "trusted": bool(result.get("trusted")), "trades": stats.get("trades"), "wins": stats.get("wins"), "sum_r": stats.get("sum_r"),
             "win_rate": stats.get("win_rate"), "t": stats.get("t_stat"), "trials": trials, "tried": search.get("tries"),
             "added": (report.get("explore") or {}).get("added"), "leader": held.get("leader") if held.get("found") else None,
             "seconds": report.get("seconds")}
    seen = info.get("last_time")
    book.update(rounds=int(book.get("rounds") or 0) + 1, tried=int(book.get("tried") or 0) + int(search.get("tries") or 0),
                since=book.get("since") or now, same=int(book.get("same") or 0) + 1 if book.get("seen") == seen else 1, seen=seen,
                champions=champions, log=[*(book.get("log") or []), entry][-ROUND_LOG_KEEP:])
    status["explore"] = book
    _write_json(folder(symbol, timeframe) / "status.json", status)


def _note_failure(symbol: str, timeframe: str) -> None:
    """A round that failed still counts, so the next one draws other settings instead of the same ones again."""
    status = read_status(symbol, timeframe)
    book = _explore_book(status)
    book.update(rounds=int(book.get("rounds") or 0) + 1, failed=int(book.get("failed") or 0) + 1)
    status["explore"] = book
    _write_json(folder(symbol, timeframe) / "status.json", status)


def _gap(status: dict[str, Any]) -> float:
    """How long after a try the next may start: a quarter hour while the search keeps going (four hours when the rows have not changed
    for a while: the market is shut), else an hour. A try that failed waits the hour either way."""
    if not always() or not (status.get("last_try") or {}).get("ok", True):
        return RETRY_S
    return IDLE_GAP_S if int((status.get("explore") or {}).get("same") or 0) >= SAME_STATE_ROUNDS else EXPLORE_EVERY_S


def explore_view(status: dict[str, Any]) -> dict[str, Any]:
    """What the panel shows of the search that never stops."""
    book = _explore_book(status)
    log = [e for e in book.get("log") or [] if isinstance(e, dict)]
    winners = sorted(((k, v) for k, v in (book.get("champions") or {}).items() if isinstance(v, dict)), key=lambda kv: (-int(kv[1].get("n") or 0), kv[0]))
    trials = int(log[-1].get("trials") or 1) if log else 1
    tried = float((status.get("last_try") or {}).get("at") or 0.0)
    return {"rounds": int(book.get("rounds") or 0), "tried": int(book.get("tried") or 0), "failed": int(book.get("failed") or 0),
            "since": book.get("since"), "same": int(book.get("same") or 0), "trials": trials, "t_bar": round(t_bar(trials), 2),
            "winners": [{"label": k, "n": int(v.get("n") or 0), "last": v.get("last")} for k, v in winners[:5]], "log": log[-8:],
            "next_at": tried + _gap(status) if always() and tried else None}


# ── learning ─────────────────────────────────────────────────────────────────
def _plain(text: str) -> str:
    """An error text as the page may show it: the home folder of this machine is not for whoever opens the link."""
    return text.replace(str(Path.home()), "~")


def _threads() -> str:
    return str(max(1, (os.cpu_count() or 2) // 2))


def _score(model: Path, data: Path, timeout: float = 300.0) -> dict[str, Any]:
    return _rust(["score", str(model), str(data)], timeout)


def update(symbol: str, timeframe: str, backend: Any = None, *, mode: str = "auto") -> dict[str, Any]:
    """Learn from the memory now. ``mode``: ``auto`` (a full search when there is no model, it is a week old, or it has been losing
    on newer rows; else a refit), ``search`` or ``refit``. The new model replaces the saved one only by the rules in the module's
    docstring; the saved one's forward result is archived either way. Returns what happened."""
    if timeframe not in memory.TIMEFRAMES:
        raise ValueError(f"timeframe: {', '.join(memory.TIMEFRAMES)}")
    if mode not in MODES:
        raise ValueError(f"mode: {', '.join(MODES)}")
    tag = key(symbol, timeframe)
    with _guard:
        if tag in _running:
            return {"ok": False, "note": "sedang jalan", "mode": _running[tag].get("mode")}
        _running[tag] = {"since": time.time(), "mode": mode}
    began = time.time()
    place = folder(symbol, timeframe)
    place.mkdir(parents=True, exist_ok=True)
    status = read_status(symbol, timeframe)
    work = Path(tempfile.mkdtemp(prefix="export-", dir=place))
    try:
        with _slot:
            result = _learn(symbol, timeframe, backend, mode, status, place, work)
    except Exception as exc:  # noqa: BLE001 - reported on the panel and in the log; the saved model stays as it was
        note = _plain(f"{type(exc).__name__}: {exc}")[:300]
        logger.warning(f"[rust_trader] {tag}: {note}")
        with contextlib.suppress(OSError, ValueError):
            _note_failure(symbol, timeframe)
        result = {"ok": False, "note": note, "mode": mode}
    finally:
        shutil.rmtree(work, ignore_errors=True)
        with _guard:
            _running.pop(tag, None)
    result["seconds"] = round(time.time() - began, 1)
    status = read_status(symbol, timeframe)
    event = {"at": began, **{k: result.get(k) for k in ("ok", "mode", "kept", "trusted", "note", "seconds")}}
    status["last_try"] = event
    if not (result.get("skipped") or result.get("stayed")):       # a round that changed nothing is on the record of rounds, not here
        status["log"] = [*status.get("log", []), event][-LOG_KEEP:]
    _write_json(place / "status.json", status)
    for book in (_forward_cache, _live_cache, _forward_error, _live_error):
        book.pop(tag, None)
    return result


def _learn(symbol: str, timeframe: str, backend: Any, mode: str, status: dict[str, Any], place: Path, work: Path) -> dict[str, Any]:
    tag = key(symbol, timeframe)
    ds = _dataset(symbol, timeframe, backend, status)
    info = export(ds, symbol, backend, work)
    saved = place / "model.json"
    model = status.get("model") or {}
    forward: dict[str, Any] | None = None
    if saved.exists() and model:
        if bool(model.get("candle")) != bool(info.get("candle")) or (model.get("candle") and model.get("candle_sig") != info.get("candle_sig")):
            # other columns, or the guesses of another candle model than it learnt from: scoring it on these would say nothing about it
            logger.info(f"[rust_trader] {tag}: kolom candle berubah sejak latihan; cari ulang")
            mode = "search"
        else:
            try:
                forward = _score(saved, work) | {"model_trained_to": model.get("last")}
            except RuntimeError as exc:     # other columns than the model was trained on: it cannot read this memory
                logger.info(f"[rust_trader] {tag}: modelnya tidak bisa membaca memori ini ({exc}); cari ulang")
                forward = None
                mode = "search" if mode == "auto" else mode
    wide = mode == "explore" or (mode == "auto" and always())        # a round that looks beyond the grid
    if mode == "explore":
        mode = "search"
    if mode == "auto":
        week_old = time.time() - float(model.get("searched_at") or 0.0) >= SEARCH_EVERY_S
        changed = bool(model) and bool(info.get("candle")) != bool(model.get("candle"))
        mode = "search" if wide or not (saved.exists() and model) or week_old or losing_forward(forward) or changed else "refit"
    if mode == "refit" and not (saved.exists() and model):
        mode = "search"
    if mode == "refit" and info["rows"] <= int(model.get("rows") or 0) and info["last_time"] <= float(model.get("last_time") or 0.0):
        return {"ok": True, "mode": "refit", "kept": True, "skipped": True, "note": "tidak ada baris baru dengan hasil",
                "trusted": bool(status.get("trusted"))}
    candidate = place / "model.candidate.json"
    candidate.unlink(missing_ok=True)
    threads = _threads()
    trials = 1
    if mode == "search":
        book = _explore_book(status)
        args = ["fit", str(work), str(candidate), "--threads", threads, "--ratio", f"{ratio():g}"]
        if wide:
            args += ["--explore", str(explore_extra()), "--explore-seed", str(int(book.get("rounds") or 0) + 1)]
            if saved.exists() and model and model.get("names_hash") == info["names_hash"] and model.get("variants") == info["variants"]:
                args += ["--incumbent", str(saved)]         # the setting that trades now competes on the same folds
        report = _rust(args, SEARCH_TIMEOUT_S)
        window = report.get("exam") or {}
        trials = trials_for(book, str((report.get("config") or {}).get("label") or ""), float(window.get("from_ts") or 0.0),
                            float(window.get("to_ts") or 0.0))
        ok, why = verdict(report, trials)
        if wide and (report.get("incumbent") or {}).get("kept") and time.time() - float(model.get("trained_at") or 0.0) < EXPLORE_REFIT_S:
            candidate.unlink(missing_ok=True)
            label = str((report.get("config") or {}).get("label") or "")
            stayed = {"ok": True, "mode": "explore", "kept": True, "stayed": True, "trusted": bool(status.get("trusted")),
                      "note": f"setelan yang berjalan menang lagi ({label}); modelnya masih segar, jadi tidak diganti"}
            _note_round(symbol, timeframe, report, info, stayed, trials, ok)
            return stayed
    else:
        report = _rust(["refit", str(work), str(candidate), str(saved), "--threads", threads], REFIT_TIMEOUT_S)
        ok, why = _carry(status, forward)
    result = _install(symbol, timeframe, status, place, candidate, report, forward, mode, ok, why, info)
    if mode == "search":
        _note_round(symbol, timeframe, report, info, result, trials, ok)
    return result


def _carry(status: dict[str, Any], forward: dict[str, Any] | None) -> tuple[bool, str]:
    """A refit has no exam of its own: it keeps the trust of the last search while the model has not lost on rows after it."""
    if not status.get("trusted"):
        return False, str(status.get("why") or "model belum lulus ujian")
    if losing_forward(forward):
        return False, "model lama rugi pada data baru"
    return True, str(status.get("why") or "lulus ujian pada pencarian terakhir")


def _thinner(report: dict[str, Any], place: Path) -> str | None:
    """Why a candidate whose exam had too few trades to judge must not take the place of a model whose exam had enough, or None.
    A setting that won the folds but sat an exam it could not be judged on is no reason to lose a model that could be."""
    new = int(((report.get("exam") or {}).get("stats") or {}).get("trades") or 0)
    if new >= MIN_EXAM_TRADES:
        return None
    old = int((((_read_json(place / "report.json").get("exam")) or {}).get("stats") or {}).get("trades") or 0)
    return f"ujian yang baru hanya {new} transaksi (perlu {MIN_EXAM_TRADES}) sedangkan yang lama {old}" if old >= MIN_EXAM_TRADES else None


def _install(symbol: str, timeframe: str, status: dict[str, Any], place: Path, candidate: Path, report: dict[str, Any],
             forward: dict[str, Any] | None, mode: str, ok: bool, why: str, info: dict[str, Any]) -> dict[str, Any]:
    saved = place / "model.json"
    had = saved.exists() and bool(status.get("model"))
    thin = _thinner(report, place) if mode == "search" and had else None
    earning = bool(status.get("trusted"))
    # a model that could not be scored on this memory reads other columns (another candle model's guesses, or ones that are gone):
    # it can no longer trade, so nothing keeps it
    readable = forward is not None
    keep_old = mode == "search" and had and readable and not losing_forward(forward) and ((not ok and earning) or thin is not None)
    if keep_old:
        candidate.unlink(missing_ok=True)
        status.update(spread=info["spread"] or status.get("spread"))
        _write_json(place / "status.json", status)
        note = (f"model lama dipertahankan: yang baru tidak lulus ({why}), yang lama belum rugi pada data baru" if earning and not ok
                else f"model lama dipertahankan: {thin}, jadi yang baru tidak bisa dinilai")
        return {"ok": True, "mode": mode, "kept": True, "trusted": earning, "note": note}
    log = list(status.get("forward_log") or [])
    if forward and forward.get("rows"):       # the model it replaces goes into the record with what it earned after its training
        log = [*log, slim(forward)][-FORWARD_KEEP:]
    candidate.replace(saved)
    trained = (_read_json(saved).get("trained") or {})
    searched_at = time.time() if mode == "search" else float((status.get("model") or {}).get("searched_at") or time.time())
    model = {"rows": info["rows"], "features": info["features"], "last_time": info["last_time"], "last": trained.get("last"),
             "first": trained.get("first"), "trained_at": time.time(), "searched_at": searched_at, "mode": mode,
             "variants": info["variants"], "config": report.get("config"), "fit_rounds": report.get("fit_rounds"),
             "names_hash": info["names_hash"], "candle": info.get("candle", False), "candle_sig": info.get("candle_sig"),
             "candle_note": info.get("candle_note", ""), "candle_seen": info.get("candle_seen"),
             "ratio": (report.get("ratio") or {}).get("asked")}
    if mode == "search":
        _write_json(place / "report.json", report | {"made_at": time.time(), "beats": beats(report)})
    status.update(model=model, trusted=ok, why=why, forward_log=log, spread=info["spread"] or status.get("spread"),
                  usd_per_unit=info["usd_per_unit"], lots=lots(), symbol=symbol, timeframe=timeframe)
    _write_json(place / "status.json", status)
    return {"ok": True, "mode": mode, "kept": False, "trusted": ok, "note": why,
            "exam_sum_r": ((report.get("exam") or {}).get("stats") or {}).get("sum_r"), "rows": info["rows"]}


# ── when ─────────────────────────────────────────────────────────────────────
def due(symbol: str, timeframe: str, now: float, last_try: float = 0.0) -> str | None:
    """Why this pair should be learned now, or None. Cheap: it reads one small file and builds no memory."""
    if not enabled():
        return None
    status = read_status(symbol, timeframe)
    tried = max(float(last_try or 0.0), float((status.get("last_try") or {}).get("at") or 0.0))
    if now - tried < _gap(status):
        return None
    model = status.get("model") or {}
    if not model or not (folder(symbol, timeframe) / "model.json").exists():
        return "belum ada model"
    if now - float(model.get("searched_at") or 0.0) >= SEARCH_EVERY_S:
        return "pencarian terakhir sudah lebih dari seminggu"
    sig = candle_features.signature(symbol)
    if bool(model.get("candle")) and sig != model.get("candle_sig"):
        return "model candle berubah sejak latihan terakhir"
    if sig is not None and not model.get("candle") and model.get("candle_seen") != sig:
        return "fitur candle sudah ada: coba bersama yang tanpa candle"
    if always():
        return f"belajar terus: putaran ke-{int((status.get('explore') or {}).get('rounds') or 0) + 1}"
    fresh = now - float(model.get("last_time") or 0.0) >= REFIT_MIN_BARS * memory.TIMEFRAMES[timeframe]
    if fresh and now - tried >= REFIT_EVERY_S:
        return "ada bar baru sejak latihan terakhir"
    return None


# ── live ─────────────────────────────────────────────────────────────────────
def analyse(symbol: str, timeframe: str, backend: Any = None, brain: Any = None, *, now: float | None = None,
            spread: float | None = None, fresh: bool = False) -> dict[str, Any]:
    """What the model says about the bar that just closed: the plan with the best edge, and whether it may be taken (the edge clears
    the model's bar AND the model passed its exam). Cached per bar. The panel takes the last memory it has while a newer one is built
    in the background; an order (``fresh``) waits for the memory of the bar that just closed."""
    place = folder(symbol, timeframe)
    saved = place / "model.json"
    status = read_status(symbol, timeframe)
    if not enabled() or not saved.exists() or not status.get("model"):
        return {"ok": False, "reason": "model Rust belum dilatih"}
    brain = brain or brain_mod.get_brain(symbol, timeframe)
    ds = brain.dataset(backend, now=now, spread=spread, stale_ok=not fresh)
    if not ds.rows:
        return {"ok": False, "reason": "memori kosong"}
    extra, extra_names = trailing(ds)
    trained = status.get("model") or {}
    names = [*ds.names, *extra_names, *(candle_features.NAMES if trained.get("candle") else ())]
    if names_hash(names) != trained.get("names_hash"):
        return {"ok": False, "reason": "memori mengukur hal lain sejak latihan: latih ulang"}
    tag, decided = key(symbol, timeframe), float(ds.times[-1])
    cached = _live_cache.get(tag)
    if cached and cached[0] == decided:
        return cached[1]
    parts = [ds.x[-1:].astype(np.float32), extra[-1:]]
    if trained.get("candle"):
        if candle_features.signature(symbol) != trained.get("candle_sig"):
            return {"ok": False, "reason": "model candle berubah sejak model Rust dilatih: latih ulang"}
        try:
            parts.append(candle_features.rows(symbol, ds.times[-1:], ds.atr[-1:], backend, build=False, now=now))
        except candle_features.NotReady as exc:
            candle_features.warm_in_background(symbol, backend)       # the next poll finds it ready
            return {"ok": False, "reason": f"fitur candle belum siap: {exc}", "pending": True}
        if not parts[-1][0, 0] > 0:
            return {"ok": False, "reason": "bar M5 untuk fitur candle belum ada", "pending": True}
    row = np.nan_to_num(np.hstack(parts), nan=0.0, posinf=0.0, neginf=0.0)
    with tempfile.TemporaryDirectory(prefix="live-", dir=place) as tmp:
        path = Path(tmp) / "row.f32"
        row.tofile(path)
        said = _rust(["predict", str(saved), str(path)], 60.0)
    answer = said["rows"][0]
    edges = np.array(answer["ev"]) - float(said["caution"]) * np.array(answer["spread"])
    order = [int(answer["best"]), *(int(p) for p in np.argsort(-edges) if int(p) != int(answer["best"]))]
    plans = [_plan(p, answer) for p in order[:3]]
    best = plans[0]
    trusted = bool(status.get("trusted"))
    out = {"ok": True, "symbol": symbol, "timeframe": timeframe, "decided_at": decided, "close": float(ds.close[-1]), "atr": float(ds.atr[-1]),
           "plans": plans, "best": best, "threshold_atr": said["threshold"], "trade": said["trade"], "trusted": trusted,
           "take": bool(answer["take"]) and trusted, "take_if_trusted": bool(answer["take"]), "why": status.get("why"),
           "trained_to": trained.get("last"), "p_win": answer.get("p"), "eligible": bool(answer.get("eligible", True)),
           "pmin": said.get("pmin"), "ratio": said.get("ratio"), "candle": bool(trained.get("candle"))}
    _live_cache[tag] = (decided, out)
    return out


def _plan(p: int, answer: dict[str, Any]) -> dict[str, Any]:
    side, stop, target = memory.PLANS[p]
    return {"plan": p, "name": neural.plan_name(p), "side": "buy" if side > 0 else "sell", "stop_atr": stop, "target_atr": target,
            "ev_atr": answer["ev"][p], "disagreement": answer["spread"][p], "edge_atr": answer["ev"][p] - 0.5 * answer["spread"][p],
            "p_win": _at(answer.get("p_win"), p), "p_low": _at(answer.get("p_low"), p)}


def _at(values: Any, index: int) -> float | None:
    """One plan's number out of the binary's list, None when the list is not there (the chances are shown, never made up)."""
    return float(values[index]) if isinstance(values, list) and index < len(values) else None


def live(symbol: str, timeframe: str, backend: Any = None) -> dict[str, Any]:
    """The last view of ``analyse`` without waiting for it: a missing or old one is computed on a thread (the memory may have to be
    built first), so a poll answers at once. A view that cannot be made says why (not "calculating" for ever) and is asked for again
    after ``LIVE_RETRY_S``; one that is only being prepared (the candle table) is asked for again at the next poll."""
    tag, now = key(symbol, timeframe), time.time()
    cached, failed = _live_cache.get(tag), _live_error.get(tag)
    old = cached is None or now - cached[0] >= memory.TIMEFRAMES[timeframe] + 60
    held = failed is not None and not failed[2] and now - failed[0] < LIVE_RETRY_S
    if old and not held:
        with _guard:
            start = f"{tag}:live" not in _running
            if start:
                _running[f"{tag}:live"] = {"since": now, "mode": "live"}
        if start:
            threading.Thread(target=_refresh_live, args=(symbol, timeframe, backend), name="rust-live", daemon=True).start()
    if old and failed is not None and not failed[2]:
        return {"ok": False, "reason": failed[1], "failed": True, "failed_at": failed[0]}
    return cached[1] if cached else {"ok": False, "reason": "menghitung pandangan terbaru...", "pending": True}


def _refresh_live(symbol: str, timeframe: str, backend: Any) -> None:
    tag = key(symbol, timeframe)
    try:
        out = analyse(symbol, timeframe, backend)
        if out.get("ok"):
            _live_error.pop(tag, None)
        else:
            _live_error[tag] = (time.time(), str(out.get("reason") or "tanpa alasan")[:300], bool(out.get("pending")))
    except Exception as exc:  # noqa: BLE001 - the panel says the view could not be made, and why
        logger.warning(f"[rust_trader] {tag}: pandangan gagal: {type(exc).__name__}: {exc}")
        _live_error[tag] = (time.time(), f"pandangan gagal: {type(exc).__name__}: {exc}"[:300], False)
    finally:
        with _guard:
            _running.pop(f"{tag}:live", None)


# ── what the panel shows ─────────────────────────────────────────────────────
def _refresh_forward(symbol: str, timeframe: str, backend: Any) -> None:
    tag, place = key(symbol, timeframe), folder(symbol, timeframe)
    status = read_status(symbol, timeframe)
    model = status.get("model") or {}
    saved = place / "model.json"
    if not saved.exists() or not model:
        return
    work = Path(tempfile.mkdtemp(prefix="forward-", dir=place))
    try:
        info = export(_dataset(symbol, timeframe, backend, status, stale_ok=True), symbol, backend, work, candle=bool(model.get("candle")))
        if model.get("candle") and info.get("candle_sig") != model.get("candle_sig"):
            raise ValueError("model candle berubah sejak model Rust dilatih: latih ulang")
        _forward_cache[tag] = (time.time(), _score(saved, work) | {"model_trained_to": model.get("last")})
        _forward_error.pop(tag, None)
    except Exception as exc:  # noqa: BLE001 - the panel keeps the last number and says the new rows were not scored
        logger.warning(f"[rust_trader] {tag}: forward gagal: {type(exc).__name__}: {exc}")
        _forward_error[tag] = (time.time(), f"{type(exc).__name__}: {exc}"[:300])
        _forward_cache[tag] = (time.time(), (_forward_cache.get(tag) or (0.0, {}))[1])
    finally:
        shutil.rmtree(work, ignore_errors=True)
        with _guard:
            _running.pop(f"{tag}:forward", None)


def forward_now(symbol: str, timeframe: str, backend: Any = None) -> dict[str, Any] | None:
    """The saved model traded over the rows after its training, as of the last refresh. A stale one is refreshed in the
    background (a number taken from a long memory must not make a poll wait)."""
    tag = key(symbol, timeframe)
    cached = _forward_cache.get(tag)
    if cached is None or time.time() - cached[0] > FORWARD_TTL_S:
        with _guard:
            start = f"{tag}:forward" not in _running and tag not in _running
            if start:
                _running[f"{tag}:forward"] = {"since": time.time(), "mode": "forward"}
        if start:
            threading.Thread(target=_refresh_forward, args=(symbol, timeframe, backend), name="rust-forward", daemon=True).start()
    return cached[1] if cached and cached[1] else (read_status(symbol, timeframe).get("forward"))


def status(symbol: str, timeframe: str, backend: Any = None) -> dict[str, Any]:
    """Everything the panel shows about one pair's model."""
    state = read_status(symbol, timeframe)
    report = _read_json(folder(symbol, timeframe) / "report.json")
    log = list(state.get("forward_log") or [])
    live = forward_now(symbol, timeframe, backend) if state.get("model") else None
    segments = [*log, *([slim(live)] if live and live.get("rows") else [])]
    total: dict[str, Any] = {"trades": sum(int((s.get("stats") or {}).get("trades") or 0) for s in segments),
             "sum_r": round(sum(float((s.get("stats") or {}).get("sum_r") or 0.0) for s in segments), 3),
             "sum_usd": round(sum(float((s.get("stats") or {}).get("sum_usd") or 0.0) for s in segments), 2),
             "always_sell_sum_r": round(sum(float(s.get("always_sell_sum_r") or 0.0) for s in segments), 3),
             "always_buy_sum_r": round(sum(float(s.get("always_buy_sum_r") or 0.0) for s in segments), 3)}
    counted = [s.get("stats") or {} for s in segments if "wins" in (s.get("stats") or {})]      # a segment saved before the win count has none
    wins, losses = sum(int(c.get("wins") or 0) for c in counted), sum(int(c.get("losses") or 0) for c in counted)
    trades = sum(int(c.get("trades") or 0) for c in counted)
    total |= {"wins": wins, "losses": losses, "win_rate": round(wins / trades, 3) if trades else None}
    with _guard:
        running = _running.get(key(symbol, timeframe))
    bad = _forward_error.get(key(symbol, timeframe))
    explore = explore_view(state)
    return {"enabled": enabled(), "symbol": symbol, "timeframe": timeframe, "running": running, "model": state.get("model"),
            "trusted": bool(state.get("trusted")), "why": state.get("why"), "report": report or None, "beats": report.get("beats") if report else None,
            "forward": live, "forward_total": total, "forward_segments": len(segments), "forward_error": {"at": bad[0], "text": bad[1]} if bad else None,
            "last_try": state.get("last_try"), "always": always_state(), "explore": explore,
            "log": (state.get("log") or [])[-8:], "lots": state.get("lots") or lots(), "usd_per_unit": state.get("usd_per_unit"),
            "rules": {"min_exam_trades": MIN_EXAM_TRADES, "min_t": MIN_T_STAT, "t_bar": explore["t_bar"], "stress_atr": 0.05, "win_ratio": ratio(),
                      "block": BLOCK_TRADES, "max_losses": BLOCK_TRADES - round(ratio() * BLOCK_TRADES) if ratio() > 0 else None,
                      "candle": candle_features.enabled()},
            "switch": "TRADING_RUST_PNL=off mematikan model ini"}


def train_in_background(symbol: str, timeframe: str, backend: Any = None, *, mode: str = "auto") -> bool:
    """Start ``update`` on a thread; False when this pair is already being learned."""
    tag = key(symbol, timeframe)
    with _guard:
        if tag in _running or f"{tag}:forward" in _running:
            return False
    threading.Thread(target=update, args=(symbol, timeframe, backend), kwargs={"mode": mode}, name="rust-trader", daemon=True).start()
    return True


__all__ = ["always", "always_state", "analyse", "binary", "configured", "due", "enabled", "explore_extra", "explore_view", "export", "folder", "key", "live",
           "pairs", "read_status", "set_always", "status", "t_bar", "train_in_background", "trials_for", "update", "verdict"]
