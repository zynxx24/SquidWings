"""HTTP API of the trading page beside the account itself (``mt5_api``): AI trading, the EA's bridge, and the council's model.

* GET  /api/quant/ai/status              everything the page shows of the run: the gate, the test trades, the hearings, the council
* GET  /api/quant/ai/trade/{id}, /rules one trade with its hearing; the rules in force with their record
* POST /api/quant/ai/start, /ai/stop     the one button (guarded)
* GET  /api/quant/bridge                 whether the MT4 EA is paired and streaming; POST /bridge/pair makes its preset (guarded)
* GET  /api/quant/llm, /llm/models       the model the seats ask, and the ones to choose from; POST /llm changes it (guarded)
* GET  /api/quant/bars                   daily and weekly candles for the chart
* GET  /api/quant/considerations         price levels, market clocks, seasonality and the cycle, for the chat tool's ``levels``
* GET  /api/quant/server                 whether this process still runs the code on disk

Reading needs no token, as on the account API. Everything that changes something goes through the same guard as an order. Numbers
that are not finite leave as null, because a browser cannot read NaN.
"""

from __future__ import annotations

import datetime as dt
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, cast

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi import Path as PathParam
from pydantic import BaseModel, ConfigDict, Field

from addons.trading import news as market_news
from addons.trading.quant import ai_trading, autotrain, council, llm_trader, memory, playbook
from addons.trading.web.mt5_api import _backend, _view_backend, guard
from brain.utils.logger import get_logger

logger = get_logger(__name__)
router = APIRouter(prefix="/api/quant", tags=["quant"])
SYMBOL_PATTERN = r"^[A-Za-z0-9._-]+$"
QUIET_AFTER_S = 600.0     # no new quote for this long: the market is closed (weekend, holiday) or the feed is down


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


# ── what the background loops are given ──────────────────────────────────────
def backend_or_none() -> Any:
    try:
        return _view_backend()
    except HTTPException:            # not connected: the saved history still trains the models
        return None


def council_trader(calls: int) -> llm_trader.LLMTrader:
    """One seat of the council: the model saved for trading, for ``calls`` calls. Only a model a Router provider really serves: a
    wrong id fails here, with its reason, and not in the middle of a round."""
    try:
        served = llm_trader.served_models_sync()["models"]
    except Exception as exc:  # noqa: BLE001 - providers unreachable: the round says so if the model fails
        logger.warning(f"[quant] could not list the Router's models: {exc}")
        served = []
    chosen, problem = llm_trader.resolve_model(llm_trader.load_config()["model"], served)
    if problem:
        raise council.CouncilError(problem)
    return llm_trader.LLMTrader(chosen, max_calls=max(1, calls), timeout_s=council.SEAT_TIMEOUT_S, session_tag="trading-council")


def council_news(symbol: str) -> dict[str, Any]:
    """What the council's news seat reads: the news desk's view of the symbol with the headlines written out (``brief``; without it
    the seat saw only the mood label). Sources past their time are fetched first: nothing else asks for news between two bars, so
    the copy at hand would be a bar old."""
    found: dict[str, Any] = market_news.get_desk().snapshot(symbol)
    found["brief"] = market_news.brief(found)
    return found


# ── AI trading ───────────────────────────────────────────────────────────────
class AiStartIn(BaseModel):
    model_config = ConfigDict(extra="forbid")   # a setting this server does not know is refused, not silently dropped
    symbol: str = Field(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN)
    timeframes: list[str] = Field(list(ai_trading.FRAMES), min_length=1, max_length=len(memory.TIMEFRAMES))


@router.get("/ai/status")
def ai_status() -> dict[str, Any]:
    found = ai_trading.status()
    offset = memory.clock_offset(backend_or_none(), found["symbol"], time.time()) if found["symbol"] else 0.0
    training = autotrain.status()
    return clean({**found, "clock_offset": offset, "training": {k: training[k] for k in ("enabled", "running", "waiting", "log")}})


@router.get("/ai/trade/{trade_id}")
def ai_trade(trade_id: str = PathParam(..., pattern=r"^[0-9a-f]{12}$")) -> dict[str, Any]:
    """One test trade with its whole hearing: the twelve seats, Claude's 5W1H and the comparison."""
    found = ai_trading.trade(trade_id)
    if found is None:
        raise HTTPException(404, "Trade itu tidak ada di catatan.")
    return clean(found)


@router.get("/ai/rules")
def ai_rules() -> dict[str, Any]:
    """The seats' rules and lessons with how often the seat was right with and without each, and the ones deleted last."""
    return clean(ai_trading.rules())


