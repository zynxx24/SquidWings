"""The built-in model router: provider store, smart rotation, Claude translation, token log, dispatch, API.

Offline. HTTP goes through httpx.MockTransport, so no request leaves the process.
"""

from __future__ import annotations

import asyncio
import json
import os
import stat
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from brain.harness import model_errors
from brain.model.router import anthropic as A
from brain.model.router import dispatch as D
from brain.model.router import usage as U
from brain.model.router.rotation import NoAccountError, Rotator, get_rotator
from brain.model.router.store import Store, StoreError, get_store
from brain.utils.exceptions import ModelError, RateLimitError


@pytest.fixture(autouse=True)
def fresh(tmp_path, monkeypatch):
    monkeypatch.setenv("ROUTER_STORE_DIR", str(tmp_path / "router"))
    for p in get_store().providers():
        get_store().delete_provider(p.id)
    get_rotator()._health.clear()
    get_rotator()._sticky.clear()
    D._clients.clear()
    yield


def _provider(kind="openai", keys=("key-aaaa-1111", "key-bbbb-2222"), **extra):
    return get_store().add_provider({"name": f"Test {kind}", "kind": kind, "base_url": "https://up.example/v1",
                                     "prefix": "t/" if kind == "openai" else "c/", "api_keys": list(keys), **extra})


# ---------------------------------------------------------------- store


def test_store_saves_with_owner_only_permissions_and_masks_keys(tmp_path):
    p = _provider()
    path = get_store().path
    if os.name != "nt":                      # Windows keeps a profile private with ACLs, not mode bits
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    public = json.dumps(get_store().public(), ensure_ascii=False)
    assert "key-aaaa-1111" not in public and "key-aa…1111" in public
    assert get_store().route("t/gpt-x").id == p.id and get_store().route("other/x") is None
    assert Store(get_store().folder).providers()[0].accounts[1].api_key == "key-bbbb-2222"   # survives a reload


def test_store_refuses_bad_input():
    _provider()
    with pytest.raises(StoreError, match="Prefix"):
        get_store().add_provider({"name": "Dup", "base_url": "https://x/v1", "prefix": "t/"})
    with pytest.raises(StoreError, match="http"):
        get_store().add_provider({"name": "Bad", "base_url": "ftp://x"})
    with pytest.raises(StoreError, match="sudah ada"):
        get_store().add_account(get_store().providers()[0].id, {"api_key": "key-aaaa-1111"})


def test_pasted_full_endpoint_and_multi_line_keys():
    p = get_store().add_provider({"name": "Paste", "base_url": "https://x.example/v1/chat/completions/"})
    assert p.base_url == "https://x.example/v1" and p.prefix == "paste/"
    added = get_store().add_account(p.id, {"api_key": "k1-xxxxxxxx\nk2-xxxxxxxx\n\n", "label": "free"})
    assert [a.label for a in added] == ["free 1", "free 2"]


# ---------------------------------------------------------------- rotation


class Clock:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def _picks(r, p, n, session=""):
    out = []
    for _ in range(n):
        a = r.pick(p, session).account
        r.release(p.id, a.id)
        out.append(a.label)
    return out


def test_round_robin_follows_weights_without_bursts():
    p = _provider(keys=("k-1xxxxxxx", "k-2xxxxxxx", "k-3xxxxxxx"), strategy="round_robin")
    get_store().update_account(p.id, p.accounts[0].id, {"weight": 2})
    p = get_store().get(p.id)
    labels = _picks(Rotator(Clock()), p, 8)
    assert labels.count("akun 1") == 4 and labels.count("akun 2") == 2 and labels.count("akun 3") == 2
    assert all(labels[i] != labels[i + 1] or labels[i] == "akun 1" for i in range(7))
    assert "akun 1akun 1akun 1" not in "".join(labels)


def test_a_failed_key_is_asked_again_with_a_smaller_share():
    """The owner's choice (2026-12-16): nothing rests after an error. A 429 lowers the key's share; it is not benched."""
    r = Rotator(Clock())
    p = _provider()
    first = r.pick(p).account
    r.release(p.id, first.id)
    assert r.failure(p.id, first.id, status=429, message="slow down") is None
    other = next(a.label for a in p.accounts if a.id != first.id)
    labels = _picks(r, p, 20)
    assert first.label in labels, "the key that failed is asked again"
    assert labels.count(first.label) < labels.count(other)


