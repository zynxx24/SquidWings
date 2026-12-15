"""The training lab's API: the ensemble, the training procedure, the background trainer, free data, the reviews of the user's trades
and the council of twelve LLM analysts.

Everything that reads is open to the panel; everything that starts work (training, a data sync, a model call) needs the same
token as the other trading actions. Numbers that are not finite leave as null, because a browser cannot read NaN.
"""

from __future__ import annotations

import math
import threading
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from addons.trading.quant import (
    autotrain,
    council,
    ensemble,
    freedata,
    pipeline,
    rollback,
    rust_trader,
    tradereview,
)
from addons.trading.quant import brain as brain_mod
from addons.trading.web.mt5_api import _backend, guard
from addons.trading.web.quant_api import (
    SYMBOL_PATTERN,
    TF_PATTERN,
    BrainIn,
    _backend_or_none,
    _trader,
    council_news,
    council_trader,
)
from brain.utils.logger import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/api/quant", tags=["quant-lab"])


def clean[T](value: T) -> T:
    """The same shape of data with every NaN or infinite number replaced by None (JSON has no NaN)."""
    return cast(T, _finite(value))


def _finite(value: Any) -> Any:
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {k: _finite(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_finite(v) for v in value]
    return value


# ── the ensemble ─────────────────────────────────────────────────────────────
@router.get("/ensemble")
def ensemble_view(symbol: str = Query(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN),
                  timeframe: str = Query("H1", pattern=TF_PATTERN)) -> dict[str, Any]:
    """The weighted vote on the last closed bar, voter by voter, and the weights it uses with their rehearsal on the past."""
    try:
        view = ensemble.analyse(symbol, timeframe, _backend_or_none())
    except Exception as exc:  # noqa: BLE001 - shown on the panel
        view = {"ok": False, "abstain": True, "reason": f"{type(exc).__name__}: {exc}"[:200]}
    state = ensemble.load_state(symbol, timeframe) or {}
    keep = ("ok", "reason", "fitted_at", "rows", "bias", "voters", "rehearsal", "seconds", "hold")
    return clean({"view": view, "state": {k: state.get(k) for k in keep}, "refreshing": ensemble.is_refreshing(symbol, timeframe)})


@router.post("/ensemble/refresh", dependencies=[Depends(guard)])
def ensemble_refresh(body: BrainIn) -> dict[str, Any]:
    """Fit the voters' weights again on every call that has matured, in the background."""
    return {"started": ensemble.refresh_in_background(body.symbol, body.timeframe, _backend_or_none())}


# ── the Rust learner: trees picked by walk-forward profit ────────────────────
class RustIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN)
    timeframe: str = Field("M15", pattern=TF_PATTERN)
    mode: str = Field("auto", pattern=r"^(auto|search|refit|explore)$")


class AlwaysIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    on: bool


@router.get("/rust")
def rust_view(symbol: str = Query(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN),
              timeframe: str = Query("M15", pattern=TF_PATTERN)) -> dict[str, Any]:
    """The Rust model of one symbol and timeframe: its exam against the trivial rules, the walk-forward by date, what it earned on
    rows after its training, and what it says about the bar that just closed. Nothing here waits for a long computation."""
    backend = _backend_or_none()
    out = rust_trader.status(symbol, timeframe, backend)
    out["view"] = rust_trader.live(symbol, timeframe, backend) if out.get("model") else None
    return clean(out)


@router.post("/rust/always", dependencies=[Depends(guard)])
def rust_always(body: AlwaysIn) -> dict[str, Any]:
    """Pause or resume the search that never stops. The choice is kept in a file, so it holds across restarts."""
    return rust_trader.set_always(body.on)


@router.post("/rust/train", dependencies=[Depends(guard)])
def rust_train(body: RustIn) -> dict[str, Any]:
    """Learn now, in the background: ``auto`` (a refit, or a full search when due), ``search`` or ``refit``."""
    return {"started": rust_trader.train_in_background(body.symbol, body.timeframe, _backend_or_none(), mode=body.mode)}


# ── the training procedure and the background trainer ───────────────────────
class PipelineIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: str = Field("cepat", pattern=r"^(cepat|penuh)$")
    symbol: str = Field("XAUUSD", min_length=1, max_length=32, pattern=SYMBOL_PATTERN)
    proxy_bars: int | None = Field(None, ge=0, le=400_000)
    gpt_size: str | None = Field(None, pattern=r"^(fast|base|large|xl)$")
    gpt_hours: float | None = Field(None, gt=0, le=72)


def _free_block() -> dict[str, Any]:
    """The free data's last sync, from the summary written then: reading the archives again on every poll would be slow."""
    state = freedata.read_state()
    return {"last_sync": state.get("last_sync"), "sources": state.get("sources", {}),
            "data": state.get("summary") or {"proxy": freedata.proxy_info()}}


@router.get("/training")
def training(symbol: str | None = Query(None, min_length=1, max_length=32, pattern=SYMBOL_PATTERN),
             timeframe: str = Query("H1", pattern=TF_PATTERN)) -> dict[str, Any]:
    """What is training and what was kept: the background trainer, the procedure, the free data and the weights that paid."""
    out: dict[str, Any] = {"auto": autotrain.status(), "pipeline": pipeline.status(), "free": _free_block(),
                           "presets": {name: pipeline.plan(name) for name in pipeline.PRESETS}}
    if symbol:
        out["weights"] = [{k: m.get(k) for k in ("id", "label", "saved_at", "from", "to", "trades", "sum_r", "avg_r", "win_rate", "t_stat")}
                          for m in rollback.saved_weights(symbol, timeframe)]
        out["brain"] = {k: brain_mod.get_brain(symbol, timeframe).status().get(k) for k in ("state", "ready", "trained_at", "engine", "rollback")}
    return clean(out)


