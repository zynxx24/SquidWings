"""Speed and memory guards: the slow intent fallback rests instead of costing every message its
timeout, and heavy libraries load only when the work that needs them runs."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from brain.classifier import llm_classifier
from brain.classifier.llm_classifier import LLMIntentClassifier

ROOT = Path(__file__).resolve().parents[1]


class SlowClient:
    """A provider that answers after ``delay`` seconds, or with ``reply`` at once."""

    def __init__(self, delay: float = 0.0, reply: str = '{"task_type": "code", "confidence": 0.9}') -> None:
        self.delay = delay
        self.reply = reply
        self.calls = 0

    async def chat_completion(self, **_: Any) -> dict[str, Any]:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return {"choices": [{"message": {"content": self.reply}}]}


async def test_a_failing_fallback_rests_after_two_tries(monkeypatch: pytest.MonkeyPatch) -> None:
    client = SlowClient(delay=1.0)
    fallback = LLMIntentClassifier(client, model="cheap/model", timeout=0.02)
    assert await fallback.classify("tolong buatkan api") is None
    assert not fallback.resting(), "one slow answer is not enough to give up"
    assert await fallback.classify("tolong buatkan api") is None
    assert fallback.resting()
    assert await fallback.classify("tolong buatkan api") is None
    assert client.calls == 2, "while resting no message waits for the provider"

    monkeypatch.setattr(llm_classifier.time, "monotonic", lambda: 10**9)   # the rest is over
    client.delay = 0.0
    result = await fallback.classify("tolong buatkan api")
    assert result is not None and result.task_type.value == "code" and client.calls == 3


async def test_a_success_clears_the_failure_count() -> None:
    client = SlowClient(delay=1.0)
    fallback = LLMIntentClassifier(client, model="cheap/model", timeout=0.02)
    assert await fallback.classify("satu") is None
    client.delay = 0.0
    assert await fallback.classify("dua") is not None
    client.delay = 1.0
    assert await fallback.classify("tiga") is None
    assert not fallback.resting(), "failures must be in a row to count"


def test_server_start_leaves_heavy_libraries_unloaded() -> None:
    # Add-ons are off by default; the trading add-on needs numpy and loads it when switched on.
    env = {**os.environ, "ADDON_TRADING": "0", "ADDON_STUDIO": "0", "ADDON_IDE": "0"}
    code = "import sys, web.server; print(','.join(m for m in ('numpy', 'bs4', 'lxml', 'markdownify') if m in sys.modules))"
    loaded = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120, check=True)
    assert loaded.stdout.strip().splitlines()[-1:] in ([], [""]), f"loaded at start: {loaded.stdout.strip()}"


def test_lazy_libraries_still_work_when_used() -> None:
    from brain.utils import local_ocr
    from tools.web_search.web_reader import extract_page

    page = extract_page("<html><head><title>Halo</title></head><body><p>Isi halaman.</p></body></html>", "https://contoh.test")
    assert page.title == "Halo"
    assert local_ocr.np.asarray([1, 2]).tolist() == [1, 2]
