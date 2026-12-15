"""The training procedure from data to the GPT, one run, each step reported and the worse choice always thrown away.

    data     sync the M5 store from MT4 and the free sources (PAXG history, macro series)
    boost    fit the Rust trees on the real bars; with proxy bars, fit them again with free history in front and sit
             the identical exam. The better model stays, the other is deleted. Nothing worse ever replaces a saved model
    oof      the kept model's out-of-fold guesses: the start the GPT learns its corrections from (only when the GPT runs)
    gpt      start the GPT trainer in the background (niced, bounded by the hours or epochs saved for it). It keeps a
             new best only when its exam improved and its training-versus-check gap stays under ``candle_lm.MAX_GAP``
    verdict  the boost's exam, the A/B and the GPT's exam side by side, measured on the same bars

"Closer to the data" is measured here as the exam: the newest bars the models never trained on. The first failing step
stops the run and says why; a step that cannot run (no torch, a trainer already running) is reported as skipped, not as done.

    .venv/bin/python -m addons.trading.quant.pipeline run --preset cepat        # data, trees, verdict (minutes)
    .venv/bin/python -m addons.trading.quant.pipeline run --preset penuh        # + proxy A/B, big trees, out-of-fold, GPT
    .venv/bin/python -m addons.trading.quant.pipeline plan --preset penuh       # what it would do, nothing run
    .venv/bin/python -m addons.trading.quant.pipeline status
"""

from __future__ import annotations

import argparse
import contextlib
import importlib.util
import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from addons.trading.quant import candle_boost, candle_view, freedata, m5store
from brain.utils.platform_compat import process_alive

FOLDER = Path(os.getenv("TRADING_PIPELINE_DIR", "").strip() or Path(__file__).resolve().parents[1] / "data" / "pipeline")
STEPS = ("data", "boost", "oof", "gpt", "verdict")
GPT_SIZES = ("fast", "base", "large", "xl")        # candle_lm.SIZES; it imports torch, so it is only loaded when the GPT runs
PRESETS: dict[str, dict[str, Any]] = {
    "cepat": {"label": "Cepat", "steps": ("data", "boost", "verdict"), "profile": "cepat", "folds": 2, "proxy_bars": 0},
    "penuh": {"label": "Penuh", "steps": STEPS, "profile": "besar", "folds": candle_boost.FOLDS, "proxy_bars": 0},
}
# proxy_bars is 0 in both: on 2026-12-13 the free PAXG history (100k bars in front of the real ones, fast profile) made the
# trees worse on the real exam (99.10% of no brain against 98.61%), so the A/B threw it away. Ask for it with --proxy-bars.
DESCRIPTION = {
    "data": "Sinkronkan gudang M5 dan sumber gratis (riwayat PAXG, makro)",
    "boost": "Latih pohon Rust; dengan riwayat proxy diadu di ujian yang sama, yang jelek dibuang",
    "oof": "Tebakan out-of-fold model terpilih: titik awal GPT",
    "gpt": "Jalankan pelatih GPT di latar belakang (hemat prioritas, berbatas jam atau epoch)",
    "verdict": "Bandingkan ujian pohon, A/B proxy, dan GPT pada bar yang sama",
}
GPT_GRACE_S = 30.0         # a trainer that is gone this soon after its start never trained: the step fails and says why
_lock = threading.Lock()
_stop = threading.Event()
Runner = Callable[["Context"], dict[str, Any]]


class Context:
    """What each step needs: the instrument, the preset's options, and what earlier steps found."""

    def __init__(self, symbol: str, options: dict[str, Any]) -> None:
        self.symbol = symbol
        self.instrument = m5store.instrument(symbol)
        self.options = options
        self.found: dict[str, dict[str, Any]] = {}


# ── the steps ────────────────────────────────────────────────────────────────
def step_data(ctx: Context) -> dict[str, Any]:
    report: dict[str, Any] = {"m5": m5store.sync(ctx.instrument)}
    if freedata.collector_enabled():
        free = freedata.sync(deadline_s=180.0, instrument=ctx.instrument)
        report["free"] = {k: v for k, v in free.items() if k in ("proxy", "sources", "ok")} or free
    else:
        report["free"] = "dimatikan (TRADING_FREE_DATA=off)"
    return report