@router.post("/pipeline/run", dependencies=[Depends(guard)])
def pipeline_run(body: PipelineIn) -> dict[str, Any]:
    """Start the training procedure in the background: data, trees, and (the full preset) out-of-fold guesses and the GPT."""
    try:
        return pipeline.start(body.preset, body.symbol, proxy_bars=body.proxy_bars, gpt_size=body.gpt_size, gpt_hours=body.gpt_hours)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/pipeline/stop", dependencies=[Depends(guard)])
def pipeline_stop() -> dict[str, Any]:
    return pipeline.stop()


@router.post("/free/sync", dependencies=[Depends(guard)])
def free_sync() -> dict[str, Any]:
    """Fetch the free sources now (PAXG, the daily series, positioning, yields), in the background."""
    if not _free_lock.acquire(blocking=False):
        return {"started": False, "reason": "sinkron data gratis sedang jalan"}

    def work() -> None:
        try:
            freedata.sync()
        except Exception as exc:  # noqa: BLE001 - the status page shows each source's own result
            logger.warning(f"[freedata] manual sync failed: {exc}")
        finally:
            _free_lock.release()

    threading.Thread(target=work, name="free-sync", daemon=True).start()
    return {"started": True}


_free_lock = threading.Lock()


# ── the reviews of the user's own trades ─────────────────────────────────────
class Unavailable:
    """Stands in for the model when none can be reached: the trade keeps its measurements and says why there are no words."""

    available = False
    model = ""
    last_error = ""

    def __init__(self, why: str) -> None:
        self.why_unavailable = why

    def ask_text(self, prompt: str, system: str) -> None:
        return None

    def close(self) -> None:
        return None


def review_trader(calls: int) -> Any:
    """The trading LLM for ``calls`` readings, or a stand-in that says why there is none."""
    try:
        return _trader(None, max(1, calls), "trading-review")
    except HTTPException as exc:
        return Unavailable(str(exc.detail))


class OpenIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ticket: int = Field(..., ge=0)


@router.get("/reviews")
def reviews(limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    return clean({"reviews": tradereview.listing(limit), "summary": tradereview.summary(), "auto": tradereview.enabled(),
                  "max_per_day": tradereview.max_per_day()})


@router.post("/reviews/run", dependencies=[Depends(guard)])
def reviews_run() -> dict[str, Any]:
    """Read the user's closed trades that are not read yet, now (at most two model calls)."""
    return clean(tradereview.sweep(_backend(), review_trader, max_new=2))


@router.post("/reviews/open", dependencies=[Depends(guard)])
def reviews_open(body: OpenIn) -> dict[str, Any]:
    """One model call: read an open position of the user's as if it were closed at the price now. Nothing is saved."""
    backend = _backend()
    position = next((p for p in backend.positions() if int(p["ticket"]) == body.ticket), None)
    if position is None:
        raise HTTPException(404, "Posisi itu tidak terbuka.")
    return clean(tradereview.review_open(position, review_trader(1)))


# ── the council of twelve analysts ───────────────────────────────────────────
@router.get("/council")
def council_view(symbol: str | None = Query(None, min_length=1, max_length=32, pattern=SYMBOL_PATTERN),
                 timeframe: str | None = Query(None, pattern=TF_PATTERN), limit: int = Query(12, ge=1, le=100)) -> dict[str, Any]:
    """The council's card: its settings, the last round with every seat's vote, the record beside chance, and the gate."""
    cfg = council.load_config()
    return clean(council.status(symbol or cfg["symbol"] or "XAUUSD", timeframe or cfg["timeframe"], limit=limit))


class CouncilRunIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    symbol: str = Field(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN)
    timeframe: str = Field("H1", pattern=TF_PATTERN)


@router.post("/council/run", dependencies=[Depends(guard)])
def council_run(body: CouncilRunIn) -> dict[str, Any]:
    """Twelve model calls on the bar that closed last, in the background: the card shows the round when it is done."""
    backend = _backend()
    try:
        return council.ask_now(backend, body.symbol, body.timeframe, council_trader, news=lambda: council_news(body.symbol))
    except council.CouncilError as exc:
        raise HTTPException(409, str(exc)) from exc


class CouncilConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    enabled: bool | None = None
    symbol: str | None = Field(None, min_length=1, max_length=32, pattern=SYMBOL_PATTERN)
    timeframe: str | None = Field(None, pattern=TF_PATTERN)
    max_calls_day: int | None = Field(None, ge=council.CALLS_MIN, le=council.CALLS_MAX)
    claude: bool | None = None


@router.post("/council/config", dependencies=[Depends(guard)])
def council_config(body: CouncilConfigIn) -> dict[str, Any]:
    """Switch the council on or off for one symbol and timeframe, set the day's call budget, and seat Claude or not."""
    try:
        return council.save_config(body.model_dump(exclude_none=True))
    except council.CouncilError as exc:
        raise HTTPException(422, str(exc)) from exc