@pytest.mark.parametrize(("status", "message"), [
    (429, "rate limited"), (402, "token budget exhausted"), (429, "You exceeded your current quota"),
    (401, "invalid key"), (403, "forbidden"), (500, "upstream broke"), (0, "cannot connect"),
])
def test_no_error_benches_the_only_key(status, message):
    """One key in front of a router (9router behind "lh/"): whatever it answered, the next request still goes out."""
    r = Rotator(Clock())
    p = _provider(keys=("only-key-1111",))
    account = p.accounts[0]
    for _ in range(3):
        r.failure(p.id, account.id, status=status, message=message, model="qwen4-max")
    assert r.pick(p).account.id == account.id
    assert r.snapshot(p)[account.id]["status"] == "siap"


def test_every_key_refused_still_sends_the_next_request():
    """Before 2026-12-16 every refused key rested and the request failed with "sedang istirahat"; now it goes out."""
    r = Rotator(Clock())
    p = _provider()
    for a in p.accounts:
        r.failure(p.id, a.id, status=401, message="invalid key")
    assert r.pick(p).account.id in {a.id for a in p.accounts}


def test_the_old_cooldown_setting_rests_nothing(monkeypatch):
    """ROUTER_KEY_COOLDOWN_S may still sit in an old .env: it no longer does anything."""
    monkeypatch.setenv("ROUTER_KEY_COOLDOWN_S", "40")
    r = Rotator(Clock())
    p = _provider(keys=("only-key-1111",))
    r.failure(p.id, p.accounts[0].id, status=429, message="slow down")
    assert r.pick(p).account.id == p.accounts[0].id


def test_a_model_outside_the_key_plan_leaves_the_keys_record_clean():
    """Kagiro answers 403 "model qwen4-max tidak termasuk paket key ini": the key still serves its own models."""
    r = Rotator(Clock())
    p = _provider(keys=("only-key-1111",))
    account = p.accounts[0]
    r.failure(p.id, account.id, status=403, model="qwen4-max",
              message="model qwen4-max tidak termasuk paket key ini · daftar model aktif di /v1/models")
    state = r.snapshot(p)[account.id]
    assert state["success_pct"] == 100 and state["status"] == "siap" and state["errors"] == 1
    assert r.pick(p, "chat-a").account.id == account.id


def test_dispatch_reports_a_model_outside_the_key_plan_and_keeps_the_key(monkeypatch):
    p = _provider(keys=("only-key-1111",))

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        if model == "qwen4-max":
            return httpx.Response(403, json={"error": {"message": "model qwen4-max tidak termasuk paket key ini",
                                                       "type": "permission_error", "code": "insufficient_quota"}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"},
                                                      "finish_reason": "stop"}]})

    _mock(monkeypatch, handler)
    with pytest.raises(ModelError) as info:
        asyncio.run(D.chat(p, "t/qwen4-max", [{"role": "user", "content": "hi"}]))
    assert not isinstance(info.value, RateLimitError)
    assert info.value.status_code == 403 and "tidak termasuk paket" in str(info.value)
    out = asyncio.run(D.chat(p, "t/deepseek-v4.1-flash-1017", [{"role": "user", "content": "hi"}]))
    assert out["choices"][0]["message"]["content"] == "ok"
    with pytest.raises(ModelError, match="qwen4-max") as again:
        asyncio.run(D.chat(p, "t/qwen4-max", [{"role": "user", "content": "hi"}]))
    assert not isinstance(again.value, RateLimitError), "a model the key lacks is not a wait-and-retry case"
    assert model_errors.classify(info.value) == "not_found"
    assert model_errors.classify(again.value) == "not_found"


def test_reset_clears_an_accounts_record():
    r = Rotator(Clock())
    p = _provider(keys=("only-key-1111",))
    r.failure(p.id, p.accounts[0].id, status=500, message="broke")
    r.reset(p.id)
    state = r.snapshot(p)[p.accounts[0].id]
    assert state["errors"] == 0 and state["success_pct"] == 100 and state["last_error"] == ""


