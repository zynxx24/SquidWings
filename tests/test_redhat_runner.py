"""The redhat attack runner judges a login it really found, not one it guessed: a static site with no login (404,
405) or a firewall that blocks the burst (403 with a WAF mark, 429) is not a missing rate limit."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

RUNNER = Path(__file__).resolve().parents[1] / "skills" / "builtin" / "redhat" / "scripts" / "attack_runner.py"


@pytest.fixture(scope="module")
def runner() -> ModuleType:
    spec = importlib.util.spec_from_file_location("redhat_attack_runner", RUNNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module   # dataclasses look their module up while the file runs
    spec.loader.exec_module(module)
    return module


def findings(runner: ModuleType, monkeypatch: pytest.MonkeyPatch, status: int, headers: dict[str, str],
             body: Any = None) -> list[str]:
    """Every POST answers the same way, in the same time (the runner's timing rule then has nothing to see)."""
    def fake_http(method: str, url: str, **kwargs: Any) -> Any:
        text = body(kwargs.get("data")) if body else b"no"
        return runner.Resp(status, headers, text, 0.1, url)

    monkeypatch.setattr(runner, "http", fake_http)
    ctx = runner.Context(target="https://site.invalid", source=None, endpoints=["/api/auth/login"], auth_a=None,
                         auth_b=None)
    return [f.cls for test in (runner.test_rate_limit, runner.test_brute_force_oracle) for f in test(ctx)]


@pytest.mark.parametrize(("status", "headers"), [(405, {}), (404, {}), (403, {"x-vercel-mitigated": "challenge"}),
                                                 (429, {})])
def test_no_login_or_a_firewall_is_not_a_finding(runner: ModuleType, monkeypatch: pytest.MonkeyPatch, status: int,
                                                 headers: dict[str, str]) -> None:
    # The body differs per request, as a firewall's challenge page does: still no user-enumeration lead.
    assert findings(runner, monkeypatch, status, headers, body=lambda data: str(data).encode()) == []


def test_a_login_that_takes_every_guess_is_still_reported(runner: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    assert findings(runner, monkeypatch, 401, {}) == ["rate_limit"]
