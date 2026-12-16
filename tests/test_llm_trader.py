"""The trading LLM: parsing, counting and pricing its calls, the paper simulation's LLM rule and log, and the forward test's gate.

The model is a fake: no network, no tokens spent.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest

from addons.trading.quant import llm_trader
from addons.trading.quant.llm_trader import LLMTrader, parse_decision
from brain.model.router import pricing


class FakeClient:
    def __init__(self, replies: list[Any]) -> None:
        self.replies, self.prompts = list(replies), []

    async def chat_completion(self, model: str, messages: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        self.prompts.append(messages[-1]["content"])
        reply = self.replies.pop(0) if self.replies else '{"side": "none"}'
        if isinstance(reply, Exception):
            raise reply
        return {"choices": [{"message": {"content": reply}}],
                "usage": {"prompt_tokens": 1000, "completion_tokens": 50, "total_tokens": 1050}}


class EmptyFirst(FakeClient):
    """A thinking model that sometimes spends its whole answer on thinking: empty text, cut at the token cap."""

    def __init__(self, replies: list[Any], empties: int) -> None:
        super().__init__(replies)
        self.empties = empties

    async def chat_completion(self, model: str, messages: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        if self.empties:
            self.empties -= 1
            self.prompts.append(messages[-1]["content"])
            return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": 2400, "total_tokens": 3400}}
        return await super().chat_completion(model, messages, **kw)


class ThinksLong(FakeClient):
    """A reasoning model that thinks ``need`` tokens before it writes: given less room it stops at the cap with nothing
    written, as DeepSeek flash did on a level seat drill (2026-12-16: 3337 to 7176 tokens, every try cut at 2400)."""

    def __init__(self, replies: list[Any], need: int) -> None:
        super().__init__(replies)
        self.need, self.rooms = need, []

    async def chat_completion(self, model: str, messages: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
        self.rooms.append(kw["max_tokens"])
        if kw["max_tokens"] < self.need + 50:
            self.prompts.append(messages[-1]["content"])
            return {"choices": [{"message": {"content": ""}, "finish_reason": "length"}],
                    "usage": {"prompt_tokens": 1000, "completion_tokens": kw["max_tokens"]}}
        return await super().chat_completion(model, messages, **kw)


def test_a_long_thinking_model_has_room_to_answer_at_once():
    client = ThinksLong(['{"side": "none", "confidence": 0.42, "why": "ruang naik dan turun sama"}'], need=7176)
    trader = LLMTrader("unknown/model", client=client)
    answer = trader.decide({"price": 1}, "SYS")
    assert answer is not None and answer["side"] == "none", trader.last_error
    assert trader.calls == 1 and len(client.rooms) == 1, "the longest thinking measured fits the first try"


def test_the_trading_answer_asks_no_more_room_than_a_chat_answer():
    """Every model the owner picks already answers chats with the client's default room; asking more could be refused."""
    from brain.model.connection.api_client import APIClient

    chat_default = inspect.signature(APIClient.chat_completion).parameters["max_tokens"].default
    client = ThinksLong([], need=0)
    LLMTrader("unknown/model", client=client).decide({"price": 1}, "SYS")
    assert client.rooms and client.rooms[0] <= chat_default


def test_an_empty_answer_is_asked_once_more_and_counted():
    client = EmptyFirst(['{"side": "sell", "confidence": 0.6, "why": "turun"}'], empties=1)
    trader = LLMTrader("unknown/model", client=client)
    answer = trader.decide({"price": 1}, "SYS")
    assert answer is not None and answer["side"] == "sell"
    assert trader.calls == 2 and len(client.prompts) == 2, "the second request is a call of its own"
    assert trader.output_tokens == 2450, "the empty try's tokens are counted too"


def test_two_empty_answers_say_why():
    trader = LLMTrader("unknown/model", client=EmptyFirst([], empties=2))
    assert trader.decide({"price": 1}, "SYS") is None
    assert "balasan kosong 2 kali (berhenti: length, 2400 token ditulis)" in trader.last_error and trader.calls == 2


@pytest.fixture(autouse=True)
def private_prices(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing, "_book", pricing.PriceBook(tmp_path / "prices.json"))
    monkeypatch.setattr(pricing, "store_dir", lambda: tmp_path)


@pytest.mark.parametrize(("text", "side"), [
    ('{"side": "buy", "confidence": 0.7, "why": "trend"}', "buy"),
    ('Sure.\n```json\n{"side": "SELL", "confidence": 2}\n```', "sell"),
    ('thinking... {"side": "long"}', "buy"),
    ('{"side": "wait", "confidence": "x"}', "none"),
])
def test_replies_are_read_and_checked(text, side):
    answer = parse_decision(text)
    assert answer["side"] == side and 0 <= answer["confidence"] <= 1


@pytest.mark.parametrize("text", ["no json here", '{"side": "moon"}', "[1, 2]"])
def test_bad_replies_are_refused(text):
    with pytest.raises(ValueError):
        parse_decision(text)