def test_a_missing_model_404_moves_the_request_to_the_next_key(monkeypatch):
    """Seen in usage.db: "model not found: ag/gemini-3.8-flash-high" from one key, 12 failed turns. Every turn now ends
    on the key that has the model; the key without it may be asked again (nothing rests) but never ends a turn."""
    p = _provider(keys=("k-1xxxxxxx", "k-2xxxxxxx"))
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"]
        seen.append(key)
        if key.endswith("k-1xxxxxxx"):
            return httpx.Response(404, json={"error": {"message": "model not found: ag/gemini-3.8-flash-high"}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"},
                                                      "finish_reason": "stop"}]})

    _mock(monkeypatch, handler)
    for _ in range(3):
        out = asyncio.run(D.chat(p, "t/ag/gemini-3.8-flash-high", [{"role": "user", "content": "hi"}]))
        assert out["choices"][0]["message"]["content"] == "ok"
    assert seen.count("Bearer k-2xxxxxxx") == 3


def test_a_router_403_that_names_the_model_does_not_lock_the_model_out(monkeypatch):
    """9router answered "[antigravity/gemini-4-hydrogen] [403]: HTTP 403 (reset after 1m 56s)" while its account was
    spent (2026-12-16). That names the model, so it used to rest the model on the key for 30 minutes; now the next
    request is sent."""
    p = _provider(keys=("only-key-1111",))
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(403, json={"error": {"message": "[antigravity/gemini-4-hydrogen] [403]: HTTP 403 "
                                                                  "(reset after 1m 56s)"}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"},
                                                      "finish_reason": "stop"}]})

    _mock(monkeypatch, handler)
    with pytest.raises(ModelError):
        asyncio.run(D.chat(p, "t/ag/gemini-4-hydrogen", [{"role": "user", "content": "hi"}]))
    out = asyncio.run(D.chat(p, "t/ag/gemini-4-hydrogen", [{"role": "user", "content": "hi"}]))
    assert out["choices"][0]["message"]["content"] == "ok" and len(calls) == 2


def test_a_404_that_is_not_about_the_model_still_fails_at_once(monkeypatch):
    p = _provider(keys=("k-1xxxxxxx", "k-2xxxxxxx"))
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(404, json={"error": {"message": "path /v1/chat/completions not found"}})

    _mock(monkeypatch, handler)
    with pytest.raises(ModelError):
        asyncio.run(D.chat(p, "t/x", [{"role": "user", "content": "hi"}]))
    assert len(calls) == 1


def test_smart_keeps_a_session_on_one_account_for_its_cache():
    r = Rotator(Clock())
    p = _provider(keys=("k-1xxxxxxx", "k-2xxxxxxx", "k-3xxxxxxx"))
    chat_a = _picks(r, p, 5, session="chat-a")
    assert len(set(chat_a)) == 1
    others = {_picks(r, p, 1, session=f"chat-{i}")[0] for i in range(6)}
    assert len(others) == 3, "different chats still spread over every account"
    # The sticky account fails: it gives up the chat, and once the chat lands on a healthy account it stays there.
    stuck = next(a for a in p.accounts if a.label == chat_a[0])
    r.failure(p.id, stuck.id, status=429, message="slow down")
    assert r.snapshot(p)[stuck.id]["sessions"] == 0
    moved = _picks(r, p, 6, session="chat-a")
    first_good = next(i for i, x in enumerate(moved) if x != stuck.label)
    assert len(set(moved[first_good:])) == 1


def test_smart_gives_a_slow_flaky_account_less_traffic_not_none():
    r = Rotator(Clock())
    p = _provider()
    good, bad = p.accounts
    for _ in range(5):
        r.success(p.id, good.id, 400)
        r.success(p.id, bad.id, 1600)
    for _ in range(2):   # a failure then a success: nothing rests, the record only dips
        r.failure(p.id, bad.id, status=500)
        r.success(p.id, bad.id, 1600)
    labels = _picks(r, p, 40)
    assert labels.count(good.label) > labels.count(bad.label) * 2
    assert labels.count(bad.label) >= 1


