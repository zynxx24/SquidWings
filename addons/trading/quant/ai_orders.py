"""Real orders for the AI trading run: the test trade that just opened, sent to the terminal with the same stop and target.

``ai_trading`` calls ``open_for`` only after the test trades passed the gate, and once more asks ``may_send`` here. The limits are
built in, not settings the page can loosen:

* a real-money account is refused unless the run was started with ``allow_live`` **and** ``MT5_ALLOW_LIVE=1`` is in the environment;
* one position at a time per timeframe, ``LOTS`` big, through the same checks as a manual order (``mt5_rules``: volume, stop levels, the share of
  equity its stop may lose);
* nothing new opens for the rest of a (UTC) day whose equity fell ``MAX_DAY_LOSS_PCT`` below where the day began, after ``MAX_ERRORS``
  failed orders in a row (until Start is pressed again), or when more than 3 of the last 10 real trades lost;
* a position this run did not open is never touched.

The stop and the target sit in the terminal, so a position keeps its exits when this app stops. The end of the hold is closed from
here. The state (``new_state``) is a plain dict kept in the run's book, so a restart goes on managing the same position.
"""

from __future__ import annotations

import contextlib
from typing import Any

from addons.trading import journal, mt5_rules
from brain.utils.logger import get_logger

logger = get_logger(__name__)
LOTS = 0.01
MAX_DAY_LOSS_PCT = 2.0
MAX_ERRORS = 3
CONFIRM_GRACE_S = 15.0          # a new position may take a few reports to appear in the terminal's list
UNCONFIRMED_WAIT_S = 120.0      # how long an order with no answer is looked for before it counts as not filled
CLOSE_RETRY_S = 30.0            # a refused close is asked again after this long
RECENT, MAX_LOSSES = 10, 3
KEEP = 200
COMMENT = "ai trading"


def new_state() -> dict[str, Any]:
    return {"live": None, "unconfirmed": None, "errors": 0, "day": -1, "day_equity": 0.0, "note": "", "closed": []}


def _account(backend: Any, allow_live: bool) -> dict[str, Any]:
    account: dict[str, Any] = backend.account()
    if account.get("live") and (not allow_live or mt5_rules.check_account(account)):
        raise PermissionError("akun ini uang riil: order sungguhan hanya dikirim ke akun demo")
    return account