def test_calls_are_counted_priced_and_capped():
    client = FakeClient(['{"side": "buy", "confidence": 0.6, "why": "a"}'] * 3)
    trader = LLMTrader("claude-haiku-5-5", max_calls=2, client=client)
    assert trader.decide({"symbol": "XAUUSD", "news_brief": "Gold up"}, "SYS")["side"] == "buy"
    assert "News and market mood (news_brief):\nGold up" in client.prompts[0] and '"symbol":"XAUUSD"' in client.prompts[0]
    trader.decide({}, "SYS")
    assert trader.decide({}, "SYS") is None and "batas 2 panggilan" in trader.why_unavailable
    report = trader.report()
    assert report["calls"] == 2 and report["input_tokens"] == 2000 and report["output_tokens"] == 100
    assert report["cost_usd"] == pytest.approx(2 * (1000 * 0.10 + 50 * 0.50) / 1e6) and not report["unpriced"]


def test_a_model_that_keeps_failing_is_left_alone():
    trader = LLMTrader("unknown/model", client=FakeClient([RuntimeError("502"), "not json", '{"side": "buy"}']))
    assert trader.decide({}, "SYS") is None and trader.decide({}, "SYS") is None
    assert not trader.available and "gagal 2 kali" in trader.why_unavailable
    assert trader.decide({}, "SYS") is None and trader.calls == 2


def test_the_chosen_model_is_saved_and_an_older_file_is_still_read(tmp_path, monkeypatch):
    path = tmp_path / "llm.json"
    assert llm_trader.save_config("  vk/x ", path) == {"model": "vk/x"} == llm_trader.load_config(path)
    path.write_text('{"model": "vk/old", "sim_enabled": true, "forward_mode": "confirm"}', encoding="utf-8")
    assert llm_trader.load_config(path) == {"model": "vk/old"}
    path.write_text("[]", encoding="utf-8")
    monkeypatch.setenv("TRADING_LLM_MODEL", "vk/env")
    assert llm_trader.load_config(path) == {"model": "vk/env"}, "a broken file: the environment's model"


# ── only models the Router serves ──────────────────────────────────────────
def test_the_model_must_be_one_the_router_serves(monkeypatch):
    from brain.config import settings as settings_module

    served = ["vky/gemini/gemini-3.8-flash", "9R/kg/claude-haiku-5-5"]
    assert llm_trader.resolve_model("vky/gemini/gemini-3.8-flash", served) == ("vky/gemini/gemini-3.8-flash", "")
    model, problem = llm_trader.resolve_model("ag/gemini-3.8-flash-high", served)
    assert "tidak dilayani" in problem
    assert llm_trader.resolve_model("anything", []) == ("anything", ""), "providers unreachable: nothing to check against"

    class Settings:
        default_model = "ag/gemini-3.8-flash-high"     # an old DEFAULT_MODEL in .env

    monkeypatch.setattr(settings_module, "get_settings", lambda: Settings())
    model, problem = llm_trader.resolve_model("", served)
    assert model == "" and "ag/gemini-3.8-flash-high tidak dilayani Router lagi" in problem
    Settings.default_model = "9R/kg/claude-haiku-5-5"
    assert llm_trader.resolve_model("", served) == ("9R/kg/claude-haiku-5-5", "")


def test_the_picker_lists_models_by_provider(monkeypatch):
    import asyncio

    from brain.model.router import dispatch
    from brain.model.router.store import get_store

    store = get_store()
    provider = store.add_provider({"name": "Picker Test", "base_url": "http://127.0.0.1:9/v1", "prefix": "pk/", "kind": "openai"})
    store.add_account(provider.id, {"api_key": "sk-test-1234567890"})

    async def fake_list(p: Any, account: Any = None) -> list[dict[str, Any]]:
        return [{"id": "pk/fast-chat"}, {"id": "pk/text-embedding-3"}] if p.id == provider.id else []

    monkeypatch.setattr(dispatch, "list_models", fake_list)
    try:
        r = asyncio.run(llm_trader.list_models(force=True))
        group = next(g for g in r["groups"] if g["provider"] == provider.id)
        assert group["name"] == "Picker Test" and group["models"] == ["pk/fast-chat"], "embedding models are left out"
    finally:
        store.delete_provider(provider.id)
        llm_trader._served.update({"at": 0.0, "models": [], "groups": [], "errors": []})


def test_router_clients_are_not_shared_between_event_loops():
    import asyncio

    from brain.model.router import dispatch
    from brain.model.router.store import Account, ProviderConfig

    provider = ProviderConfig(id="loop-test", name="Loop", kind="openai", base_url="http://127.0.0.1:9/v1", prefix="lt/")
    account = Account(id="a1", label="a", api_key="sk-x")

    async def grab() -> tuple[Any, list[Any]]:
        client = dispatch._client(provider, account)
        return client, [loop for loop in dispatch._client_loops.values() if loop.is_closed()]

    first, _ = asyncio.run(grab())
    second, stale = asyncio.run(grab())
    assert first is not second, "the second loop gets its own client, not one bound to a closed loop"
    assert stale == [], "clients of closed loops are dropped"