def test_fill_first_always_asks_the_first_account_first():
    r = Rotator(Clock())
    p = _provider(strategy="fill_first")
    assert set(_picks(r, p, 5)) == {"akun 1"}
    r.failure(p.id, p.accounts[0].id, status=429, message="slow down")
    assert set(_picks(r, p, 3)) == {"akun 1"}, "nothing rests: the main key is asked first again"
    assert r.pick(p, exclude={p.accounts[0].id}).account.label == "akun 2", "a request it failed moves down the list"


def test_concurrency_limit_is_respected():
    r = Rotator(Clock())
    p = _provider()
    for a in p.accounts:
        get_store().update_account(p.id, a.id, {"max_concurrency": 1})
    p = get_store().get(p.id)
    r.pick(p), r.pick(p)
    with pytest.raises(NoAccountError) as info:
        r.pick(p)
    assert info.value.retry_after == 1.0 and "penuh" in str(info.value)


# ---------------------------------------------------------------- Claude translation


def test_openai_payload_becomes_a_claude_request():
    payload = {
        "messages": [
            {"role": "system", "content": "Be brief."},
            {"role": "user", "content": [{"type": "text", "text": "Look"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"a.py\"}"}}]},
            {"role": "tool", "tool_call_id": "call_1", "content": "print(1)"},
            {"role": "user", "content": "and now?"},
        ],
        "tools": [{"type": "function", "function": {"name": "read_file", "description": "Read", "parameters": {"type": "object"}}}],
        "max_tokens": 500, "temperature": 0.3, "stop": "END",
    }
    body = A.to_request(payload, "claude-x")
    assert body["system"][0]["text"] == "Be brief." and body["system"][0]["cache_control"] == {"type": "ephemeral"}
    roles = [t["role"] for t in body["messages"]]
    assert roles == ["user", "assistant", "user"], "tool result and the next user text merge into one turn"
    assert body["messages"][0]["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": "AAAA"}
    assert body["messages"][1]["content"] == [{"type": "tool_use", "id": "call_1", "name": "read_file", "input": {"path": "a.py"}}]
    assert body["messages"][2]["content"][0] == {"type": "tool_result", "tool_use_id": "call_1", "content": "print(1)"}
    assert body["messages"][2]["content"][-1]["cache_control"] == {"type": "ephemeral"}
    assert body["tools"][0]["input_schema"] == {"type": "object"} and body["tool_choice"] == {"type": "auto"}
    assert body["stop_sequences"] == ["END"] and body["max_tokens"] == 500 and body["temperature"] == 0.3


def test_claude_reply_becomes_a_chat_completion():
    data = {"id": "msg_1", "stop_reason": "tool_use",
            "content": [{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "Reading."},
                        {"type": "tool_use", "id": "tu_1", "name": "read_file", "input": {"path": "x"}}],
            "usage": {"input_tokens": 100, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 50, "output_tokens": 40}}
    out = A.to_response(data, "c/claude-x")
    msg = out["choices"][0]["message"]
    assert out["choices"][0]["finish_reason"] == "tool_calls"
    assert msg["content"] == "Reading." and msg["reasoning_content"] == "hmm"
    assert json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"path": "x"}
    assert out["usage"]["prompt_tokens"] == 1050 and out["usage"]["prompt_tokens_details"]["cached_tokens"] == 900


def test_claude_stream_events_become_openai_chunks():
    t = A.StreamTranslator("c/claude-x")
    events = [
        {"type": "message_start", "message": {"id": "m", "usage": {"input_tokens": 10, "cache_read_input_tokens": 90}}},
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
        {"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "id": "tu", "name": "f", "input": {}}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "{\"a\":"}},
        {"type": "content_block_delta", "index": 1, "delta": {"type": "input_json_delta", "partial_json": "1}"}},
        {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 7}},
        {"type": "message_stop"},
    ]
    chunks = [c for e in events for c in t.feed(e)]
    deltas = [c["choices"][0]["delta"] for c in chunks if c["choices"]]
    assert "".join(d.get("content", "") for d in deltas) == "Hi"
    args = "".join(tc["function"].get("arguments", "") for d in deltas for tc in d.get("tool_calls", []))
    assert args == "{\"a\":1}"
    assert any(c["choices"] and c["choices"][0]["finish_reason"] == "tool_calls" for c in chunks)
    assert chunks[-1]["usage"]["prompt_tokens"] == 100 and chunks[-1]["usage"]["completion_tokens"] == 7

    from brain.model.stream.stream_handler import StreamAggregator

    async def replay():
        for c in chunks:
            yield c

    parsed = asyncio.run(StreamAggregator().aggregate(replay()))
    assert parsed.content == "Hi" and parsed.tool_calls[0]["name"] == "f" and parsed.tool_calls[0]["arguments"] == {"a": 1}