@router.post("/ai/start", dependencies=[Depends(guard)])
def ai_start(body: AiStartIn) -> dict[str, Any]:
    """Decide on every closed bar from now on. Test trades first; a real order only once they passed the gate."""
    backend = _backend()
    try:
        backend.tick(body.symbol)
    except Exception as exc:  # noqa: BLE001 - an unknown symbol or a dead feed, said plainly
        raise HTTPException(409, f"Harga {body.symbol} tidak bisa dibaca: {exc}") from exc
    try:
        ai_trading.start(body.symbol, body.timeframes)
    except ValueError as exc:               # AiTradingError and CouncilError: their text is for the page
        raise HTTPException(409, str(exc)) from exc
    return ai_status()


@router.post("/ai/stop", dependencies=[Depends(guard)])
def ai_stop() -> dict[str, Any]:
    """Nothing new opens. What is open is still followed to its stop, target or time."""
    ai_trading.stop()
    return ai_status()


@router.get("/bars")
def slow_bars(symbol: str = Query(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN), tf: str = Query("D1", pattern=r"^(D1|W1)$"),
              count: int = Query(300, ge=1, le=1000)) -> dict[str, Any]:
    """Daily or weekly candles for the chart, the one still forming included: the terminal's M5 bars reach only weeks back."""
    days = memory.daily_history(symbol, memory.history_m5(symbol, backend_or_none()))
    return clean({"symbol": symbol, "tf": tf, "bars": memory.resample(days, memory.TIMEFRAMES[tf], math.inf)[-count:]})


def stop_order_senders() -> list[str]:
    """Stop what sends orders by itself, when the account is disconnected."""
    if not ai_trading.load_config()["running"]:
        return []
    ai_trading.stop()
    return ["AI trading"]