def _slim(result: dict[str, Any]) -> dict[str, Any]:
    exam = result.get("exam") or {}
    return {"ab": result.get("ab"), "proxy_bars": result.get("proxy_bars"), "profile": result.get("profile"),
            "loss": exam.get("loss"), "score": exam.get("score"), "wall_seconds": result.get("wall_seconds")}


def describe(exc: BaseException) -> str:
    """An error in words: a program that ran out of time says which one and how long it had, not its whole command line."""
    if isinstance(exc, subprocess.TimeoutExpired):
        cmd = [str(c) for c in exc.cmd] if isinstance(exc.cmd, (list, tuple)) else str(exc.cmd).split()
        what = " ".join([Path(cmd[0]).name, *cmd[1:3]]) if cmd else "program"
        return f"{what} melewati batas waktu {exc.timeout:.0f} detik"
    return f"{type(exc).__name__}: {exc}"


def step_boost(ctx: Context) -> dict[str, Any]:
    """Real bars first, then (when asked) the same recipe with proxy history in front, both against the saved model."""
    o = ctx.options
    real = candle_boost.train(ctx.instrument, o["folds"], o.get("threads", 0), sync=False, profile=o["profile"])
    out: dict[str, Any] = {"real": _slim(real)}
    proxy = int(o.get("proxy_bars") or 0)
    if proxy > 0 and not _stop.is_set():
        if not freedata.proxy_path(ctx.instrument).exists():
            out["proxy"] = {"skipped": "belum ada riwayat proxy (sinkron data gratis dulu)"}
        else:
            try:
                tried = candle_boost.train(ctx.instrument, o["folds"], o.get("threads", 0), sync=False, profile=o["profile"],
                                           proxy_bars=proxy)
                out["proxy"] = _slim(tried)
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                # only a comparison: the real bars' model is saved, and it still needs its out-of-fold guesses (the next step)
                out["proxy"] = {"failed": describe(exc)[:300]}
    final = candle_boost.status(ctx.instrument)
    out["kept"] = {"proxy_bars": int(final.get("proxy_bars") or 0), "profile": candle_boost.profile_of(final)}
    return out


def step_oof(ctx: Context) -> dict[str, Any]:
    path = candle_boost.out_of_fold(ctx.instrument, ctx.options.get("threads", 0))
    return {"file": str(path), "meta": json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))}


def _log_tail() -> str:
    """The last line the trainer wrote (its error, when it died), '' when there is none."""
    with contextlib.suppress(OSError), open(candle_view.LOG, "rb") as handle:
        handle.seek(0, os.SEEK_END)
        handle.seek(max(0, handle.tell() - 8192))
        for line in reversed(handle.read().decode("utf-8", errors="replace").splitlines()):
            if line.strip():
                return line.strip()[:300]
    return ""


def _alive_after(pid: int, seconds: float) -> bool:
    """Whether the process is still running ``seconds`` later (it returns early the moment the process is gone)."""
    deadline = time.monotonic() + seconds
    while True:
        if not process_alive(pid):
            return False
        if time.monotonic() >= deadline:
            return True
        time.sleep(min(1.0, max(0.0, deadline - time.monotonic())))


def step_gpt(ctx: Context) -> dict[str, Any]:
    if importlib.util.find_spec("torch") is None:
        return {"skipped": "torch belum terpasang, GPT tidak bisa dilatih di mesin ini"}
    from addons.trading.quant import candle_lm

    size = str(ctx.options.get("gpt_size") or "fast")
    hours = ctx.options.get("gpt_hours")
    if hours is not None:
        folder = candle_lm.run_dir(ctx.instrument, size)
        saved, _ = candle_lm.read_settings(folder)
        candle_lm.write_settings(folder, {**saved, "hours": float(hours)})
    try:
        started = candle_view.start_training(size=size, symbol=ctx.symbol)
    except RuntimeError as exc:
        return {"skipped": str(exc)}
    pid = int(started.get("pid") or 0)
    if pid and not _alive_after(pid, GPT_GRACE_S):
        raise RuntimeError(f"pelatih GPT berhenti kurang dari {GPT_GRACE_S:.0f} detik setelah mulai: {_log_tail() or 'tanpa pesan di log'}")
    saved, _ = candle_lm.read_settings(candle_lm.run_dir(ctx.instrument, size))
    return {**started, "limits": {k: saved.get(k) for k in ("hours", "epochs", "threads")},
            "note": "GPT jalan di latar belakang; hasilnya di halaman lab (jelek dibuang, best.pt hanya diganti kalau ujian membaik)"}


