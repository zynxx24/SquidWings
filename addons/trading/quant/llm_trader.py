"""The trading LLM: one model, asked for a side or a short text, with every call counted and priced.

The council's seats are ``LLMTrader`` objects, each with its own system prompt (``council.system_for``). The model is chosen once on the
page and saved in ``addons/trading/data/llm.json``. Every call goes through the same client as the chat, so Router-page providers,
account rotation and the token log apply, and the Router page shows what trading cost.

``decide`` asks for JSON (a side, a confidence, a short why) and ``ask_text`` for free text. Calls are capped per object
(``max_calls``), and a model that fails twice in a row is not asked again by that object.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import os
import re
import threading
import time
from pathlib import Path
from typing import Any

from brain.utils.logger import get_logger

logger = get_logger(__name__)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "data" / "llm.json"
MAX_FAILURES = 2
MAX_TOKENS = 8192       # reasoning models think before the JSON, and only the thinking runs long: DeepSeek flash spent 612
                        # to 1200+ tokens on a live skeptic prompt, and 3337 to 7176 on a level seat drill, where every try
                        # was cut at 2400 (2026-12-16). A cap, not a cost: short answers end as soon as they are written.
                        # The chat client's default, so every model that answers chats takes it; at ~90 tokens/s it ends
                        # within the seats' 150 s
EMPTY_RETRIES = 1       # an empty answer is asked once more: on the same facts the next tries answered (2026-12-16)

def load_config(path: Path | None = None) -> dict[str, str]:
    """The saved model id; empty means the Router page's default."""
    raw: Any = None
    with contextlib.suppress(OSError, ValueError):
        raw = json.loads((path or CONFIG_PATH).read_text(encoding="utf-8"))
    saved = str(raw.get("model") or "") if isinstance(raw, dict) else ""
    return {"model": saved or os.getenv("TRADING_LLM_MODEL", "").strip()}


def save_config(model: str, path: Path | None = None) -> dict[str, str]:
    path = path or CONFIG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"model": model.strip()[:200]}, indent=1), encoding="utf-8")
    return load_config(path)


def default_client() -> Any:
    from brain.config.secrets import get_secrets
    from brain.config.settings import get_settings
    from brain.model.connection.api_client import APIClient

    settings = get_settings()
    return APIClient(settings.api_base_url, get_secrets().api_key, int(settings.timeout_seconds))


def default_model() -> str:
    """The Router page's default model, else DEFAULT_MODEL, but only one the Router still serves."""
    return resolve_model("", list(_served["models"]))[0]


def parse_decision(text: str) -> dict[str, Any]:
    """The first JSON object in the reply, checked: side buy/sell/none, confidence 0-1, a short why."""
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    found = fenced.group(1) if fenced else None
    if found is None:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError(f"balasan tanpa JSON: {text.strip()[:80]!r}")
        found = text[start:end + 1]
    data = json.loads(found)
    if not isinstance(data, dict):
        raise ValueError("JSON bukan objek")
    side = str(data.get("side", "none")).strip().lower()
    side = {"long": "buy", "short": "sell", "hold": "none", "skip": "none", "wait": "none"}.get(side, side)
    if side not in ("buy", "sell", "none"):
        raise ValueError(f"side tidak dikenal: {side}")
    try:
        confidence = max(0.0, min(1.0, float(data.get("confidence", 0.5))))
    except (TypeError, ValueError):
        confidence = 0.5
    return {"side": side, "confidence": round(confidence, 3), "why": str(data.get("why", ""))[:200]}


def build_prompt(context: dict[str, Any]) -> str:
    """The user message: the facts, as compact JSON plus the news brief as text. The brief's heading keeps its fact name,
    because the council's teacher is told a seat reads ``news_brief`` and looks for that name."""
    facts = {k: v for k, v in context.items() if k != "news_brief"}
    text = "Facts:\n" + json.dumps(facts, ensure_ascii=False, separators=(",", ":"), default=str)
    if context.get("news_brief"):
        text += "\n\nNews and market mood (news_brief):\n" + str(context["news_brief"])
    return text + "\n\nDecide now. JSON only."


def _why_empty(raw: Any, usage: dict[str, Any]) -> str:
    """Why a reply came back without text, in words: how the model stopped ("length" is the token cap) and how many
    tokens it wrote."""
    from brain.model.router.usage import normalize

    choices = raw.get("choices") if isinstance(raw, dict) else None
    first = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
    written = (normalize(usage) or {}).get("output")
    return f"berhenti: {first.get('finish_reason') or 'tidak disebut'}, {written if written is not None else '?'} token ditulis"