# ---------------------------------------------------------------- usage log


def test_usage_normalizes_both_formats():
    assert U.normalize({"prompt_tokens": 100, "completion_tokens": 20, "prompt_tokens_details": {"cached_tokens": 60}}) == \
        {"input": 100, "output": 20, "cached": 60, "cache_write": 0, "total": 120}
    assert U.normalize({"input_tokens": 10, "cache_read_input_tokens": 80, "cache_creation_input_tokens": 5, "output_tokens": 3}) == \
        {"input": 95, "output": 3, "cached": 80, "cache_write": 5, "total": 98}
    assert U.normalize(None) is None


def test_usage_periods_groups_and_series(tmp_path):
    log = U.UsageLog(tmp_path / "u.db")
    now = time.time()
    log.record(provider="p1", account="a1", account_label="satu", model="t/m1", ts=now - 60,
               usage={"prompt_tokens": 100, "completion_tokens": 10, "prompt_tokens_details": {"cached_tokens": 50}})
    log.record(provider="p1", account="a2", model="t/m2", ts=now - 7200, usage={"prompt_tokens": 1000, "completion_tokens": 100})
    log.record(provider="p2", model="x/m3", ts=now - 3 * 86400, usage={"prompt_tokens": 5, "completion_tokens": 5})
    log.record(provider="p2", model="x/m3", ts=now - 40 * 86400, usage={"prompt_tokens": 7, "completion_tokens": 7})
    log.record(provider="p1", model="t/m1", ts=now - 30, usage=None, stream=True)
    log.record(provider="p1", model="t/m1", ts=now - 20, usage=None, ok=False, error="boom")
    hour = log.summary("1h", "provider", now=now)
    assert hour["totals"]["requests"] == 3 and hour["totals"]["total"] == 110 and hour["totals"]["errors"] == 1
    assert hour["totals"]["unreported"] == 1 and hour["totals"]["cache_hit_pct"] == 50.0
    assert len(hour["series"]) in (12, 13) and sum(b["total"] for b in hour["series"]) == 110
    assert log.summary("24h", "account", now=now)["totals"]["total"] == 1210
    assert {r["model"] for r in log.summary("7d", "model", now=now)["rows"]} == {"t/m1", "t/m2", "x/m3"}
    assert log.summary("30d", now=now)["totals"]["total"] == 1220
    assert log.summary("all", now=now)["totals"]["total"] == 1234
    with pytest.raises(ValueError):
        log.summary("2y")


# ---------------------------------------------------------------- dispatch


def _mock(monkeypatch, handler):
    real = D._client

    def fake(provider, account):
        key = (provider.id, account.id, provider.base_url, provider.timeout_s)
        if key not in D._clients:
            D._clients[key] = httpx.AsyncClient(base_url=provider.base_url, headers=D._headers(provider, account.api_key),
                                                transport=httpx.MockTransport(handler))
        return D._clients[key]

    monkeypatch.setattr(D, "_client", fake)
    return real


def test_dispatch_fails_over_from_a_rate_limited_key_and_logs_tokens(monkeypatch):
    p = _provider()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["authorization"].split()[-1]
        seen.append(key)
        body = json.loads(request.content)
        assert body["model"] == "gpt-x", "the prefix is stripped on the wire"
        if key == "key-aaaa-1111":
            return httpx.Response(429, headers={"retry-after": "20"}, json={"error": {"message": "slow down"}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
                                         "usage": {"prompt_tokens": 12, "completion_tokens": 3}})

    _mock(monkeypatch, handler)
    for _ in range(6):
        out = asyncio.run(D.chat(p, "t/gpt-x", [{"role": "user", "content": "hi"}]))
        assert out["choices"][0]["message"]["content"] == "ok"
    assert seen.count("key-bbbb-2222") == 6, "every request ends on the key that answers"
    assert seen.count("key-aaaa-1111") >= 2, "the rate-limited key is asked again: nothing rests"
    totals = U.get_usage_log().summary("1h", "account")
    assert totals["totals"]["total"] == 90 and totals["totals"]["errors"] == seen.count("key-aaaa-1111")


