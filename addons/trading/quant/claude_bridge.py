"""Claude Code as the trading model: each cycle's question goes to a folder, and a Claude Code session answers it.

Nothing runs between cycles. ``decide`` writes ``req-<n>.json`` (the facts) into ``addons/trading/data/claude_queue``
and waits for ``ans-<n>.json``. A Claude Code session watching that folder (``watch.sh``) wakes up for each
request, writes the answer and goes idle again, so it spends tokens only while a cycle is open. If no answer comes
within ``timeout_s`` the call fails like any model failure, and the sim skips that cycle.

Select it with the model name ``claude-code``. It costs no Router tokens, so ``cost_usd`` stays 0.

``ClaudeCliTrader`` needs no session: it runs the Claude Code CLI headless (``claude -p``) for one answer, with no tools,
no MCP servers and no saved session, so it can only read the facts and answer. The council's teacher uses it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from addons.trading.quant.llm_trader import LLMTrader
from brain.utils import platform_compat

MODEL = "claude-code"
CLI_MODEL = "claude-cli"
QUEUE = Path(__file__).resolve().parents[1] / "data" / "claude_queue"
POLL_S = 0.5


CLOSED_AFTER_S = 600.0     # no new tick for this long: the market is closed (weekend, holiday) or the feed is down


def market_closed(symbol: str, now: float | None = None) -> bool:
    """True when the EA has sent no fresh price for the symbol lately. Unknown (no bridge here) counts as open."""
    try:
        from addons.trading.web.mt4_bridge import store
    except Exception:  # noqa: BLE001 - outside the trading server there is no bridge to ask
        return False
    with store.lock:
        tick = store.ticks.get(symbol)
    seen = float((tick or {}).get("seen", 0.0))
    return (now or time.time()) - seen > CLOSED_AFTER_S


class ClaudeCodeTrader(LLMTrader):
    def __init__(self, *, max_calls: int = 120, timeout_s: float = 60.0, queue: Path | None = None) -> None:
        super().__init__(MODEL, max_calls=max_calls, timeout_s=timeout_s, session_tag="trading-claude-code")
        self.queue = queue or QUEUE
        self.queue.mkdir(parents=True, exist_ok=True)
        self._n = 0

    def decide(self, context: dict[str, Any], system: str | None = None) -> dict[str, Any] | None:
        """While the market is closed nobody is woken: the cycle answers 'none' and the new bars go to the M5 store."""
        symbol = str(context.get("symbol") or "")
        if symbol and market_closed(symbol):
            from addons.trading.quant import m5store

            m5store.sync_in_background(symbol)
            self.last = {"side": "none", "confidence": 0.0, "why": "pasar tutup: tidak ada harga baru, data disimpan untuk belajar",
                         "latency_ms": 0, "at": time.time(), "closed": True}
            return dict(self.last)
        return super().decide(context, system)

    def _ask(self, prompt: str, system: str = "") -> tuple[str, dict[str, Any]]:
        self._n += 1
        sha = hashlib.sha1(system.encode()).hexdigest()[:8]
        sys_file = self.queue / f"system-{sha}.txt"
        if not sys_file.exists():
            sys_file.write_text(system, encoding="utf-8")
        name = f"{int(time.time())}-{self._n}"
        req, ans = self.queue / f"req-{name}.json", self.queue / f"ans-{name}.json"
        tmp = req.with_suffix(".tmp")
        tmp.write_text(json.dumps({"id": name, "system_file": sys_file.name, "prompt": prompt,
                                   "answer_file": ans.name, "deadline_s": self.timeout_s}, ensure_ascii=False), encoding="utf-8")
        tmp.rename(req)                                  # the watcher only sees complete files
        deadline = time.monotonic() + self.timeout_s
        while time.monotonic() < deadline:
            if ans.exists():
                text = ans.read_text(encoding="utf-8").strip()
                if text:
                    return text, {}
            time.sleep(POLL_S)
        req.rename(req.with_suffix(".expired"))
        raise TimeoutError(f"Claude Code tidak menjawab dalam {self.timeout_s:g} detik")


def cli_binary() -> str | None:
    """The Claude Code CLI on this machine, or None."""
    found = shutil.which("claude")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "claude"
    return str(fallback) if fallback.is_file() else None


def child_env() -> dict[str, str]:
    """This process's environment without the variables of a Claude Code session it may have been started from, so the
    CLI runs as a session of its own and is not taken for a part of that one."""
    return {k: v for k, v in os.environ.items() if not k.upper().startswith("CLAUDE")}


class ClaudeCliTrader(LLMTrader):
    """Claude Code run headless for one answer (``claude -p``) on this machine's Claude Code login, not the Router. ``raw``
    keeps the whole answer for the fields the vote parser leaves out."""

    def __init__(self, *, timeout_s: float = 180.0, binary: str | None = None, model: str = "", cwd: Path | None = None) -> None:
        super().__init__(CLI_MODEL, max_calls=1, timeout_s=timeout_s, session_tag="trading-claude-cli")
        self.binary = binary if binary is not None else (cli_binary() or "")
        self.cli_model = model or os.getenv("TRADING_COUNCIL_CLAUDE_MODEL", "").strip()
        self.cwd = cwd
        self.raw = ""

    def _ask(self, prompt: str, system: str = "") -> tuple[str, dict[str, Any]]:
        if not self.binary:
            raise RuntimeError("Claude Code tidak terpasang di mesin ini")
        args = [self.binary, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config", "--no-session-persistence",
                "--system-prompt", system]
        if self.cli_model:
            args += ["--model", self.cli_model]
        proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                encoding="utf-8", cwd=self.cwd, env=child_env(), **platform_compat.new_group_kwargs())
        try:
            out, err = proc.communicate(prompt, timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            platform_compat.kill_tree(proc.pid)
            with contextlib.suppress(Exception):
                proc.communicate(timeout=5)
            raise TimeoutError(f"Claude Code tidak menjawab dalam {self.timeout_s:g} detik") from None
        if proc.returncode != 0:
            raise RuntimeError(f"Claude Code berhenti dengan kode {proc.returncode}: {(err or out).strip()[-200:]}")
        data = json.loads(out)
        if not isinstance(data, dict) or data.get("is_error"):
            said = data.get("result") or data.get("subtype") if isinstance(data, dict) else out
            raise RuntimeError(f"Claude Code: {str(said or 'gagal')[:200]}")
        self.raw = str(data.get("result") or "")
        with contextlib.suppress(TypeError, ValueError):
            self.cost_usd += float(data.get("total_cost_usd") or 0.0)
        return self.raw, {}