def step_verdict(ctx: Context) -> dict[str, Any]:
    st = candle_boost.status(ctx.instrument)
    exam = st.get("exam") or {}
    out: dict[str, Any] = {"boost": {k: exam.get(k) for k in ("score", "band_score", "loss", "edge", "verdict")},
                           "walk_forward": candle_boost.walk_forward_line(st), "proxy_bars": int(st.get("proxy_bars") or 0),
                           "profile": candle_boost.profile_of(st)}
    ab = (ctx.found.get("boost") or {}).get("proxy") or {}
    if ab.get("ab"):
        out["proxy_won"] = bool(ab["ab"].get("kept"))
    if importlib.util.find_spec("torch") is not None:
        from addons.trading.quant import candle_lm

        gpt = candle_lm.status(ctx.instrument, str(ctx.options.get("gpt_size") or "fast"))
        if gpt.get("best_exam"):
            out["gpt"] = {"epoch": gpt.get("epoch"),
                          "best_exam": {k: gpt["best_exam"].get(k) for k in ("score", "band_score", "loss")}}
    return out


RUNNERS: dict[str, Runner] = {"data": step_data, "boost": step_boost, "oof": step_oof, "gpt": step_gpt, "verdict": step_verdict}


# ── a run ────────────────────────────────────────────────────────────────────
def options_for(preset: str, **overrides: Any) -> dict[str, Any]:
    if preset not in PRESETS:
        raise ValueError(f"preset: {', '.join(PRESETS)}")
    base = dict(PRESETS[preset])
    unknown = [k for k in overrides if k not in ("profile", "folds", "proxy_bars", "threads", "gpt_size", "gpt_hours", "steps")]
    if unknown:
        raise ValueError(f"opsi tidak dikenal: {', '.join(unknown)}")
    base.update({k: v for k, v in overrides.items() if v is not None})
    if base["profile"] not in candle_boost.PROFILES:
        raise ValueError(f"profil: {', '.join(candle_boost.PROFILES)}")
    if any(s not in STEPS for s in base["steps"]):
        raise ValueError(f"langkah: {', '.join(STEPS)}")
    base["proxy_bars"] = max(0, int(base["proxy_bars"]))
    base["folds"] = max(0, int(base["folds"]))
    if base.get("gpt_size") and base["gpt_size"] not in GPT_SIZES:
        raise ValueError(f"ukuran GPT: {', '.join(GPT_SIZES)}")
    return base


def plan(preset: str = "cepat", **overrides: Any) -> dict[str, Any]:
    """What a run would do, in order, with nothing executed."""
    o = options_for(preset, **overrides)
    return {"preset": preset, "options": {k: v for k, v in o.items() if k != "steps"},
            "steps": [{"name": s, "what": DESCRIPTION[s]} for s in o["steps"]]}


def _state_path() -> Path:
    return FOLDER / "status.json"


def _write(state: dict[str, Any]) -> None:
    FOLDER.mkdir(parents=True, exist_ok=True)
    tmp = _state_path().with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, default=str), encoding="utf-8")
    tmp.replace(_state_path())


def status() -> dict[str, Any]:
    with contextlib.suppress(OSError, ValueError):
        state = dict(json.loads(_state_path().read_text(encoding="utf-8")))
        if state.get("running") and not _lock.locked():       # the process that ran it is gone
            state["running"], state["error"] = False, state.get("error") or "proses berhenti sebelum selesai"
        return state
    return {"running": False, "steps": [], "note": "belum pernah dijalankan"}