def test_dispatch_does_not_punish_a_key_for_a_bad_request(monkeypatch):
    p = _provider()
    _mock(monkeypatch, lambda request: httpx.Response(400, json={"error": {"message": "bad param"}}))
    with pytest.raises(ModelError) as info:
        asyncio.run(D.chat(p, "t/gpt-x", [{"role": "user", "content": "hi"}]))
    assert info.value.status_code == 400
    assert all(s["success_pct"] == 100 and not s["errors"] for s in get_rotator().snapshot(p).values())


@pytest.mark.parametrize(("status", "kind"), [(401, "auth"), (403, "auth"), (402, "billing")])
def test_a_refused_key_is_not_reported_as_a_rate_limit(monkeypatch, status, kind):
    p = _provider()
    _mock(monkeypatch, lambda request: httpx.Response(status, json={"error": {"message": "refused"}}))
    with pytest.raises(ModelError) as info:
        asyncio.run(D.chat(p, "t/gpt-x", [{"role": "user", "content": "hi"}]))
    assert not isinstance(info.value, RateLimitError)
    assert model_errors.classify(info.value) == kind


def test_dispatch_raises_rate_limit_when_every_key_is_out(monkeypatch):
    p = _provider()
    _mock(monkeypatch, lambda request: httpx.Response(429, headers={"retry-after": "120"}, json={"error": "limit"}))
    with pytest.raises(RateLimitError):
        asyncio.run(D.chat(p, "t/gpt-x", [{"role": "user", "content": "hi"}]))


def test_dispatch_speaks_claude_with_its_headers(monkeypatch):
    p = _provider(kind="anthropic", keys=("sk-ant-xxxxxx",))
    get_store().update_provider(p.id, {"base_url": "https://api.anthropic.example"})
    p = get_store().get(p.id)

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/messages"
        assert request.headers["x-api-key"] == "sk-ant-xxxxxx" and request.headers["anthropic-version"]
        assert "authorization" not in request.headers
        body = json.loads(request.content)
        assert body["model"] == "claude-x" and body["messages"][0]["role"] == "user"
        return httpx.Response(200, json={"id": "m", "stop_reason": "end_turn", "content": [{"type": "text", "text": "halo"}],
                                         "usage": {"input_tokens": 5, "cache_read_input_tokens": 20, "output_tokens": 2}})

    _mock(monkeypatch, handler)
    out = asyncio.run(D.chat(p, "c/claude-x", [{"role": "user", "content": "hi"}]))
    assert out["choices"][0]["message"]["content"] == "halo"
    assert U.get_usage_log().summary("1h")["totals"]["cached"] == 20


def test_dispatch_streams_claude_and_records_usage(monkeypatch):
    p = _provider(kind="anthropic", keys=("sk-ant-yyyyyy",))
    sse = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in [
        {"type": "message_start", "message": {"id": "m", "usage": {"input_tokens": 4}}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "yo"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ])
    _mock(monkeypatch, lambda request: httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"}))

    async def run():
        return [c async for c in D.chat_stream(p, "c/claude-x", [{"role": "user", "content": "hi"}])]

    chunks = asyncio.run(run())
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in chunks if c["choices"]) == "yo"
    assert U.get_usage_log().summary("1h")["totals"]["total"] == 5


def test_openai_stream_asks_for_usage(monkeypatch):
    p = _provider()
    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"a"}}]}\n\ndata: [DONE]\n\n')

    _mock(monkeypatch, handler)

    async def run():
        return [c async for c in D.chat_stream(p, "t/gpt-x", [{"role": "user", "content": "hi"}])]

    asyncio.run(run())
    assert bodies[0]["stream_options"] == {"include_usage": True}


