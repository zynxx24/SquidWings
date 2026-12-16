"""Receives the MT4 EA's stream and carries its orders back (see addons/trading/mt4/Mt4Bridge.mq4).

The EA pushes ticks, closed M5 bars, account and positions to ``/api/mt4/ingest`` and polls
``/api/mt4/commands`` for orders to run. Results come back on ``/api/mt4/result``.

Shared secret: every call from the EA must carry ``X-Bridge-Secret`` equal to
``MT4_BRIDGE_SECRET``. Without that variable the bridge is off. The panel reaches the
bridge through ``addons.trading.mt4_backend``, which uses the same order rules and the
same preview/confirm flow as MT5.
"""

from __future__ import annotations

import contextlib
import hmac
import json
import os
import secrets
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request
from fastapi.responses import PlainTextResponse

from addons.trading import journal
from addons.trading.quant import ticks
from brain.utils.logger import get_logger

logger = get_logger(__name__)

router = APIRouter(prefix="/api/mt4", tags=["mt4"])

BAR_KEEP = 6000
EA_VERSION = 2           # what Mt4Bridge.mq4 reports; an older EA lacks history resend and fast commands
MIN_HISTORY_BARS = 1610  # about a week of M5: enough to read levels and regimes
MAX_RESYNCS = 3
RESYNC_EVERY = 60        # seconds between requests for the EA to send its history again
EA_TIMEOUT = 15          # seconds without a message before the EA counts as gone
RESULT_WAIT = 8          # seconds to wait for the EA to report an order's outcome
IN_FLIGHT_WAIT = 30      # more seconds for a command the EA already took: its retries and the broker can be slow
RESULT_KEEP = 600        # a result nobody waits for any more is forgotten after this long
UNKNOWN = "unknown:"     # wait_result's answer when the EA took a command and never reported back
LAST_TICKS_EVERY = 30    # seconds between saves of each symbol's last quote, which a restart brings back


def _recording() -> bool:
    return os.getenv("MT4_RECORD_TICKS", "1").strip() != "0"


def _last_ticks_file() -> Path:
    return ticks.TICK_DIR / "last_ticks.json"


def _save_last_ticks(quotes: dict[str, dict[str, Any]]) -> None:
    path = _last_ticks_file()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(quotes), encoding="utf-8")
        tmp.replace(path)
    except OSError as exc:
        logger.debug(f"[mt4] last quotes not saved: {exc}")


