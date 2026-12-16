"""Claude as the council's teacher: the Claude Code CLI run headless (``claude -p``) for one answer, on this machine's login.

It runs with no tools, no MCP servers and no saved session, so it can only read the facts and answer. It costs no Router tokens.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from addons.trading.quant.llm_trader import LLMTrader
from brain.utils import platform_compat

CLI_MODEL = "claude-cli"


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

    def _ask(self, prompt: str, system: str) -> tuple[str, dict[str, Any]]:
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