def test_api_client_routes_router_models_through_the_dispatcher(monkeypatch):
    from brain.model.connection.api_client import APIClient

    _provider()
    calls = {}

    async def fake_chat(provider, model, messages, **kw):
        calls["model"] = model
        return {"choices": [{"message": {"content": "via router"}}]}

    monkeypatch.setattr(D, "chat", fake_chat)
    client = APIClient("https://main.example/v1", "main-key")
    out = asyncio.run(client.chat_completion("t/gpt-x", [{"role": "user", "content": "hi"}]))
    assert out["choices"][0]["message"]["content"] == "via router" and calls["model"] == "t/gpt-x"
    assert client.provider_of("t/gpt-x") == get_store().providers()[0].id
    assert get_store().providers()[0].id in client.provider_ids


def test_list_models_tags_the_prefix_and_adds_manual_ids(monkeypatch):
    p = _provider(models="extra-1")
    _mock(monkeypatch, lambda request: httpx.Response(200, json={"data": [{"id": "gpt-x"}, {"id": "extra-1"}]}))
    ids = [m["id"] for m in asyncio.run(D.list_models(p))]
    assert ids == ["t/gpt-x", "t/extra-1"]


# ---------------------------------------------------------------- HTTP API


def _no_fetch(monkeypatch, models=("gpt-x", "gpt-y")):
    async def fake(provider, account=None):
        return [{"id": provider.prefix + m, "owned_by": provider.id} for m in models]

    monkeypatch.setattr(D, "list_models", fake)


def test_from_elsewhere_the_router_needs_its_pin_even_after_the_access_pin(monkeypatch):
    from brain.security import access_gate
    from web.server import app

    _no_fetch(monkeypatch)
    local = TestClient(app, client=("127.0.0.1", 5000))
    r = local.post("/api/router/providers", json={"name": "Nine", "kind": "openai", "base_url": "http://127.0.0.1:20128/v1",
                                                   "api_keys": ["sk-local-123456"]})
    assert r.status_code == 200, r.text
    pid = r.json()["provider"]["id"]
    assert r.json()["models"]["count"] == 2, "models are fetched as soon as the provider is added"

    far = TestClient(app, client=("203.0.113.9", 5000))
    assert far.get("/api/router/providers").status_code == 401, "no access cookie, no router"
    access_gate.set_pin("246810")
    far.cookies.set(access_gate.COOKIE, access_gate.issue())
    listing = far.get("/api/router/providers").json()
    assert listing["can_edit"] is False and listing["has_pin"] is False, "without a router PIN only this computer edits"
    assert "sk-local-123456" not in json.dumps(listing)
    assert far.post(f"/api/router/providers/{pid}/accounts", json={"api_key": "sk-evil-000000"}).status_code == 403

    assert local.post("/api/router/pin", json={"pin": "4321"}).json()["has_pin"] is True
    assert far.post(f"/api/router/providers/{pid}/accounts", json={"api_key": "sk-evil-000000"},
                    headers={"X-Router-Pin": "0000"}).status_code == 403
    ok = far.post(f"/api/router/providers/{pid}/accounts", json={"api_key": "sk-mine-999999"}, headers={"X-Router-Pin": "4321"})
    assert ok.status_code == 200 and ok.json()["models"]["ok"] is True
    assert local.get("/api/router/providers").json()["can_edit"] is True, "this computer never needs the PIN"
    assert local.post("/api/router/pin", json={"pin": ""}).json()["has_pin"] is False
    assert far.get("/api/router/usage?period=7d&group=model").status_code == 200
    assert far.get("/api/router/usage?period=nope").status_code == 400
    assert get_store().meta("pin_hash", "") == "" and "4321" not in get_store().path.read_text()


def test_env_endpoints_move_to_the_page_once():
    env = {"API_BASE_URL": "https://main.example/v1", "API_KEY": "sk-main-key-1",
           "BANSOS_API_BASE_URL": "https://bansos.example/v1", "BANSOS_API_KEY": "sk-bansos-1", "BANSOS_MODEL": "free-1"}
    added = get_store().import_env(env)
    assert [(p.name, p.prefix, p.default) for p in added] == [("Default", "", True), ("Bansos", "bansos/", False)]
    assert added[1].models == ["free-1"]
    assert get_store().route("gpt-anything").id == added[0].id, "the default provider serves unprefixed ids"
    assert get_store().route("bansos/free-1").id == added[1].id
    assert get_store().import_env(env) == [], "only once"
    assert get_store().import_env(env, force=True) == [], "an endpoint already there is skipped"


