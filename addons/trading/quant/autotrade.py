"""Auto trade: the brain (and the LLM) open real positions, and a trailing stop is the only way out.

One run watches one symbol on one intraday timeframe. On every closed bar it asks the brain
(``brain.analyse``) and, in the ``llm`` and ``agree`` modes, the analyst LLM with the same
evidence the panel's "Analisa sekarang" gives it. When there is a side to take and no position
of its own is open, it sends one order at a fixed lot with a real stop and **no take profit**:
the target only arms the trailing stop (``trail``). From then on, every poll, the stop is moved
in the terminal (``backend.modify``) as the trail tightens, and never widened. The hold ends the
position at the latest.

Modes: ``brain`` trades the brain's best plan when the brain would take it; ``llm`` trades what
the analyst LLM answers (its stop, target and trail); ``agree`` needs both on the same side;
``rust`` trades the plan the Rust model picks (only once it passed its exam, with the chance it gave the call);
``rust_llm`` asks the analyst LLM only when the Rust model would trade, and trades only when the LLM names the same side;
``dewan`` trades the side the twelve-seat council (``council``) votes on the bar, with the reference stop and target, and
only while the council's own simulated record passes the 10/3 gate (``council.gate``).

It sends orders without a confirm dialog, so these limits are built in, not settings:

* A live account is refused unless ``allow_live`` was set explicitly when the run was started **and**
  ``MT5_ALLOW_LIVE=1`` is in the environment: the page cannot loosen what the owner set there.
* One position at a time, at the lot given, never above ``MAX_LOTS`` or ``MT5_MAX_VOLUME``.
* Every order passes the same checks as a manual one (``mt5_rules``: volume step and limits, stop
  levels) and its stop may not risk more than ``MT5_MAX_RISK_PCT`` of equity.
* The run ends on its own at its time limit, when the equity drops ``max_daily_loss_pct`` below
  the day's starting equity, when more than ``max_losses_of_10`` of its last 10 closed trades lost (the
  owner's ratio: 10 trades, at most 3 lost), or after ``MAX_ERRORS`` failed orders in a row. Positions it
  did not open are never touched.

Every decision and every stop move goes to a JSONL file in ``addons/trading/data/autotrade/`` and to
the trade journal, and the analyst's journal gets each plan, so the LLM sees how its trailing
plans ended on the next call.
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from addons.trading import journal, mt5_rules
from addons.trading.quant import analyst, council, ensemble, memory, rust_trader, sessions, trail
from brain.utils.logger import get_logger

logger = get_logger(__name__)

MODES = ("brain", "llm", "agree", "ensemble", "rust", "rust_llm", "dewan")   # ensemble: many voters with adaptive weights decide the side (see ensemble.py)
                                                          # rust: the plan the Rust model picks, only once it passed its exam (rust_trader.py)
                                                          # rust_llm: the same, and the analyst LLM must name the same side
                                                          # dewan: the twelve-seat LLM council, only past its 10/3 gate (council.py)
LLM_MODES = ("llm", "agree", "rust_llm")
RECENT_TRADES = 10              # the window of the ratio: this many closed trades ...
DEFAULT_MAX_LOSSES = 3          # ... of which at most this many may have lost (0 switches the stop off)
POLL_S = 2.0
BAR_GRACE_S = 15
FIRST_LATE_S = 60               # a run started later than this after a bar close waits for the next close
# The council's round on this bar is still sitting: no decision yet, and the bar is asked again on the next cycle.
PENDING: dict[str, Any] = {"side": 0, "source": "dewan", "why": "dewan masih bersidang"}
MODIFY_RETRY_MAX_S = 60         # a refused stop move is tried again, waiting longer each time up to this
MAX_LOTS = 1.0
MAX_HOURS = 24 * 7
MAX_ERRORS = 3
MIN_STOP_SPREADS = 4            # a stop closer than this many spreads is widened: the broker would refuse it
CONFIRM_GRACE_S = 15            # a new position may take a few reports to appear in the terminal's list
UNCONFIRMED_WAIT_S = 120        # how long an order with no answer is looked for before it counts as not filled
FOLDER = Path(__file__).resolve().parents[1] / "data" / "autotrade"
KEEP_LOG = 200


@dataclass
class Live:
    ticket: int
    side: int
    entry: float
    stop: float
    target_level: float | None
    opened: float
    closes: float
    lots: float
    state: trail.TrailState
    source: str
    why: str = ""
    plan_id: str = ""
    last_seen: dict[str, Any] = field(default_factory=dict)
    modify_failed: int = 0
    modify_retry_at: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {"ticket": self.ticket, "side": "buy" if self.side > 0 else "sell", "entry": self.entry, "stop": self.state.stop,
                "target_level": self.target_level, "opened": self.opened, "closes": self.closes, "lots": self.lots,
                "source": self.source, "why": self.why, "best": self.state.best, "locked": self.state.locked,
                "moves": self.state.moves, "profit": float(self.last_seen.get("profit") or 0.0) + float(self.last_seen.get("swap") or 0.0),
                "price": self.last_seen.get("price")}


class AutoTrader:
    def __init__(self, backend: Any, symbol: str, timeframe: str, *, brain: Any, llm: Any = None, mode: str = "brain",
                 lots: float = 0.01, trail_atr: float = trail.TRAIL_ATR, lock_atr: float = trail.LOCK_ATR,
                 max_daily_loss_pct: float = 2.0, max_hours: float = 24.0, allow_live: bool = False,
                 max_losses_of_10: int = DEFAULT_MAX_LOSSES,
                 news: Callable[[], dict[str, Any]] | None = None, clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep, folder: Path | None = None,
                 council_trader: Callable[[int], Any] | None = None) -> None:
        if timeframe not in memory.TIMEFRAMES:
            raise ValueError(f"timeframe: {', '.join(memory.TIMEFRAMES)}")
        if mode not in MODES:
            raise ValueError(f"mode: {', '.join(MODES)}")
        if mode in LLM_MODES and llm is None:
            raise ValueError("mode llm/agree/rust_llm needs an LLM")
        if mode == "dewan" and council_trader is None:
            raise ValueError("mode dewan needs a model for the council's seats")
        if not 0 <= int(max_losses_of_10) < RECENT_TRADES:
            raise ValueError(f"max_losses_of_10 must be 0 (off) up to {RECENT_TRADES - 1}")
        if not 0 < lots <= MAX_LOTS:
            raise ValueError(f"lots must be above 0 and at most {MAX_LOTS}")
        env_max = float(mt5_rules.limits()["max_volume"])
        if lots > env_max:
            raise ValueError(f"lots {lots:g} di atas batas MT5_MAX_VOLUME={env_max:g} di .env")
        if not 0 < max_hours <= MAX_HOURS:
            raise ValueError(f"max_hours must be above 0 and at most {MAX_HOURS}")
        if not 0 < max_daily_loss_pct <= 20:
            raise ValueError("max_daily_loss_pct must be above 0 and at most 20")
        self.backend, self.symbol, self.timeframe = backend, symbol, timeframe
        self.brain, self.llm, self.mode = brain, llm, mode
        self.council_trader = council_trader
        self.lots, self.allow_live = float(lots), bool(allow_live)
        self.trail_atr, self.lock_atr = trail.clamp(trail_atr, lock_atr)
        self.max_daily_loss_pct, self.max_hours = float(max_daily_loss_pct), float(max_hours)
        self.max_losses_of_10 = int(max_losses_of_10)
        self.news, self.clock, self.sleep = news, clock, sleep
        self.folder = folder or FOLDER
        self.stop_event = threading.Event()
        self.state = "idle"
        self.ended = ""
        self.started_at = 0.0
        self.day_start_equity = 0.0
        self.day = -1
        self.equity = 0.0
        self.live: Live | None = None
        # An order the terminal took but never answered: it may be open. No new order until it is found or given up.
        self.unconfirmed: dict[str, Any] | None = None
        self.closed: list[dict[str, Any]] = []
        self.log: list[dict[str, Any]] = []
        self.errors = 0
        self.orders = self.modifies = self.decisions = 0
        self.last_decision: dict[str, Any] = {}
        self.brain_view: dict[str, Any] = {}
        self._bucket = -1
        self._waiting: int | None = None     # the bar (bucket) whose council round is still sitting
        self._lock = threading.Lock()
        self.digits = 5
        with contextlib.suppress(Exception):
            self.digits = int(backend.symbol_spec(symbol).get("digits", 5))
        self.path = self.folder / f"{dt.datetime.now(dt.UTC):%Y%m%d-%H%M%S}-{symbol}-{timeframe}.jsonl"

    # ── guards ──────────────────────────────────────────────────────────────
    def _account(self) -> dict[str, Any]:
        account: dict[str, Any] = self.backend.account()
        if account.get("live") and not self.allow_live:
            raise PermissionError("Auto trade menolak akun live: centang 'izinkan akun live' bila memang itu maksudnya.")
        if account.get("live") and not mt5_rules.limits()["allow_live"]:
            raise PermissionError("Akun live ditolak: MT5_ALLOW_LIVE=0 di .env berlaku untuk semua order, termasuk auto trade.")
        return account

    def _rule_problems(self, order: dict[str, Any], bid: float, ask: float, entry: float) -> list[str]:
        """The checks a manual order passes, and the money its stop puts at risk."""
        spec: dict[str, Any] = {"digits": self.digits, "volume_min": 0.0, "volume_max": float("inf"), "volume_step": 0.0}
        with contextlib.suppress(Exception):
            spec.update(self.backend.symbol_spec(self.symbol))
        problems = mt5_rules.check_order(order, spec, {"bid": bid, "ask": ask})
        risk_per_lot = getattr(self.backend, "risk_per_lot", None)
        if callable(risk_per_lot) and self.equity > 0:
            with contextlib.suppress(Exception):
                money = mt5_rules.risk_at_stop(self.lots, risk_per_lot(self.symbol, order["side"], entry, order["sl"]))
                problems += mt5_rules.check_risk({"pct_of_equity": round(money / self.equity * 100, 2)})
        return problems

    def _check_day(self, equity: float, now: float) -> None:
        day = int(now // 86400)
        if day != self.day:
            self.day, self.day_start_equity = day, equity

    def _recent(self) -> dict[str, int]:
        """How the last ``RECENT_TRADES`` closed trades of this run ended (a trade that earned nothing is neither)."""
        last = self.closed[-RECENT_TRADES:]
        profits = [float(c.get("profit") or 0.0) for c in last]
        return {"trades": len(last), "wins": sum(1 for p in profits if p > 0), "losses": sum(1 for p in profits if p < 0)}

    def _ratio_broken(self) -> str:
        """Why the run may not trade on: more of the last 10 closed trades lost than the owner's ratio allows. Empty when it may."""
        if not self.max_losses_of_10:
            return ""
        recent = self._recent()
        if recent["losses"] <= self.max_losses_of_10:
            return ""
        return (f"{recent['losses']} dari {recent['trades']} transaksi terakhir rugi, lebih dari batas "
                f"{self.max_losses_of_10} dalam {RECENT_TRADES}")

    # ── logging ─────────────────────────────────────────────────────────────
    def _log(self, row: dict[str, Any]) -> None:
        row = {"t": round(self.clock(), 1), **row}
        with self._lock:
            self.log.append(row)
            del self.log[:-KEEP_LOG]
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as out:
                out.write(json.dumps(row, ensure_ascii=False, default=float) + "\n")

    # ── deciding ────────────────────────────────────────────────────────────
    def _decide(self, bid: float, ask: float, now: float, at: float | None = None) -> dict[str, Any] | None:
        """The side to take on this closed bar, with its stop and target in ATR, or None. ``now`` is the wall clock and ``at``
        the same moment on the server's clock the bars are stamped with (``memory.bar_now``)."""
        self.decisions += 1
        at = memory.bar_now(self.backend, self.symbol, now) if at is None else at
        try:
            self.brain_view = view = self.brain.analyse(self.backend, now=at, spread=ask - bid, fresh=True)
        except Exception as exc:  # noqa: BLE001 - a brain failure skips this bar, the run goes on
            self.brain_view = view = {"ok": False, "reason": f"error: {exc}"[:200]}
        with contextlib.suppress(Exception):
            memory.record_context(self.symbol, self.timeframe, at, spread=ask - bid, folder=getattr(self.brain, "folder", None))
        with contextlib.suppress(Exception):
            self.brain.maybe_train(self.backend)
        if self.mode == "rust":
            return self._rust_decision(bid, ask, at)
        if self.mode == "dewan":
            return self._council_decision(now, at)
        if self.mode == "rust_llm":
            return self._rust_llm_decision(view, bid, ask, now, at)
        if not view.get("ok"):
            return {"side": 0, "why": f"otak: {view.get('reason', '')}", "source": "brain"}
        best = view["best"]
        brain_side = (1 if best["side"] == "buy" else -1) if view.get("take") else 0
        decision: dict[str, Any] = {"side": brain_side, "stop_atr": best["stop_atr"], "target_atr": best["target_atr"],
                                    "trail_atr": self.trail_atr, "why": f"otak {best['name']} edge {best['edge_atr']:+.2f} ATR",
                                    "source": "brain", "brain_side": brain_side, "plan": best["name"]}
        if self.mode == "brain":
            return decision
        if self.mode == "ensemble":
            return self._ensemble_decision(view, decision)
        answer = self._ask_llm(view, bid, ask, now, at=at)
        if answer is None:
            return {**decision, "side": 0, "why": "LLM tidak menjawab", "source": "llm"}
        llm_side = {"buy": 1, "sell": -1}.get(answer["side"], 0)
        plan = answer["_plan"]
        decision.update(source="llm", llm_side=llm_side, confidence=answer.get("confidence"), why=answer.get("why", ""),
                        plan_id=plan["id"])
        if plan.get("entry") is not None:
            decision.update(stop_atr=plan["stop_atr"], target_atr=plan["target_atr"], trail_atr=plan.get("trail_atr", self.trail_atr))
        if self.mode == "llm":
            decision["side"] = llm_side
        else:
            decision["side"] = llm_side if llm_side and llm_side == brain_side else 0
            if not decision["side"]:
                decision["why"] = f"otak dan LLM tidak sepakat ({best['side']} vs {answer['side']}): {answer.get('why', '')}"
        return decision

    def _rust_decision(self, bid: float, ask: float, at: float) -> dict[str, Any]:
        """The plan the Rust model picks on this bar. It enters only when the model passed its exam and the plan's edge clears the
        model's own bar; an unproven model never sends an order. It reads the memory of the bar that just closed (not the last one the
        panel had) and brings its own ATR, so it needs no trained numpy brain. ``at`` is now on the bars' clock."""
        try:
            out = rust_trader.analyse(self.symbol, self.timeframe, self.backend, brain=self.brain, now=at, spread=ask - bid, fresh=True)
        except Exception as exc:  # noqa: BLE001 - no call this bar; the run goes on
            return {"side": 0, "source": "rust", "why": f"model Rust gagal: {exc}"[:200]}
        if not out.get("ok"):
            return {"side": 0, "source": "rust", "why": f"model Rust: {out.get('reason', '')}"[:200]}
        best = out["best"]
        if not out["trusted"]:
            side, why = 0, f"model Rust belum lulus ujian ({out.get('why') or 'tanpa alasan'}): tidak masuk"
        elif out["take"]:
            side, why = (1 if best["side"] == "buy" else -1), f"Rust {best['name']} edge {best['edge_atr']:+.2f} ATR"
        else:
            side, why = 0, f"Rust menahan diri: edge {best['edge_atr']:+.2f} ATR belum melewati {out['threshold_atr']:.2f}"
        return {"side": side, "stop_atr": best["stop_atr"], "target_atr": best["target_atr"], "trail_atr": self.trail_atr,
                "atr": out.get("atr"), "why": why[:200], "source": "rust", "plan": best["name"], "p_win": best.get("p_win"),
                "p_low": best.get("p_low")}

    def _rust_llm_decision(self, view: dict[str, Any], bid: float, ask: float, now: float, at: float) -> dict[str, Any]:
        """The Rust model's call, and the analyst LLM's say on it: the LLM is asked only when the model would trade, and the order goes
        out only when it names the same side. Stop and target stay the Rust plan's (the chance it gave belongs to that plan)."""
        rust = self._rust_decision(bid, ask, at)
        if not rust.get("side"):
            return {**rust, "source": "rust+llm"}
        if not view.get("ok"):         # the analyst reads the numpy brain's picture of the market; without it there is nothing to show it
            return {**rust, "side": 0, "source": "rust+llm", "why": f"LLM butuh pandangan otak: {view.get('reason', '')}"[:200]}
        side_name = "buy" if rust["side"] > 0 else "sell"
        given = {"side": side_name, "plan": rust.get("plan"), "stop_atr": rust.get("stop_atr"), "target_atr": rust.get("target_atr"),
                 "p_win": rust.get("p_win"), "p_win_low": rust.get("p_low"), "why": rust.get("why"),
                 "asked": "Say the same side to take it, 'none' to hold back. The model's chance is calibrated on dates it never trained on."}
        try:
            answer = self._ask_llm(view, bid, ask, now, extra={"rust_model": given}, at=at)
        except Exception as exc:  # noqa: BLE001 - no call this bar; the run goes on
            return {**rust, "side": 0, "source": "rust+llm", "why": f"LLM gagal: {exc}"[:200]}
        if answer is None:
            return {**rust, "side": 0, "source": "rust+llm", "why": "LLM tidak menjawab"}
        llm_side = {"buy": 1, "sell": -1}.get(answer["side"], 0)
        decision = {**rust, "source": "rust+llm", "llm_side": llm_side, "confidence": answer.get("confidence"),
                    "plan_id": answer["_plan"]["id"]}
        if llm_side != rust["side"]:
            return {**decision, "side": 0, "why": f"Rust ({side_name}) dan LLM ({answer['side']}) tidak sepakat: {answer.get('why', '')}"[:200]}
        return {**decision, "why": f"Rust dan LLM sepakat ({side_name}): {rust['why']}; LLM: {answer.get('why', '')}"[:200]}

    def _council_decision(self, now: float, at: float) -> dict[str, Any]:
        """The side the council votes on this bar, sent only while the council's simulated record passes the gate: at least
        10 closed trades, at most 3 of the last 10 lost. PENDING while the seats still answer (a thinking model takes
        minutes), so the run keeps managing its position and asks again on the next cycle, at that cycle's price."""
        stop_atr, target_atr = memory.REFERENCE
        out: dict[str, Any] = {"side": 0, "stop_atr": stop_atr, "target_atr": target_atr, "trail_atr": self.trail_atr,
                               "source": "dewan"}
        try:
            held = council.round_when_ready(self.backend, self.symbol, self.timeframe, self.council_trader or (lambda calls: None),
                                            news=self.news, now=now)
        except Exception as exc:  # noqa: BLE001 - no vote this bar; the run goes on
            return {**out, "why": f"dewan: {exc}"[:200]}
        if held.get("error"):
            return {**out, "why": f"dewan: {held['error']}"[:200]}
        if held.get("sitting"):
            if at % memory.TIMEFRAMES[self.timeframe] <= council.LATE_S:
                return PENDING
            return {**out, "why": f"dewan belum selesai {council.LATE_S / 60:.0f} menit setelah bar tutup: tidak masuk di bar ini"}
        side = {"buy": 1, "sell": -1}.get(str(held.get("decision")), 0)
        out.update(council_round=held.get("id"), net=held.get("net"), atr=held.get("atr"), why=f"dewan: {held.get('why', '')}"[:200])
        if not side:
            return out
        with contextlib.suppress(Exception):     # score the rounds that ended, so the gate reads the newest record
            council.update(self.symbol, self.timeframe, memory.history_m5(self.symbol, self.backend))
        gate = council.gate(self.symbol, self.timeframe)
        if not gate.get("passed"):
            return {**out, "why": f"dewan belum lolos 10/3 ({gate.get('why', '')}): tidak masuk"[:200]}
        return {**out, "side": side}

    def _ensemble_decision(self, view: dict[str, Any], brain_decision: dict[str, Any]) -> dict[str, Any]:
        """The side the voters' weighted vote picks on this bar (none when it abstains), with the reference stop and target."""
        try:
            out = ensemble.analyse(self.symbol, self.timeframe, self.backend, brain_view=view)
        except Exception as exc:  # noqa: BLE001 - no vote this bar; the run goes on
            return {**brain_decision, "side": 0, "source": "ensemble", "why": f"ensemble gagal: {exc}"[:200]}
        side = {"buy": 1, "sell": -1}.get(out.get("side") or "", 0)
        why = (f"ensemble: peluang naik {out['p_up']:.0%} dari {out.get('active', 0)} suara" if side
               else f"ensemble menahan diri: {out.get('reason') or 'tanpa sisi'}")
        stop_atr, target_atr = memory.REFERENCE
        return {**brain_decision, "side": side, "stop_atr": stop_atr, "target_atr": target_atr, "source": "ensemble", "why": why[:200],
                "ensemble_p_up": out.get("p_up")}

    def _ask_llm(self, view: dict[str, Any], bid: float, ask: float, now: float,
                 extra: dict[str, Any] | None = None, at: float | None = None) -> dict[str, Any] | None:
        """The analyst's answer on this bar, kept in its journal. ``now`` is the wall clock, ``at`` the same moment on the bars'."""
        at = memory.bar_now(self.backend, self.symbol, now) if at is None else at
        offset = at - now
        folder = getattr(self.brain, "folder", None)
        base = memory.history_m5(self.symbol, self.backend)
        plans = analyst.update(self.symbol, base, folder)
        bars = memory.resample(base, memory.TIMEFRAMES[self.timeframe], at)
        news = None
        if self.news is not None:
            with contextlib.suppress(Exception):
                news = self.news()
        picture = analyst.consider(self.symbol, self.timeframe, bars, now, price=(bid + ask) / 2, digits=self.digits, offset=offset)
        context = analyst.build_context(view, symbol=self.symbol, timeframe=self.timeframe, bid=bid, ask=ask, now=now, bars=bars,
                                        news=news, plans=plans, trail_atr=self.trail_atr, considerations=picture, offset=offset)
        context["note"] = f"Real orders: {self.lots} lot, stop in the terminal, trailing exit. 'none' sends nothing."
        context.update(extra or {})
        answer = self.llm.decide(context, system=analyst.SYSTEM)
        if answer is None:
            return None
        plan = analyst.make_plan(answer, view, symbol=self.symbol, timeframe=self.timeframe, bid=bid, ask=ask, digits=self.digits,
                                 now=now, source="auto", model=getattr(self.llm, "model", ""), cost_usd=getattr(self.llm, "cost_usd", 0.0),
                                 trail_atr=self.trail_atr, lock_atr=self.lock_atr, considerations=picture, bar_offset=offset)
        analyst.record(plan, folder)
        return {**answer, "_plan": plan}

    # ── orders ──────────────────────────────────────────────────────────────
    def _open(self, decision: dict[str, Any], bid: float, ask: float, now: float) -> None:
        side = int(decision["side"])
        atr = float(decision.get("atr") or self.brain_view.get("atr") or 0.0)
        if atr <= 0:
            self._log({"type": "skip", "why": "ATR tidak diketahui"})
            return
        spread = max(0.0, ask - bid)
        entry = ask if side > 0 else bid
        stop_distance = max(float(decision["stop_atr"]) * atr, spread * MIN_STOP_SPREADS)
        stop = round(entry - side * stop_distance, self.digits)
        target = round(entry + side * float(decision["target_atr"]) * atr, self.digits)
        order = {"symbol": self.symbol, "side": "buy" if side > 0 else "sell", "volume": self.lots, "sl": stop, "tp": None,
                 "comment": f"auto {self.timeframe} trail"}
        problems = self._rule_problems(order, bid, ask, entry)
        if problems:
            self.errors += 1         # the same settings fail every bar: three in a row end the run with the reason
            self._log({"type": "refused", "side": order["side"], "comment": "; ".join(problems)[:200]})
            return
        before: set[int] = set()
        with contextlib.suppress(Exception):
            before = {int(p["ticket"]) for p in self.backend.positions()}
        try:
            result: dict[str, Any] = self.backend.send(order)
        except Exception as exc:  # noqa: BLE001 - a broker error is one failed order
            result = {"ok": False, "comment": str(exc)[:120]}
        ticket = (result.get("order") or result.get("deal")) if result.get("ok") else None
        self.orders += 1
        if not ticket:
            self.errors += 1
            if result.get("unknown"):
                self.unconfirmed = {"at": now, "before": before, "side": side, "stop": stop, "target": target, "atr": atr,
                                    "decision": decision}
                self._log({"type": "unconfirmed", "side": order["side"], "comment": str(result.get("comment", ""))[:120]})
                return
            self._log({"type": "refused", "side": order["side"], "comment": str(result.get("comment", ""))[:120]})
            return
        self.errors = 0
        self._track(int(ticket), side, entry, stop, target, atr, decision, now)

    def _track(self, ticket: int, side: int, entry: float, stop: float, target: float, atr: float, decision: dict[str, Any],
               now: float, how: str = "open") -> None:
        """Start managing a filled position: its trail, its hold, and the journal."""
        t, lk = trail.clamp(decision.get("trail_atr", self.trail_atr), self.lock_atr)
        state = trail.TrailState(side, stop, target, atr, t, lk)
        hold = memory.HOLD_BARS[self.timeframe] * memory.TIMEFRAMES[self.timeframe]
        self.live = Live(ticket, side, entry, stop, target, now, now + hold, self.lots, state, decision.get("source", "brain"),
                         decision.get("why", ""), decision.get("plan_id", ""))
        side_name = "buy" if side > 0 else "sell"
        journal.record({"event": "order", "ticket": ticket, "symbol": self.symbol, "side": side_name, "volume": self.lots,
                        "sl": stop, "tp": None, "reason": f"auto {self.mode}: {decision.get('why', '')}"[:200], "source": "auto",
                        "backend": getattr(self.backend, "name", "")})
        self._log({"type": how, "ticket": ticket, "side": side_name, "entry": entry, "stop": stop, "target_level": target,
                   "atr": round(atr, self.digits + 1), "trail_atr": t, "lock_atr": lk, "source": self.live.source, "why": self.live.why})

    def _find_unconfirmed(self, now: float) -> None:
        """Look for the position of an order that got no answer, and manage it; or give up after a while."""
        pending = self.unconfirmed
        if pending is None:
            return
        side_name = "buy" if pending["side"] > 0 else "sell"
        for p in self.backend.positions():
            if (int(p["ticket"]) not in pending["before"] and p.get("symbol") == self.symbol and p.get("side") == side_name
                    and str(p.get("comment") or "").startswith("auto")):
                self.unconfirmed = None
                entry = float(p.get("open_price") or 0.0)
                stop = float(p.get("sl") or pending["stop"])
                self._track(int(p["ticket"]), pending["side"], entry, stop, pending["target"], pending["atr"],
                            pending["decision"], now, how="adopted")
                self.errors = 0
                return
        if now - pending["at"] >= UNCONFIRMED_WAIT_S:
            self.unconfirmed = None
            self._log({"type": "not_filled", "side": side_name, "why": f"tidak ada posisi baru setelah {UNCONFIRMED_WAIT_S} detik"})

    def _manage(self, bid: float, ask: float, now: float) -> None:
        """Move the stop behind the price, close at the hold, and notice a close made by the broker."""
        live = self.live
        if live is None:
            self._find_unconfirmed(now)
            return
        positions = {int(p["ticket"]): p for p in self.backend.positions()}
        pos = positions.get(live.ticket)
        if pos is None:
            if now - live.opened < CONFIRM_GRACE_S:
                return              # filled, but the terminal's list has not caught up yet
            self._closed(live, "broker", now)
            return
        live.last_seen = pos
        price = bid if live.side > 0 else ask
        moved = live.state.update(price)
        if moved == "exit" or now >= live.closes:
            why = live.state.exit_label if moved == "exit" else "waktu"
            try:
                result = self.backend.close(live.ticket, live.lots)
                ok = bool(result.get("ok", True))
            except Exception as exc:  # noqa: BLE001 - the broker may close it at the stop anyway
                ok, result = False, {"comment": str(exc)[:120]}
            self._log({"type": "close_sent", "ticket": live.ticket, "why": why, "ok": ok, "comment": str(result.get("comment", ""))[:120]})
            if ok:
                self._closed(live, why, now)
            return
        # The terminal's stop follows the trail. A refused move is not dropped until the trail moves
        # again: it is tried again on its own, a little later each time, so the stop in the terminal
        # (the one that holds if this app stops) does not stay behind.
        if live.state.stop is not None and now >= live.modify_retry_at:
            new_stop = round(float(live.state.stop), self.digits)
            if live.side * (new_stop - live.stop) > 0:
                try:
                    result = self.backend.modify(live.ticket, new_stop, None)
                    ok = bool(result.get("ok", True))
                except Exception as exc:  # noqa: BLE001 - tried again after a pause
                    ok, result = False, {"comment": str(exc)[:120]}
                self.modifies += 1
                if ok:
                    live.stop, live.modify_failed, live.modify_retry_at = new_stop, 0, 0.0
                else:
                    live.modify_failed += 1
                    live.modify_retry_at = now + min(MODIFY_RETRY_MAX_S, POLL_S * 2 ** live.modify_failed)
                self._log({"type": "trail", "ticket": live.ticket, "stop": new_stop, "best": live.state.best, "locked": live.state.locked,
                           "how": moved or "retry", "ok": ok, "comment": str(result.get("comment", ""))[:120],
                           **({} if ok else {"failed": live.modify_failed, "retry_in_s": round(live.modify_retry_at - now)})})

    def _closed(self, live: Live, why: str, now: float) -> None:
        profit = float(live.last_seen.get("profit") or 0.0) + float(live.last_seen.get("swap") or 0.0)
        row = {**live.to_dict(), "closed": now, "why": why, "profit": round(profit, 2)}
        self.closed.append(row)
        del self.closed[:-KEEP_LOG]
        self.live = None
        journal.record({"event": "close", "ticket": live.ticket, "symbol": self.symbol, "volume": live.lots, "profit": round(profit, 2),
                        "source": "auto", "backend": getattr(self.backend, "name", "")})
        self._log({"type": "closed", **row})

    # ── the run ─────────────────────────────────────────────────────────────
    def _cycle(self) -> None:
        now = self.clock()
        tick = self.backend.tick(self.symbol)
        bid, ask = float(tick["bid"]), float(tick["ask"])
        self._manage(bid, ask, now)
        seconds = memory.TIMEFRAMES[self.timeframe]
        at = memory.bar_now(self.backend, self.symbol, now)        # bars close on the server's clock (an H4 bar at 00:00 server time)
        bucket = int((at - BAR_GRACE_S) // seconds)
        retry = bucket == self._bucket and bucket == self._waiting     # the council was still sitting on this bar
        if bucket == self._bucket and not retry:
            return
        if not retry:
            first, self._bucket = self._bucket < 0, bucket
            if first and at - bucket * seconds > BAR_GRACE_S + FIRST_LATE_S:
                # Started in the middle of a bar: the bar the brain would read closed a while ago and the
                # price has moved on since, so the first decision waits for the next close.
                self._log({"type": "wait", "why": "dimulai di tengah bar: keputusan pertama menunggu bar berikutnya tutup",
                           "next_decision": (bucket + 1) * seconds + BAR_GRACE_S - (at - now)})
                return
        decision = self._council_decision(now, at) if retry else self._decide(bid, ask, now, at)
        if decision is PENDING and not retry:
            self._log({"type": "wait", "why": PENDING["why"]})
        self._waiting = bucket if decision is PENDING else None
        if decision is None or decision is PENDING:
            return
        self.last_decision = {**{k: v for k, v in decision.items() if k != "_plan"}, "at": now, "bid": bid, "ask": ask,
                              "side": {1: "buy", -1: "sell"}.get(int(decision.get("side") or 0), "none")}
        self._log({"type": "decision", **self.last_decision})
        if decision.get("side") and self.live is None and self.unconfirmed is None:
            broken = self._ratio_broken()
            if broken:
                self._log({"type": "skip", "why": f"rasio rusak: {broken}"})
                return
            self._open(decision, bid, ask, now)

    def run(self) -> None:
        try:
            account = self._account()
            self.equity = float(account["equity"])
            self.started_at = self.clock()
            self._check_day(self.equity, self.started_at)
            self.state = "running"
            limit = self.started_at + self.max_hours * 3600
            self._log({"type": "start", "mode": self.mode, "lots": self.lots, "trail_atr": self.trail_atr, "lock_atr": self.lock_atr,
                       "equity": self.equity, "live_account": bool(account.get("live"))})
            while not self.stop_event.is_set():
                now = self.clock()
                if now >= limit:
                    self.ended = "batas waktu"
                    break
                account = self._account()
                self.equity = float(account["equity"])
                self._check_day(self.equity, now)
                if self.day_start_equity and self.day_start_equity - self.equity >= self.day_start_equity * self.max_daily_loss_pct / 100:
                    self.ended = f"rugi hari ini menyentuh {self.max_daily_loss_pct:g}% ekuitas awal hari"
                    break
                try:
                    self._cycle()
                except Exception as exc:  # noqa: BLE001 - a feed hiccup is logged, the run goes on
                    self._log({"type": "error", "error": str(exc)[:200]})
                if self.errors >= MAX_ERRORS:
                    self.ended = f"{MAX_ERRORS} order ditolak berturut-turut"
                    break
                broken = self._ratio_broken()
                if broken and self.live is None:         # an open position is managed to its end first
                    self.ended = f"rasio rusak: {broken}"
                    break
                self.sleep(POLL_S)
            self.ended = self.ended or "dihentikan"
        except Exception as exc:  # noqa: BLE001 - the reason must reach the report
            self.ended = f"error: {exc}"
        finally:
            self._settle()
            self.state = "finished"
            self._log({"type": "end", "ended": self.ended})

    def _settle(self) -> None:
        """Close the position this run opened, so nothing it manages is left without its trail."""
        live = self.live
        if live is None:
            if self.unconfirmed is not None:
                self._log({"type": "warning", "why": "sebuah order tanpa jawaban mungkin terbuka di terminal; periksa posisinya"})
            return
        try:
            result = self.backend.close(live.ticket, live.lots)
            ok = bool(result.get("ok"))
        except Exception as exc:  # noqa: BLE001 - reported below
            ok, result = False, {"comment": str(exc)[:120]}
        if ok:
            self._closed(live, "run ended", self.clock())
            return
        # Still open in the terminal, with its last stop. It stays in the report instead of being called closed.
        self._log({"type": "close_failed", "ticket": live.ticket, "stop": live.stop, "comment": str(result.get("comment", ""))[:120]})
        self.ended = f"{self.ended}; posisi {live.ticket} MASIH TERBUKA (stop {live.stop}), tutup manual di terminal"

    def report(self) -> dict[str, Any]:
        with self._lock:
            now = self.clock()
            profit = sum(float(c.get("profit") or 0.0) for c in self.closed)
            wins = sum(1 for c in self.closed if float(c.get("profit") or 0.0) > 0)
            return {
                "state": self.state, "ended": self.ended, "symbol": self.symbol, "timeframe": self.timeframe, "mode": self.mode,
                "lots": self.lots, "trail_atr": self.trail_atr, "lock_atr": self.lock_atr, "max_daily_loss_pct": self.max_daily_loss_pct,
                "max_hours": self.max_hours, "allow_live": self.allow_live, "started_at": self.started_at,
                "elapsed_s": round(now - self.started_at, 1) if self.started_at else 0.0,
                "equity": self.equity, "day_start_equity": self.day_start_equity,
                "day_pnl": round(self.equity - self.day_start_equity, 2) if self.day_start_equity else 0.0,
                "decisions": self.decisions, "orders": self.orders, "modifies": self.modifies, "errors": self.errors,
                "position": self.live.to_dict() if self.live else None,
                "closed": list(self.closed[-50:]), "closed_count": len(self.closed), "wins": wins,
                "max_losses_of_10": self.max_losses_of_10, "recent": self._recent(),
                "profit": round(profit, 2), "last_decision": self.last_decision,
                "brain": {"ok": self.brain_view.get("ok"), "take": self.brain_view.get("take"), "best": self.brain_view.get("best"),
                          "reason": self.brain_view.get("reason")} if self.brain_view else None,
                "llm": self.llm.report() if self.llm is not None else None,
                "log": list(self.log[-40:]), "file": str(self.path), "session": sessions.describe(now),
            }


__all__ = ["AutoTrader", "MODES", "MAX_LOTS", "MAX_HOURS"]