def _load_last_ticks() -> dict[str, dict[str, Any]]:
    try:
        saved = json.loads(_last_ticks_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(saved, dict):
        return {}
    return {str(k): v for k, v in saved.items()
            if isinstance(v, dict) and {"bid", "ask", "time", "seen"} <= v.keys() and v.get("symbol") == k}


class Store:
    """Everything the EA has sent, plus the queue of commands waiting for it. Thread-safe."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.ticks: dict[str, dict[str, Any]] = {}
        self.bars: dict[str, deque[dict[str, Any]]] = {}
        self.bars_m1: dict[str, deque[dict[str, Any]]] = {}
        self.account: dict[str, Any] | None = None
        self.account_seen = 0.0
        self.positions: list[dict[str, Any]] = []
        self.orders: list[dict[str, Any]] = []
        self.deals: list[dict[str, Any]] = []
        self.resync_at = 0.0
        self.resyncs = 0
        self.commands: deque[dict[str, Any]] = deque()
        self.results: dict[str, str] = {}
        self.result_at: dict[str, float] = {}
        self.taken: dict[str, float] = {}      # handed to the EA, outcome not reported yet
        self.ticks_saved_at = 0.0

    def _merge_bars(self, symbol: str, timeframe: str, bars: list[dict[str, Any]]) -> None:
        """Add bars in time order. History can arrive after newer bars, as when an EA is attached late."""
        book = self.bars_m1 if timeframe == "M1" else self.bars
        series = book.get(symbol)
        if series is None or (series and min(b["t"] for b in bars) <= series[-1]["t"]):
            merged = {bar["t"]: bar for bar in series or ()} | {bar["t"]: bar for bar in bars}
            book[symbol] = deque((merged[t] for t in sorted(merged)), maxlen=BAR_KEEP)
        else:
            series.extend(sorted(bars, key=lambda bar: bar["t"]))

    @staticmethod
    def _save_bars(symbol: str, timeframe: str, bars: list[dict[str, Any]]) -> None:
        if not _recording():
            return
        try:
            ticks.append_bars(symbol, timeframe, bars)
        except OSError as exc:
            logger.debug(f"[mt4] bars not saved: {exc}")

    def _merge_deals(self, deals: list[dict[str, Any]]) -> None:
        """Keep every closed trade the EA reports, and put the new ones in the journal.

        That covers a stop, a target or a close in the terminal, which never pass through the panel.
        The EA sends only the latest 100, so the list here grows past that.
        """
        known = {int(deal["ticket"]) for deal in self.deals}
        fresh = [deal for deal in deals if int(deal["ticket"]) not in known]
        self.deals.extend(fresh)
        if fresh and _recording():
            journal.record_closes(fresh)

    def restore(self) -> int:
        """Bring back what was saved before a restart. Returns how many bar series came back."""
        saved = ticks.load_saved_bars() if _recording() else {}
        if _recording():
            self.deals = journal.saved_deals()
        quotes = _load_last_ticks() if _recording() else {}
        with self.lock:
            for (symbol, timeframe), bars in saved.items():
                if bars:
                    self._merge_bars(symbol, timeframe, bars)
            # The last quote of each symbol, with the time it arrived: on a weekend the EA sends none, and without
            # one the panel listed no symbol and drew no chart, though the bars were back. Its old ``seen`` keeps
            # the market reading as closed; the EA's next quote replaces it.
            for symbol, quote in quotes.items():
                self.ticks.setdefault(symbol, quote)
        return len(saved)

    def ingest(self, items: list[dict[str, Any]]) -> int:
        received: dict[tuple[str, str], list[dict[str, Any]]] = {}
        with self.lock:
            for item in items:
                kind = item.get("type")
                if kind == "tick":
                    self.ticks[item["symbol"]] = {**item, "seen": time.time()}
                    self._record_tick(item)
                elif kind == "bar":
                    bar = {"t": int(item["time"]), "o": float(item["o"]), "h": float(item["h"]),
                           "l": float(item["l"]), "c": float(item["c"]), "v": int(item.get("v", 0))}
                    received.setdefault((item["symbol"], str(item.get("tf") or "M5")), []).append(bar)
                elif kind == "account":
                    self.account = {k: v for k, v in item.items() if k not in ("type", "positions")}
                    self.account_seen = time.time()
                    self.positions = list(item.get("positions", []))
                    self.orders = list(item.get("orders", []))
                elif kind == "history":
                    self._merge_deals(list(item.get("deals", [])))
            for (symbol, timeframe), bars in received.items():
                self._merge_bars(symbol, timeframe, bars)
                self._save_bars(symbol, timeframe, bars)
            quotes = None
            if self.ticks and time.time() - self.ticks_saved_at >= LAST_TICKS_EVERY and _recording():
                self.ticks_saved_at, quotes = time.time(), {k: dict(v) for k, v in self.ticks.items()}
        if quotes is not None:
            _save_last_ticks(quotes)
        return len(items)

    @staticmethod
    def _record_tick(item: dict[str, Any]) -> None:
        if not _recording():
            return
        try:
            ticks.append(item["symbol"], time.time(), float(item["bid"]), float(item["ask"]))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            logger.debug(f"[mt4] tick not recorded: {exc}")

    def wants_history(self) -> bool:
        """True when a streamed symbol has too few bars to read the market. Asks a few times, a minute apart."""
        with self.lock:
            short = any(len(self.bars.get(symbol, ())) < MIN_HISTORY_BARS for symbol in self.ticks)
            if not short or self.resyncs >= MAX_RESYNCS or time.time() - self.resync_at < RESYNC_EVERY:
                return False
            self.resync_at = time.time()
            self.resyncs += 1
            return True

    def alive(self) -> bool:
        return self.account is not None and time.time() - self.account_seen < EA_TIMEOUT

    def pop_commands(self, limit: int = 20) -> list[dict[str, Any]]:
        """The commands for the EA. One its sender stopped waiting for is never handed out: the sender
        was told it failed, so running it later would open a trade nobody manages, at an old price."""
        now = time.time()
        with self.lock:
            out: list[dict[str, Any]] = []
            while self.commands and len(out) < limit:
                cmd = self.commands.popleft()
                if now - cmd.get("_at", now) > RESULT_WAIT:
                    logger.warning(f"[mt4] dropped a {cmd.get('action')} the EA picked up too late")
                    continue
                self.taken[cmd["id"]] = now
                out.append(cmd)
            return out

    def enqueue(self, cmd: dict[str, Any]) -> str:
        cid = secrets.token_hex(6)
        with self.lock:
            self.commands.append({**cmd, "id": cid, "_at": time.time()})
        return cid

    def _wait(self, cid: str, until: float) -> str | None:
        while time.time() < until:
            with self.lock:
                if cid in self.results:
                    self.result_at.pop(cid, None)
                    self.taken.pop(cid, None)
                    return self.results.pop(cid)
            time.sleep(0.02)
        return None

    def wait_result(self, cid: str, timeout: float) -> str | None:
        """The EA's answer. None: the EA never took the command, and it is withdrawn so it never runs.
        ``UNKNOWN...``: the EA took it but did not report; it may have been filled."""
        text = self._wait(cid, time.time() + timeout)
        if text is not None:
            return text
        with self.lock:
            queued = next((c for c in self.commands if c["id"] == cid), None)
            if queued is not None:
                self.commands.remove(queued)
                return None
            in_flight = cid in self.taken
        if not in_flight:
            return None
        text = self._wait(cid, time.time() + IN_FLIGHT_WAIT)
        if text is not None:
            return text
        with self.lock:
            self.taken.pop(cid, None)
        return f"{UNKNOWN} the EA took the command but did not report within {RESULT_WAIT + IN_FLIGHT_WAIT} s"

    def set_results(self, lines: list[str]) -> None:
        now = time.time()
        with self.lock:
            for line in lines:
                cid, _, outcome = line.partition("|")
                if cid:
                    self.results[cid] = outcome.strip()
                    self.result_at[cid] = now
            for old in [c for c, at in self.result_at.items() if now - at > RESULT_KEEP]:
                self.results.pop(old, None)
                self.result_at.pop(old, None)


store = Store()


SECRET_FILE = Path(__file__).resolve().parents[1] / "data" / "bridge_secret"


def bridge_secret() -> str:
    """The shared secret: MT4_BRIDGE_SECRET from .env if set, else the one the panel generated."""
    env = os.getenv("MT4_BRIDGE_SECRET", "").strip()
    if env:
        return env
    try:
        return SECRET_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def ensure_secret(rotate: bool = False) -> str:
    """Create the secret on first pairing (or on request). Stored with owner-only permissions."""
    if not rotate:
        current = bridge_secret()
        if current:
            return current
    secret = secrets.token_urlsafe(24)
    SECRET_FILE.parent.mkdir(parents=True, exist_ok=True)
    SECRET_FILE.write_text(secret + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):   # not every filesystem supports chmod (e.g. Windows)
        os.chmod(SECRET_FILE, 0o600)
    return secret


def _secret_ok(header: str | None) -> None:
    expected = bridge_secret()
    if not expected:
        raise HTTPException(403, "Bridge MT4 belum dipasangkan. Buka halaman trading, Koneksi, lalu Pasang EA.")
    if not header or not hmac.compare_digest(header, expected):
        raise HTTPException(401, "Secret bridge salah. Pasang ulang preset EA dari halaman trading (Koneksi, Pasang EA).")


@router.post("/ingest")
async def ingest(request: Request, x_bridge_secret: str | None = Header(default=None)) -> dict[str, Any]:
    _secret_ok(x_bridge_secret)
    body = await request.json()
    items = body if isinstance(body, list) else [body]
    n = store.ingest([i for i in items if isinstance(i, dict)])
    return {"ok": True, "received": n}


@router.get("/commands", response_class=PlainTextResponse)
def commands(ea: str = "", x_bridge_secret: str | None = Header(default=None)) -> str:
    _secret_ok(x_bridge_secret)
    lines = ["resync"] if store.wants_history() else []
    for c in store.pop_commands():
        lines.append("|".join(str(c.get(k, "")) for k in
                              ("id", "action", "symbol", "side", "volume", "sl", "tp", "comment", "ticket")))
    return "\n".join(lines)


@router.post("/result", response_class=PlainTextResponse)
async def result(request: Request, x_bridge_secret: str | None = Header(default=None)) -> str:
    _secret_ok(x_bridge_secret)
    text = (await request.body()).decode("utf-8", "replace")
    store.set_results([ln for ln in text.splitlines() if ln.strip()])
    return "ok"


__all__ = ["router", "store", "Store", "EA_TIMEOUT", "EA_VERSION", "MIN_HISTORY_BARS", "RESULT_WAIT", "UNKNOWN"]