def test_only_one_default_and_the_old_one_keeps_its_models_reachable():
    a = get_store().add_provider({"name": "First", "base_url": "https://a.example/v1", "default": True, "api_keys": ["k-aaaaaaaa"]})
    b = get_store().add_provider({"name": "Second", "base_url": "https://b.example/v1", "default": True, "api_keys": ["k-bbbbbbbb"]})
    first = get_store().get(a.id)
    assert b.default and not first.default and first.prefix == "first/"
    assert get_store().route("whatever").id == b.id


def test_new_provider_models_reach_the_registry_and_leave_with_it(monkeypatch):
    from web.server import app, get_orchestrator

    _no_fetch(monkeypatch, models=("m1", "m2"))
    local = TestClient(app, client=("127.0.0.1", 5000))
    pid = local.post("/api/router/providers", json={"name": "Reg", "base_url": "https://r.example/v1", "prefix": "rg/",
                                                     "api_keys": ["k-regggggg"]}).json()["provider"]["id"]
    registry = get_orchestrator().registry
    assert registry.get("rg/m1") is not None and registry.get("rg/m2") is not None
    _no_fetch(monkeypatch, models=("m1",))
    local.post(f"/api/router/providers/{pid}/refresh")
    assert registry.get("rg/m2") is None, "a model the provider stopped listing is dropped"
    groups = local.get("/api/router/models").json()["groups"]
    assert any(g["provider"] == pid and g["models"] == ["rg/m1"] for g in groups)
    assert local.post("/api/router/default-model", json={"model": "rg/m1"}).status_code == 200
    assert local.get("/api/router/models").json()["default_model"] == "rg/m1"
    local.delete(f"/api/router/providers/{pid}")
    assert registry.get("rg/m1") is None


def test_no_key_anywhere_points_to_the_router_page(monkeypatch):
    from brain.model.connection.api_client import APIClient

    client = APIClient("https://main.example/v1", "")
    with pytest.raises(ModelError, match="/router"):
        asyncio.run(client.chat_completion("gpt-x", [{"role": "user", "content": "hi"}]))


def test_router_page_is_served():
    from web.server import app

    r = TestClient(app).get("/router?embed=1")
    assert r.status_code == 200 and "Router model" in r.text and "/static/router/router.js" in r.text
    # Only the chat page on this server may show it inside itself.
    assert "frame-ancestors 'self'" in r.headers["content-security-policy"]
    shell = TestClient(app).get("/router")
    assert shell.status_code == 200 and "/static/js/app.js" in shell.text


async def test_client_follows_provider_edits_on_the_router_page():
    """Changing auth mode or kind on the page must change the headers sent, without a restart."""
    p = _provider()
    account = p.accounts[0]
    first = D._client(get_store().get(p.id), account)
    assert first.headers["authorization"] == "Bearer key-aaaa-1111"
    assert D._client(get_store().get(p.id), account) is first        # unchanged: reused

    get_store().update_provider(p.id, {"auth": "x-api-key"})
    second = D._client(get_store().get(p.id), account)
    assert second is not first
    assert "authorization" not in second.headers and second.headers["x-api-key"] == "key-aaaa-1111"
    assert not first.is_closed        # a reply may still be streaming on it; closed at shutdown
    await D.close()
    assert first.is_closed and second.is_closed


def test_usage_recent_lists_newest_first(tmp_path):
    log = U.UsageLog(tmp_path / "u.db")
    import time

    now = time.time()                                   # old rows would be pruned by the keep window
    log.record(provider="p1", model="a", usage={"prompt_tokens": 3, "completion_tokens": 2}, ts=now - 20)
    log.record(provider="p2", model="b", usage=None, ok=False, error="429", ts=now - 10)
    rows = log.recent(10)
    assert [r["model"] for r in rows] == ["b", "a"]
    assert rows[0]["ok"] == 0 and rows[0]["error"] == "429"
    assert rows[1]["total"] == 5
    assert len(log.recent(1)) == 1
