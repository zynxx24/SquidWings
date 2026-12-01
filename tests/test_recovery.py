"""Self-recovery: the catalog (500+ cases), the matcher, the safe automatic actions and where they are wired in."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from brain.agent.agent_loop import AgentLoop
from brain.harness import recovery
from brain.harness.recovery import engine
from brain.utils.exceptions import ToolError


@pytest.fixture(autouse=True)
def _fast(monkeypatch):
    """No real pauses in tests."""
    async def _no_sleep(_s: float) -> None:
        return None

    monkeypatch.setattr(engine.asyncio, "sleep", _no_sleep)
    monkeypatch.setattr("brain.agent.team_outputs.asyncio.sleep", _no_sleep)


# ── The catalog ────────────────────────────────────────────────────────────────
def test_catalog_has_at_least_500_cases_over_every_domain():
    cases = recovery.catalog()
    assert len(cases) >= 500
    domains = {c.domain for c in cases}
    assert {"model", "network", "filesystem", "python", "packages", "git", "media", "database",
            "telegram", "harness", "system", "webdev", "laravel", "container"} <= domains


@pytest.mark.parametrize("case", engine.catalog(), ids=lambda c: c.id)
def test_every_example_is_recognised_as_its_own_case(case):
    got = recovery.diagnose(case.example)
    assert got is not None and got.case.id == case.id, f"{case.id} -> {got.case.id if got else None}"


def test_every_case_has_a_known_action_and_plain_indonesian_fix():
    for case in recovery.catalog():
        assert case.action in recovery.ACTIONS
        assert len(case.fix) >= 15, case.id
        assert "—" not in case.fix, case.id           # no em dashes in user-facing text


def test_automatic_fix_texts_do_not_claim_what_the_harness_did():
    """What happened is written by the code (it differs for shell commands), never baked into the text."""
    for case in recovery.catalog():
        if case.action in engine.AUTOMATIC:
            assert "diulang otomatis" not in case.fix.lower(), case.id


def test_selftest_is_clean():
    result = engine.selftest()
    assert result.wrong == [] and result.ok == len(recovery.catalog())


def test_unknown_text_is_not_diagnosed():
    assert recovery.diagnose("semua berjalan lancar, 12 file ditulis") is None


def test_more_specific_case_wins_over_the_general_one():
    assert recovery.diagnose("ModuleNotFoundError: No module named 'cv2'").case.id == "python.cv2-missing"
    assert recovery.diagnose("ModuleNotFoundError: No module named 'httpx'").case.id == "python.module-missing"


def test_exception_objects_and_retry_after_are_read():
    class RateLimitedError(Exception):
        status_code = 429

    diag = recovery.diagnose(RateLimitedError("Too many requests, retry after 7 seconds"))
    assert diag is not None and diag.case.action == "wait" and diag.retry_after == 7.0
    capped = recovery.diagnose("429 Too Many Requests for url: https://x.com retry-after: 4000")
    assert capped is not None and capped.retry_after == engine.MAX_WAIT_S


def test_long_output_is_scanned_at_both_ends():
    head = "npm ERR! code E404 npm ERR! 404 Not Found - GET https://registry.npmjs.org/x - Not found\n"
    middle = "progress line\n" * 5000
    assert recovery.diagnose(head + middle).case.id == "packages.npm-404"
    assert recovery.diagnose(middle + "sqlite3.OperationalError: database is locked").case.id == "database.sqlite-locked"


# ── The note the agent reads ──────────────────────────────────────────────────
def test_note_says_what_really_happened():
    shell = recovery.diagnose("ConnectionResetError: [Errno 104] Connection reset by peer")
    assert "tidak mengulangnya sendiri" in recovery.note_for_agent(shell)
    shell.tries = 2
    assert "sudah mengulang 2 kali" in recovery.note_for_agent(shell)
    ask = recovery.diagnose("OSError: [Errno 28] No space left on device")
    assert ask.case.action == "ask" and "pengguna" in recovery.note_for_agent(ask)


# ── The automatic actions ──────────────────────────────────────────────────────
def _runner(results: list[dict[str, Any]]):
    calls = {"n": 0}

    async def run() -> dict[str, Any]:
        calls["n"] += 1
        return results.pop(0)
    return run, calls


def _ok() -> dict[str, Any]:
    return {"success": True, "result": {"ok": True}}


def _fail(text: str) -> dict[str, Any]:
    return {"success": False, "error": text}


def test_read_only_call_is_retried_and_recovers():
    run, calls = _runner([_ok()])
    result, diag = asyncio.run(recovery.recover_tool_call(
        "web_read", {"url": "https://x.com"}, "httpx.ReadTimeout: The read operation timed out", run, read_only=True))
    assert result is not None and result["success"] and calls["n"] == 1
    assert "pulih otomatis" in result["recovered"] and diag.case.id == "network.read-timeout"
    assert recovery.journal()[-1]["outcome"] == "recovered after 1"


def test_retry_stops_after_two_tries():
    error = "httpx.ReadTimeout: The read operation timed out"
    run, calls = _runner([_fail(error), _fail(error)])
    result, diag = asyncio.run(recovery.recover_tool_call("web_read", {}, error, run, read_only=True))
    assert result is None and calls["n"] == engine.MAX_AUTO_TRIES and diag.tries == engine.MAX_AUTO_TRIES


def test_shell_commands_are_never_rerun():
    run, calls = _runner([_ok()])
    result, diag = asyncio.run(recovery.recover_tool_call(
        "execute_command", {"command": "curl https://x.com"}, "curl: (28) Operation timed out after 30001 ms", run,
        read_only=False))
    assert result is None and calls["n"] == 0 and diag.case.id == "network.curl-timeout"


def test_a_changing_tool_is_rerun_only_when_nothing_can_have_happened():
    run, calls = _runner([_ok()])
    result, _ = asyncio.run(recovery.recover_tool_call(
        "share_file", {}, "Connection reset by peer", run, read_only=False))
    assert result is None and calls["n"] == 0            # reset: the upload may have landed
    run, calls = _runner([_ok()])
    result, _ = asyncio.run(recovery.recover_tool_call(
        "share_file", {}, "ConnectionRefusedError: [Errno 111] Connection refused", run, read_only=False))
    assert result is not None and calls["n"] == 1        # refused: nothing was sent


def test_missing_parent_folder_is_made_inside_the_workspace_only(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    run, calls = _runner([_ok()])
    result, _ = asyncio.run(recovery.recover_tool_call(
        "save_report", {"path": "out/deep/r.md"}, "cannot create 'out/deep/r.md': No such file or directory (write)",
        run, read_only=False, workspace=str(workspace)))
    assert result is not None and (workspace / "out" / "deep").is_dir()

    outside = tmp_path / "elsewhere" / "x"
    run, calls = _runner([_ok()])
    result, _ = asyncio.run(recovery.recover_tool_call(
        "save_report", {"path": str(outside / "r.md")}, "cannot create 'r.md': No such file or directory (write)",
        run, read_only=False, workspace=str(workspace)))
    assert result is None and calls["n"] == 0 and not outside.exists()


def test_the_worker_is_restarted(monkeypatch):
    stopped = []
    monkeypatch.setattr("brain.utils.rust_worker.stop", lambda: stopped.append(1))
    run, _ = _runner([_ok()])
    result, _ = asyncio.run(recovery.recover_tool_call("file_search", {}, "worker Rust berhenti", run, read_only=True))
    assert result is not None and stopped == [1]


def test_a_different_error_after_the_retry_is_the_one_reported():
    run, _ = _runner([_fail("PermissionError: [Errno 13] Permission denied: '/x'")])
    result, diag = asyncio.run(recovery.recover_tool_call(
        "read_file", {}, "OSError: [Errno 16] Device or resource busy", run, read_only=True))
    assert result is None and diag.case.id == "filesystem.permission"


def test_stats_count_cases_and_domains():
    stats = recovery.stats()
    assert stats["cases"] == len(recovery.catalog()) and sum(stats["domains"].values()) == stats["cases"]
    assert 0 < stats["automatic"] < stats["cases"]


# ── Wired into the agent loop ──────────────────────────────────────────────────
class _Registry:
    def __init__(self, outcomes: list[Any]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def resolve_name(self, name: str) -> str:
        return name

    async def execute(self, name: str, arguments: dict[str, Any]) -> Any:
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _loop(outcomes: list[Any]) -> tuple[AgentLoop, _Registry]:
    registry = _Registry(outcomes)
    return AgentLoop(object(), registry), registry  # type: ignore[arg-type]


def test_agent_loop_recovers_a_read_only_tool():
    loop, registry = _loop([ToolError("httpx.ConnectTimeout: timed out while connecting"), {"text": "isi"}])
    out = asyncio.run(loop._execute_tool_call({"name": "web_read", "arguments": {"url": "https://x.com"}}))
    assert out["success"] and registry.calls == 2 and "pulih" in out["recovered"]
    assert "pulih otomatis" in loop._serialize_tool_result(out)


def test_agent_loop_attaches_the_fix_when_it_cannot_recover():
    loop, registry = _loop([ToolError("ModuleNotFoundError: No module named 'cv2'")])
    out = asyncio.run(loop._execute_tool_call({"name": "run_python", "arguments": {"code": "import cv2"}}))
    assert not out["success"] and registry.calls == 1
    text = loop._serialize_tool_result(out)
    assert "[pulih:python.cv2-missing]" in text and "opencv-python-headless" in text


def test_agent_loop_reads_soft_failures_and_stdout():
    payload = {"ok": False, "stderr": "", "stdout": "E   AssertionError: expected 3 items", "exit_code": 1}
    loop, registry = _loop([payload])
    out = asyncio.run(loop._execute_tool_call({"name": "run_tests", "arguments": {}}))
    assert out["recovery"].startswith("[pulih:python.assertion]") and registry.calls == 1


def test_agent_loop_leaves_successes_alone():
    loop, registry = _loop([{"ok": True}])
    out = asyncio.run(loop._execute_tool_call({"name": "read_file", "arguments": {"path": "a"}}))
    assert out["success"] and "recovery" not in out and "recovered" not in out


# ── Model errors and Telegram ─────────────────────────────────────────────────
def test_model_error_message_carries_the_exact_fix():
    from brain.harness.model_errors import explain

    text = explain(Exception("Unsupported parameter: 'max_tokens' is not supported with this model. "
                             "Use 'max_completion_tokens' instead."), "prov/m")
    assert "Langkah:" in text and "parameter" in text and "tidak diganti otomatis" in text


def test_telegram_refusal_names_the_fix():
    from brain.agent.team_outputs import _refusal

    assert "/start" in str(_refusal("pesan", 400, "Bad Request: chat not found"))
    assert "@BotFather" in str(_refusal("sendMessage", 401, "Unauthorized"))
    assert str(_refusal("pesan", 400, "Bad Request: something new")).endswith("something new")


def test_telegram_message_is_sent_again_when_it_never_left(monkeypatch):
    import httpx

    from brain.agent import team_outputs

    class _Client:
        def __init__(self) -> None:
            self.posts = 0

        async def post(self, url: str, json: dict[str, Any]) -> httpx.Response:
            self.posts += 1
            if self.posts == 1:
                raise httpx.ConnectError("refused")
            return httpx.Response(200, json={"ok": True, "result": {}})

    client = _Client()
    asyncio.run(team_outputs._post_message(client, "https://api/x", "1", "halo"))  # type: ignore[arg-type]
    assert client.posts == 2