# ── the EA's bridge (one click, no typing) ───────────────────────────────────
def _bridge_url(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/api/mt4"


def _set_file(secret: str, url: str) -> str:
    """An MT4 preset (.set) with the EA inputs filled in. Load it once in the EA's Inputs tab."""
    return "\n".join([
        f"BridgeUrl={url}",
        f"BridgeSecret={secret}",
        "AllowTrading=false",
        "TickThrottleMs=200",
        "PositionsEverySec=1",
        "CommandsEveryMs=250",
        "SymbolsCsv=EURUSD,GBPUSD,XAUUSD",
        "MaxSlippage=20",
        "HISTORY_BARS=5000",
        "",
    ])


@router.get("/bridge")
def bridge_status() -> dict[str, Any]:
    from addons.trading.web.mt4_bridge import EA_VERSION, bridge_secret, store

    with store.lock:
        symbols = sorted(store.ticks)
        # The EA skips unchanged quotes, so a quiet market has old tick times. The account heartbeat
        # (sent every few seconds) is the real "last message" time.
        seen = max([store.account_seen, *(t.get("seen", 0) for t in store.ticks.values())])
        quoted = max((float(t.get("seen", 0)) for t in store.ticks.values()), default=0.0)
        newest = max((series[-1]["t"] for series in store.bars.values() if series), default=None)
    return {
        "paired": bool(bridge_secret()),
        "ea_online": store.alive(),
        "account": store.account.get("login") if store.account else None,
        "live": bool(store.account.get("live")) if store.account else False,
        "symbols": symbols,
        "trading_allowed": bool(store.account.get("trade_allowed")) if store.account else False,
        "ea_outdated": store.account is not None and int(store.account.get("ver") or 1) < EA_VERSION,
        "bars": {s: len(store.bars.get(s, [])) for s in symbols},
        "last_message_s_ago": round(time.time() - seen, 1) if seen else None,
        # The newest M5 bar (MT4 server time, as the terminal prints it) and whether quotes stopped, so a weekend or a feed that
        # went quiet reads as such instead of as "no chart".
        "data": {"last_bar": _server_time(newest), "quotes": len(symbols),
                 "market_closed": not quoted or time.time() - quoted > QUIET_AFTER_S},
    }


def _server_time(t: int | None) -> str | None:
    """A bar time from MT4 (seconds in the broker's own clock) as the terminal shows it."""
    return None if t is None else dt.datetime.fromtimestamp(int(t), tz=dt.UTC).strftime("%Y-%m-%d %H:%M")


@router.post("/bridge/pair", dependencies=[Depends(guard)])
def bridge_pair(request: Request, rotate: bool = False) -> dict[str, Any]:
    """Create the shared secret (once) and return the EA preset. Rotating disconnects the EA until it is reloaded."""
    from addons.trading.web.mt4_bridge import ensure_secret

    url = _bridge_url(request)
    return {
        "bridge_url": url,
        "preset_name": "Mt4Bridge.set",
        "preset": _set_file(ensure_secret(rotate=rotate), url),
        "steps": [
            "Di MetaTrader 4: File > Open Data Folder > MQL4 > Experts, salin Mt4Bridge.mq4 lalu compile (F7).",
            "Tools > Options > Expert Advisors: centang 'Allow WebRequest for listed URL' dan tambahkan " + url + ".",
            "Pasang Mt4Bridge di chart EURUSD (satu chart saja). Di tab Common, centang 'Allow live trading' hanya jika memang mau kirim order.",
            "Di tab Inputs, tekan Load lalu pilih Mt4Bridge.set yang diunduh dari halaman ini.",
        ],
    }


# ── the council's model ──────────────────────────────────────────────────────
class LlmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field("", max_length=200)


@router.get("/llm")
def llm_settings() -> dict[str, Any]:
    cfg = llm_trader.load_config()
    served = llm_trader._served["models"]          # the cached list only: this page load must not wait on providers
    default, problem = llm_trader.resolve_model("", served)
    _, model_problem = llm_trader.resolve_model(cfg["model"], served) if cfg["model"] else ("", "")
    return {**cfg, "default_model": default, "default_problem": problem, "model_problem": model_problem}


@router.post("/llm", dependencies=[Depends(guard)])
def llm_save(body: LlmIn) -> dict[str, Any]:
    llm_trader.save_config(body.model)
    return llm_settings()


@router.get("/llm/models")
async def llm_models(refresh: bool = False) -> dict[str, Any]:
    """The models each Router-page provider serves, by provider. Spends no tokens."""
    try:
        return await llm_trader.list_models(force=refresh)
    except Exception as exc:  # noqa: BLE001 - an empty list with the reason beats a 500
        return {"groups": [], "models": [], "recent": [], "default": "", "default_problem": "", "errors": [str(exc)[:200]]}


# ── the trader's checklist: levels, time, cycles ─────────────────────────────
@router.get("/considerations")
def considerations(symbol: str = Query(..., min_length=1, max_length=32, pattern=SYMBOL_PATTERN),
                   timeframe: str = Query("H1", pattern=r"^(M5|M15|M30|M45|H1|H4|D1|W1)$")) -> dict[str, Any]:
    """What the council's level and time seats read, in full: pivot and Fibonacci levels and where they meet, the market's clocks and
    next events, what each New York hour and weekday did before (with its test), and the dominant cycle (with its test)."""
    backend = backend_or_none()
    now = time.time()
    offset = memory.clock_offset(backend, symbol, now)
    seconds = memory.BASE_SECONDS if timeframe == "M5" else memory.TIMEFRAMES[timeframe]
    base = memory.history_m5(symbol, backend)
    bars = memory.resample(base, seconds, now + offset) if timeframe == "M5" else memory.closed_bars(symbol, timeframe, base, now + offset)
    price, digits = None, 5
    if backend is not None:
        try:
            tick = backend.tick(symbol)
            price = (float(tick["bid"]) + float(tick["ask"])) / 2
            digits = int(backend.symbol_spec(symbol).get("digits", 5))
        except Exception as exc:  # noqa: BLE001 - no live price: the last close stands in for it
            logger.debug(f"[quant] {symbol}: no live price for the checklist: {exc}")
    try:
        view = playbook.considerations(bars, seconds, now, price=price, digits=digits, key=(symbol, timeframe), offset=offset)
    except Exception as exc:  # noqa: BLE001 - said plainly in the answer
        raise HTTPException(502, f"Checklist gagal dihitung: {exc}") from exc
    view.update(symbol=symbol, timeframe=timeframe, bars=len(bars), digits=digits, clock_offset=offset)
    return clean(view)


# ── is this server running the code on disk? ───────────────────────────────
# The page is read from disk on every load, but the Python stays what it was when the server
# started, so a new page can talk to an old server.
_ROOT = Path(__file__).resolve().parents[3]
_loaded: dict[str, float] = {}


def _own_modules() -> dict[str, float]:
    """The project's own loaded modules and their file's modification time now."""
    out: dict[str, float] = {}
    for module in list(sys.modules.values()):
        name = getattr(module, "__file__", None)
        if not name:
            continue
        path = Path(name)
        if not path.is_absolute() or ".venv" in path.parts or _ROOT not in path.parents:
            continue
        try:
            out[path.relative_to(_ROOT).as_posix()] = path.stat().st_mtime
        except (OSError, ValueError):
            continue
    return out


def changed_since_start() -> list[str]:
    """Files whose code changed after this server loaded them: the server needs a restart to run it."""
    now = _own_modules()
    for path, mtime in now.items():
        _loaded.setdefault(path, mtime)        # a module loaded later was loaded as it is now
    return sorted(path for path, mtime in now.items() if mtime > _loaded[path] + 1)


_loaded.update(_own_modules())
_STARTED = time.time()


@router.get("/server")
def server_code() -> dict[str, Any]:
    changed = changed_since_start()
    return {"started": _STARTED, "pid": os.getpid(), "stale": bool(changed), "changed": changed[:20]}