def _watch_day(state: dict[str, Any], equity: float, now: float) -> None:
    day = int(now // 86400)
    if day != state["day"]:
        state.update(day=day, day_equity=equity)


def may_send(state: dict[str, Any], backend: Any, now: float, *, allow_live: bool = False) -> str:
    """Why no real order may go out now, or an empty string."""
    if backend is None:
        return "terminal belum terhubung"
    if state["live"] or state["unconfirmed"]:
        return "posisi sebelumnya masih terbuka"
    if state["errors"] >= MAX_ERRORS:
        return f"{MAX_ERRORS} order gagal berturut-turut ({state['note']}); tekan Stop lalu Start untuk mencoba lagi"
    losses = sum(1 for c in state["closed"][-RECENT:] if float(c.get("profit") or 0.0) < 0)
    if losses > MAX_LOSSES:
        return f"{losses} dari {RECENT} order sungguhan terakhir rugi, batasnya {MAX_LOSSES}"
    try:
        equity = float(_account(backend, allow_live)["equity"])
    except Exception as exc:  # noqa: BLE001 - said on the page; nothing is sent to an account that cannot be read
        return str(exc)[:200]
    _watch_day(state, equity, now)
    if state["day_equity"] and state["day_equity"] - equity >= state["day_equity"] * MAX_DAY_LOSS_PCT / 100:
        return f"rugi hari ini menyentuh {MAX_DAY_LOSS_PCT:g}% ekuitas"
    return ""


def _problems(backend: Any, order: dict[str, Any], entry: float) -> list[str]:
    """The checks a manual order passes, and the share of equity its stop puts at risk."""
    spec = backend.symbol_spec(order["symbol"])
    problems = mt5_rules.check_order(order, spec, backend.tick(order["symbol"]))
    equity = float(backend.account()["equity"])
    if equity <= 0:
        return [*problems, "ekuitas akun nol"]
    money = mt5_rules.risk_at_stop(order["volume"], backend.risk_per_lot(order["symbol"], order["side"], entry, order["sl"]))
    return problems + mt5_rules.check_risk({"pct_of_equity": round(money / equity * 100, 2)})


def open_for(state: dict[str, Any], backend: Any, trade: dict[str, Any], now: float, *, allow_live: bool = False) -> str:
    """Send the order of one test trade. Returns what happened in words; the position is in ``state["live"]`` once it is open."""
    why = may_send(state, backend, now, allow_live=allow_live)
    if why:
        return f"order sungguhan ditahan: {why}"
    order = {"symbol": trade["symbol"], "side": trade["side"], "volume": LOTS, "sl": trade["sl"], "tp": trade["tp"],
             "comment": f"{COMMENT} {trade['timeframe']}"}
    wanted = {"trade": trade["id"], "symbol": trade["symbol"], "side": trade["side"], "entry": trade["entry"], "sl": trade["sl"],
              "tp": trade["tp"], "lots": LOTS, "opened": now, "closes": trade["hold_until"], "comment": order["comment"]}
    before: list[int] = []
    result: dict[str, Any] = {}
    try:
        problems = _problems(backend, order, float(trade["entry"]))
        if not problems:
            before = [int(p["ticket"]) for p in backend.positions()]
            result = backend.send(order)
    except Exception as exc:  # noqa: BLE001 - a broker error is one failed order
        problems = [str(exc)[:160]]
    if problems:
        return _failed(state, "; ".join(problems)[:200])
    ticket = (result.get("order") or result.get("deal")) if result.get("ok") else None
    if ticket:
        state["errors"] = 0
        _track(state, int(ticket), wanted)
        return f"order sungguhan {trade['side']} {LOTS} lot terkirim (tiket {ticket})"
    if result.get("unknown"):
        state["unconfirmed"] = {"at": now, "before": before, "wanted": wanted}
    return _failed(state, str(result.get("comment") or "ditolak tanpa alasan")[:200])


def _failed(state: dict[str, Any], note: str) -> str:
    state["errors"] += 1
    state["note"] = note
    logger.warning(f"[ai-orders] {note}")
    return f"order sungguhan gagal: {note}"


def _track(state: dict[str, Any], ticket: int, wanted: dict[str, Any]) -> None:
    state["unconfirmed"] = None
    state["live"] = {**wanted, "ticket": ticket, "profit": 0.0}
    journal.record({"event": "order", "ticket": ticket, "symbol": wanted["symbol"], "side": wanted["side"], "volume": wanted["lots"],
                    "sl": wanted["sl"], "tp": wanted["tp"], "reason": f"AI trading, trade uji {wanted['trade']}", "source": "auto"})


def manage(state: dict[str, Any], backend: Any, now: float) -> str:
    """Follow the open position: find an order that got no answer, notice a close at the stop or target, close at the end of the hold."""
    if backend is None or not (state["live"] or state["unconfirmed"]):
        return ""
    positions = {int(p["ticket"]): p for p in backend.positions()}
    if state["unconfirmed"]:
        return _find(state, positions, now)
    live = state["live"]
    pos = positions.get(int(live["ticket"]))
    if pos is None:
        if now - float(live["opened"]) < CONFIRM_GRACE_S:
            return ""
        return _closed(state, "SL, TP, atau ditutup di terminal", now)
    live["profit"] = round(float(pos.get("profit") or 0.0) + float(pos.get("swap") or 0.0), 2)
    live["price"] = pos.get("price")
    if now < float(live["closes"]) or now < float(live.get("close_retry_at") or 0.0):
        return ""
    try:
        result = backend.close(int(live["ticket"]), float(pos.get("volume") or live["lots"]))
    except Exception as exc:  # noqa: BLE001 - asked again after a pause; the stop and target still stand in the terminal
        result = {"ok": False, "comment": str(exc)[:160]}
    if result.get("ok"):
        return _closed(state, "batas waktu", now)
    live["close_retry_at"] = now + CLOSE_RETRY_S
    return f"posisi {live['ticket']} belum bisa ditutup: {result.get('comment') or 'ditolak'}"


def _find(state: dict[str, Any], positions: dict[int, dict[str, Any]], now: float) -> str:
    pending = state["unconfirmed"]
    wanted = pending["wanted"]
    for ticket, p in positions.items():
        if (ticket not in pending["before"] and p.get("symbol") == wanted["symbol"] and p.get("side") == wanted["side"]
                and str(p.get("comment") or "").startswith(str(wanted["comment"]))):
            state["errors"] = 0
            _track(state, ticket, wanted)
            return f"order yang belum terjawab ternyata terbuka (tiket {ticket})"
    if now - float(pending["at"]) < UNCONFIRMED_WAIT_S:
        return ""
    state["unconfirmed"] = None
    return f"order tanpa jawaban tidak menjadi posisi setelah {UNCONFIRMED_WAIT_S:.0f} detik"


def _closed(state: dict[str, Any], why: str, now: float) -> str:
    live = state["live"]
    state["closed"] = [*state["closed"], {**live, "closed": now, "why": why}][-KEEP:]
    state["live"] = None
    with contextlib.suppress(OSError):
        journal.record({"event": "close", "ticket": live["ticket"], "symbol": live["symbol"], "volume": live["lots"],
                        "profit": live["profit"], "source": "auto"})
    return f"posisi {live['ticket']} tertutup ({why}), hasil {live['profit']:+.2f}"


__all__ = ["new_state", "may_send", "open_for", "manage", "LOTS", "MAX_DAY_LOSS_PCT"]