class LLMTrader:
    """Asks the model, counts the calls, tokens and dollars. Never raises out of ``decide``."""

    def __init__(self, model: str = "", *, max_calls: int = 120, timeout_s: float = 25.0, client: Any = None,
                 session_tag: str = "trading-llm") -> None:
        self.model = model or default_model()
        self.max_calls = max_calls
        self.timeout_s = timeout_s
        self._client = client
        self.session_tag = session_tag
        self.calls = self.failures = self.failures_in_row = 0
        self.input_tokens = self.output_tokens = self.cached_tokens = 0
        self.cost_usd = 0.0
        self.unpriced = False
        self.last_error = ""
        self.last_latency_ms = 0
        self.last: dict[str, Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self.model) and self.calls < self.max_calls and self.failures_in_row < MAX_FAILURES

    @property
    def why_unavailable(self) -> str:
        if not self.model:
            return "belum ada model LLM: pilih di halaman trading atau isi DEFAULT_MODEL"
        if self.calls >= self.max_calls:
            return f"batas {self.max_calls} panggilan tercapai"
        if self.failures_in_row >= MAX_FAILURES:
            return f"model gagal {MAX_FAILURES} kali berturut-turut: {self.last_error}"
        return ""

    def _ask(self, prompt: str, system: str) -> tuple[str, dict[str, Any]]:
        from brain.model.connection.response_handler import ResponseHandler
        from brain.utils.workspace_context import set_active_session

        if self._client is None:
            self._client = default_client()
        if self._loop is None:       # the client's connections belong to the loop that opened them
            self._loop = asyncio.new_event_loop()

        async def call() -> Any:
            set_active_session(self.session_tag)
            result = self._client.chat_completion(model=self.model, temperature=0.2, max_tokens=MAX_TOKENS,
                                                  messages=[{"role": "system", "content": system},
                                                            {"role": "user", "content": prompt}])
            return await result if inspect.isawaitable(result) else result

        for attempt in range(EMPTY_RETRIES + 1):
            if attempt:
                self.calls += 1     # the second request is a call of its own, so budgets count it
            raw = self._loop.run_until_complete(asyncio.wait_for(call(), self.timeout_s))
            parsed = ResponseHandler.handle(raw)
            content = parsed.content
            if "{" not in content and parsed.thinking and "{" in parsed.thinking:   # answer cut off or left in the thinking
                content = parsed.thinking
            if content.strip():
                return content, dict(parsed.usage or {})
            self._count(dict(parsed.usage or {}))      # the empty try still spent tokens
        raise ValueError(f"balasan kosong {EMPTY_RETRIES + 1} kali ({_why_empty(raw, dict(parsed.usage or {}))})")

    def _count(self, usage: dict[str, Any]) -> None:
        from brain.model.router import pricing
        from brain.model.router.usage import normalize

        tokens = normalize(usage)
        if not tokens:
            return
        self.input_tokens += tokens["input"]
        self.output_tokens += tokens["output"]
        self.cached_tokens += tokens["cached"]
        cost = pricing.cost_of(self.model, prompt=tokens["input"], output=tokens["output"], cached=tokens["cached"],
                               cache_write=tokens["cache_write"])
        if cost is None:
            self.unpriced = True
        else:
            self.cost_usd += cost

    def decide(self, context: dict[str, Any], system: str) -> dict[str, Any] | None:
        """The model's call on these facts, or None when it is not available or failed (the reason is kept)."""
        with self._lock:
            if not self.available:
                return None
            self.calls += 1
            started = time.monotonic()
            try:
                content, usage = self._ask(build_prompt(context), system)
                self._count(usage)
                answer = parse_decision(content)
            except Exception as exc:  # noqa: BLE001 - a model failure must not stop the run
                self.failures += 1
                self.failures_in_row += 1
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
                logger.warning(f"[llm-trader] {self.model}: {self.last_error}")
                return None
            finally:
                self.last_latency_ms = round((time.monotonic() - started) * 1000)
            self.failures_in_row = 0
            self.last = {**answer, "latency_ms": self.last_latency_ms, "at": time.time()}
            return dict(self.last)

    def ask_text(self, prompt: str, system: str) -> str | None:
        """The model's free-text answer to ``prompt``, or None when it is not available or failed (the reason is kept).
        Counted and priced like ``decide``; the caller parses what it asked for."""
        with self._lock:
            if not self.available:
                return None
            self.calls += 1
            started = time.monotonic()
            try:
                content, usage = self._ask(prompt, system)
                self._count(usage)
            except Exception as exc:  # noqa: BLE001 - a model failure must not stop the caller
                self.failures += 1
                self.failures_in_row += 1
                self.last_error = f"{type(exc).__name__}: {exc}"[:200]
                logger.warning(f"[llm-trader] {self.model}: {self.last_error}")
                return None
            finally:
                self.last_latency_ms = round((time.monotonic() - started) * 1000)
            self.failures_in_row = 0
            return content

    def report(self) -> dict[str, Any]:
        return {"model": self.model, "calls": self.calls, "max_calls": self.max_calls, "failures": self.failures,
                "input_tokens": self.input_tokens, "output_tokens": self.output_tokens, "cached_tokens": self.cached_tokens,
                "cost_usd": round(self.cost_usd, 6), "unpriced": self.unpriced, "last": self.last,
                "last_error": self.last_error, "last_latency_ms": self.last_latency_ms, "available": self.available,
                "why_unavailable": self.why_unavailable}

    def close(self) -> None:
        if self._loop is not None:
            with contextlib.suppress(Exception):
                self._loop.close()
            self._loop = None