def run(preset: str = "cepat", symbol: str = "XAUUSD", *, runners: dict[str, Runner] | None = None, **overrides: Any) -> dict[str, Any]:
    """Run the preset's steps in order and write the state after each. The first failure stops the run and is kept."""
    o = options_for(preset, **overrides)
    if not _lock.acquire(blocking=False):
        raise RuntimeError("prosedur latih sudah jalan")
    _stop.clear()
    table = {**RUNNERS, **(runners or {})}
    ctx = Context(symbol, o)
    state: dict[str, Any] = {"running": True, "preset": preset, "symbol": ctx.instrument, "started": time.time(), "finished": None,
                             "ok": None, "error": None, "options": {k: v for k, v in o.items() if k != "steps"},
                             "steps": [{"name": s, "what": DESCRIPTION[s], "status": "menunggu"} for s in o["steps"]]}
    _write(state)
    try:
        for row in state["steps"]:
            if _stop.is_set():
                row["status"] = "dibatalkan"
                state["error"] = "dihentikan sebelum langkah ini"
                break
            row["status"] = "jalan"
            _write(state)
            began = time.perf_counter()
            try:
                result = table[row["name"]](ctx)
            except Exception as exc:  # noqa: BLE001 - a failing step is reported as failed and stops the run
                row.update(status="gagal", error=describe(exc)[:500])
                state["error"] = f"langkah {row['name']} gagal: {row['error']}"
                break
            finally:
                row["seconds"] = round(time.perf_counter() - began, 1)
            ctx.found[row["name"]] = result
            row["result"] = result
            row["status"] = "dilewati" if result.get("skipped") else "selesai"
        state["ok"] = state["error"] is None
    finally:
        state.update(running=False, finished=time.time())
        _write(state)
        _lock.release()
    return state


def start(preset: str = "cepat", symbol: str = "XAUUSD", **overrides: Any) -> dict[str, Any]:
    """Run in a background thread; returns at once. Refused when a run is going."""
    options_for(preset, **overrides)
    if _lock.locked():
        raise RuntimeError("prosedur latih sudah jalan")
    threading.Thread(target=_safe, args=(preset, symbol, overrides), name="trading-pipeline", daemon=True).start()
    return {"started": True, "preset": preset, "plan": plan(preset, **overrides)["steps"]}


def _safe(preset: str, symbol: str, overrides: dict[str, Any]) -> None:
    with contextlib.suppress(RuntimeError):                   # another run won the race: it reports itself
        run(preset, symbol, **overrides)


def stop() -> dict[str, Any]:
    """Ask the run to stop before its next step; the step in progress finishes first."""
    _stop.set()
    return {"stop_requested": True, "running": _lock.locked()}


def main() -> None:
    ap = argparse.ArgumentParser(prog="pipeline", description="Prosedur latih dari data sampai GPT")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "plan"):
        p = sub.add_parser(name)
        p.add_argument("--preset", choices=tuple(PRESETS), default="cepat")
        p.add_argument("--symbol", default="XAUUSD")
        p.add_argument("--proxy-bars", type=int, default=None)
        p.add_argument("--gpt-size", default=None)
        p.add_argument("--gpt-hours", type=float, default=None)
    sub.add_parser("status")
    a = ap.parse_args()
    if a.cmd == "status":
        print(json.dumps(status(), ensure_ascii=False, indent=1, default=str))
        return
    opts = {"proxy_bars": a.proxy_bars, "gpt_size": a.gpt_size, "gpt_hours": a.gpt_hours}
    if a.cmd == "plan":
        print(json.dumps(plan(a.preset, **opts), ensure_ascii=False, indent=1))
        return
    result = run(a.preset, a.symbol, **opts)
    print(json.dumps({k: result[k] for k in ("ok", "error")} | {"steps": [{k: s.get(k) for k in ("name", "status", "seconds")}
                                                                          for s in result["steps"]]}, ensure_ascii=False, indent=1))
    raise SystemExit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