SERVED_TTL_S = 300.0
_served: dict[str, Any] = {"at": 0.0, "models": [], "groups": [], "errors": []}
_served_lock = threading.Lock()


async def served_models(*, force: bool = False, timeout_s: float = 12.0) -> dict[str, Any]:
    """The chat models the Router-page providers list right now, by provider. Cached for five minutes.

    These are the only ids a trading LLM can use: anything else (an old DEFAULT_MODEL, a model a
    provider has dropped) would be sent to the default provider and come back "not found".
    """
    from brain.model.router import dispatch
    from brain.model.router.store import get_store
    from brain.model.settings.model_picker import is_chat_model

    with _served_lock:
        if not force and _served["models"] and time.time() - _served["at"] < SERVED_TTL_S:
            return dict(_served)
    providers = [p for p in get_store().providers() if p.enabled and any(a.enabled for a in p.accounts)]

    async def one(provider: Any) -> tuple[Any, list[str], str]:
        try:
            listed = await asyncio.wait_for(dispatch.list_models(provider), timeout_s)
        except Exception as exc:  # noqa: BLE001 - a dead provider leaves its models out and says why
            return provider, [], f"{provider.name}: {str(exc)[:120] or type(exc).__name__}"
        return provider, sorted({str(m["id"]) for m in listed if is_chat_model(str(m["id"]))}), ""

    results = await asyncio.gather(*(one(p) for p in providers))
    groups = [{"provider": p.id, "name": p.name, "prefix": p.prefix, "models": ids} for p, ids, _ in results if ids]
    found = {"at": time.time(), "models": [m for g in groups for m in g["models"]], "groups": groups,
             "errors": [err for _, _, err in results if err]}
    with _served_lock:
        _served.update(found)
    return dict(found)


def served_models_sync(*, force: bool = False) -> dict[str, Any]:
    """``served_models`` from plain (non-async) code, such as a FastAPI sync endpoint's thread."""
    with _served_lock:
        if not force and _served["models"] and time.time() - _served["at"] < SERVED_TTL_S:
            return dict(_served)
    return asyncio.run(served_models(force=force))


def resolve_model(wanted: str, served: list[str]) -> tuple[str, str]:
    """The model to use and, if it cannot be used, why. An empty list (providers unreachable) checks nothing."""
    wanted = (wanted or "").strip()
    if wanted:
        if served and wanted not in served:
            return wanted, (f"Model {wanted} tidak dilayani provider Router mana pun saat ini. "
                            "Pilih model dewan di halaman trading.")
        return wanted, ""
    candidates = []
    with contextlib.suppress(Exception):
        from brain.model.router.store import get_store
        candidates.append(str(get_store().meta("default_model", "") or ""))
    with contextlib.suppress(Exception):
        from brain.config.settings import get_settings
        candidates.append(str(get_settings().default_model or ""))
    for candidate in candidates:
        if candidate and (not served or candidate in served):
            return candidate, ""
    stale = next((c for c in candidates if c), "")
    if stale:
        return "", f"Model default {stale} tidak dilayani Router lagi. Pilih model dewan di halaman trading."
    return "", "Belum ada model LLM. Pilih model dewan di halaman trading."


async def list_models(force: bool = False) -> dict[str, Any]:
    """What the panel's picker shows: every served model by provider, the ones used lately first."""
    from brain.model.router.usage import get_usage_log

    served = await served_models(force=force)
    used = [row["model"] for row in get_usage_log().summary("30d", "model")["rows"]]
    recent = [m for m in used if m in set(served["models"])][:12]
    default, problem = resolve_model("", served["models"])
    return {"groups": served["groups"], "models": served["models"], "recent": recent, "default": default,
            "default_problem": problem, "errors": served["errors"]}


__all__ = ["LLMTrader", "load_config", "save_config", "parse_decision", "build_prompt", "list_models", "served_models",
           "served_models_sync", "resolve_model"]
