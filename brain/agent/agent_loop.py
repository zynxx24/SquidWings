"""
brain.agent.agent_loop — Core agent loop for multi-turn tool calling.

Handles the iterative cycle of:
1. Send messages → API
2. Parse response
3. If tool_calls → execute tools → append results → loop
4. If no tool_calls → return final response

Includes safety guards: max iteration limit and convergence detection.

Usage:
    loop = AgentLoop(api_client, tool_registry, max_iterations=10)
    result = await loop.run(model, messages, temperature, max_tokens)
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from brain.config.constants import (
    MAX_THINKING_ONLY_ITERATIONS,
    MAX_TOOL_CALL_ITERATIONS,
)
from brain.harness import Harness
from brain.harness.advisor import ask_advisor
from brain.harness.guards import (
    LoopGuard,
    arguments_problem,
    bare_value_arguments,
    clip_text,
    compact_messages,
    normalize_arguments,
    repair_json_arguments,
    tool_failed,
)
from brain.harness.references import HOW_TO_FIX, Gate
from brain.harness.tiers import rounds_override, turn_token_budget
from brain.harness.verifier import verify_turn
from brain.model.connection.api_client import APIClient
from brain.model.connection.response_handler import ParsedResponse, ResponseHandler
from brain.model.stream.stream_handler import StreamAggregator
from brain.security import policy_engine
from brain.utils import rust_core
from brain.utils.exceptions import ReasoningBudgetError, ToolError
from brain.utils.logger import get_logger
from tools.registry.tool_registry import WORKSPACE_TOOLS, ToolRegistry, is_read_only

logger = get_logger(__name__)

# Pictures attached after one round of tool calls, for a model that takes images.
MAX_SEEN_PICTURES = 6
SEEN_PICTURES_NOTE = "[Gambar yang baru kamu periksa dengan tool, untuk dilihat langsung. Bukan pesan baru dari pengguna.]"


def _seen_pictures(message: dict[str, Any]) -> bool:
    """The message that hands a tool's pictures to the model (see ``_see``)."""
    content = message.get("content")
    return (message.get("role") == "user" and isinstance(content, list) and bool(content)
            and isinstance(content[0], dict) and content[0].get("text") == SEEN_PICTURES_NOTE)

# Web pages are the evidence for the answer: a small model needs them whole too.
_RESULT_FLOOR = {"web_research": 120_000, "web_read": 60_000}
_TOOL_PROGRESS_STEP = 1_500
# The file or command in tool arguments that are still being written.
_PARTIAL_TARGET_RE = re.compile(r'"(?:path|file_path|dir_path|command|query|url|name)"\s*:\s*"((?:[^"\\]|\\.)*)"?')
REASONING_RETRIES = 2
MAX_REASONING_TOKENS = 65_536
MAX_LOCKOUT_WAIT_SECONDS = 30.0
# Replies in a row whose tool call could not be read (no name) before the model must answer without tools.
MAX_UNREADABLE_CALLS = 3
# Times an answer with a wrong or unproven source goes back to the model.
MAX_REFERENCE_ROUNDS = 2


@dataclass
class LoopResult:
    """Result from a complete agent loop execution.

    Attributes:
        content: The final text response.
        thinking: Accumulated thinking text.
        tool_calls_history: All tool calls that were executed.
        iterations: Number of loop iterations taken.
        total_prompt_tokens: Cumulative prompt tokens across all iterations.
        total_completion_tokens: Cumulative completion tokens.
        finish_reason: Final finish reason from the last API call.
        model: Model ID used.
        content_parts: Raw content parts (for streaming reconstruction).
        parsed_response: The final ParsedResponse from the last iteration.
        notes: Honest caveats to append to the answer (e.g. unverified work).
    """
    content: str = ""
    thinking: str = ""
    tool_calls_history: list[dict[str, Any]] = field(default_factory=list)
    iterations: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    finish_reason: str = ""
    model: str = ""
    content_parts: list[str] = field(default_factory=list)
    parsed_response: ParsedResponse | None = None
    notes: str = ""
    # Files handed to the user with share_file, as Markdown to put under the answer.
    shared: list[str] = field(default_factory=list)

    @property
    def total_tokens(self) -> int:
        """Total tokens used across all iterations."""
        return self.total_prompt_tokens + self.total_completion_tokens

    @property
    def had_tool_calls(self) -> bool:
        """Whether any tool calls were executed."""
        return len(self.tool_calls_history) > 0


def open_points(issues: list[str], gate: Gate | None) -> str:
    """What the user must know about an answer that goes out with open points."""
    parts = []
    if issues:
        parts.append("\n\n> **Belum terverifikasi:**\n" + "\n".join(f"- {issue}" for issue in issues))
    if gate and gate.notes:
        parts.append("\n\n> **Catatan referensi:**\n" + "\n".join(f"- {note}" for note in gate.notes))
    return "".join(parts)


class AgentLoop:
    """Core agent loop handling multi-turn tool calling.

    Executes the iterative process of calling the model, checking for
    tool calls, executing tools, appending results, and re-calling
    the model until a final response is produced or the max iteration
    limit is reached.

    Safety features:
    - Max iteration guard (prevents infinite loops)
    - Convergence detection (stops if no new tool calls after a tool round)
    - Per-tool error handling (tool failures don't crash the loop)
    - Empty content detection for thinking-only responses (DeepSeek pattern)
    """

    def __init__(
        self,
        api_client: APIClient,
        tool_registry: ToolRegistry | None = None,
        max_iterations: int = MAX_TOOL_CALL_ITERATIONS,
        harness: Harness | None = None,
        sees_images: Callable[[str], bool] | None = None,
    ) -> None:
        """Initialize the agent loop.

        Args:
            api_client: API client for model calls.
            tool_registry: Registry of available tools.
            max_iterations: Maximum tool-call iterations (safety guard).
            harness: Supervision for this run. Without one the loop offers no
                tools, which is what truncation continuations want.
            sees_images: Whether a model id takes images. Pictures a tool hands
                over (``_see``, e.g. image_look) are attached only for such a model.
        """
        self._sees_images = sees_images
        self._api_client = api_client
        self._tool_registry = tool_registry or ToolRegistry()
        self._max_iterations = max_iterations
        self._harness = harness
        self._history: list[dict[str, Any]] = []

    async def run(
        self,
        model_id: str,
        messages: list[dict[str, Any]],
        temperature: float = 0.5,
        max_tokens: int = 8192,
        stream: bool = True,
        on_content_chunk: Callable[[str], None] | None = None,
        on_thinking_chunk: Callable[[str], None] | None = None,
    ) -> LoopResult:
        """Run the full agent loop.

        Args:
            model_id: Model ID to call.
            messages: Initial message list.
            temperature: Sampling temperature.
            max_tokens: Max output tokens.
            stream: Whether to stream responses.
            on_content_chunk: Callback for streaming content chunks.
            on_thinking_chunk: Callback for streaming thinking chunks.

        Returns:
            LoopResult with the final response and execution metadata.
        """
        result = LoopResult(model=model_id)
        current_messages = list(messages)
        self._start_turn(current_messages)
        iteration = 0
        # A reasoning model often emits thinking before it has read anything.
        # Forcing a final answer on the first thinking-only turn makes it
        # invent file contents it never opened, so track the streak instead.
        thinking_only_streak = 0
        empty_streak = 0  # consecutive fully-empty responses (no content, no thinking, no tool calls)

        harness = self._harness
        max_iterations = harness.scaffold.max_iterations if harness else (rounds_override() or self._max_iterations)
        iteration_limit = max_iterations + MAX_THINKING_ONLY_ITERATIONS
        guard = LoopGuard(harness.scaffold.stuck_after) if harness else None
        verify_rounds_left = harness.scaffold.verify_rounds if harness else 0
        # An invented source costs the user more than a round does, so a strong model gets its second try too.
        reference_rounds_left = MAX_REFERENCE_ROUNDS
        self._history = result.tool_calls_history
        advisor_calls_left = harness.scaffold.advisor_calls if harness else 0
        force_final = False
        # One second chance after a failed call that followed real tool work: no stream, no tools,
        # just "write the answer from what you found". A stream that stalls once rarely stalls twice.
        recovery_tried = False
        warned = False
        idle_warned = False
        unreadable_streak = 0

        while iteration < iteration_limit:
            iteration += 1
            result.iterations = iteration

            # A team member that only reads spends its whole budget mapping the problem. Past a third
            # of it with nothing written, ask for the first file now.
            if harness and harness.limits and not idle_warned and not warned and not force_final and iteration > 1:
                used = harness.limits.used(result.total_tokens, iteration - 1, max_iterations)
                if used >= harness.limits.idle_at and not self._wrote_anything(result):
                    idle_warned = True
                    harness.stats.nudges += 1
                    current_messages.append({
                        "role": "user",
                        "content": (
                            f"Sudah {round(used * 100)}% anggaranmu terpakai dan belum ada satu file pun yang kamu tulis. "
                            "Cukup membaca. Tulis file pertamamu sekarang dari yang sudah kamu tahu, lalu perbaiki "
                            "sambil jalan."
                        ),
                    })

            # A shared budget (a team member) used to end without warning, after the tools were
            # gone, so an agent still reading never wrote its file. Say so while there is room.
            if (
                harness and harness.limits and not warned and not force_final and iteration > 1
                and harness.limits.used(result.total_tokens, iteration - 1, max_iterations) >= harness.limits.warn_at
            ):
                warned = True
                harness.stats.nudges += 1
                left = max(1, max_iterations - iteration + 1)
                current_messages.append({
                    "role": "user",
                    "content": (
                        f"Anggaranmu tinggal sedikit (sekitar {left} langkah). Berhenti membaca dan riset. "
                        "Tulis sekarang file atau hasil yang menjadi tugasmu, walau belum sempurna, lalu pakai "
                        "sisa langkah untuk memeriksa dan merapikannya."
                    ),
                })

            budget = turn_token_budget()
            if budget and not force_final and result.total_tokens >= budget:
                force_final = True
                verify_rounds_left = 0
                if harness:
                    harness.emit(type="status", note=True, text="Anggaran token giliran ini habis, menulis hasilnya")
                current_messages.append({
                    "role": "user",
                    "content": (
                        f"Anggaran token untuk giliran ini ({budget:,} token) sudah habis. Jangan panggil tool lagi. "
                        "Tulis sekarang apa yang sudah selesai, apa yang belum, dan langkah berikutnya. "
                        "Pengguna bisa bilang 'lanjut' untuk meneruskan."
                    ),
                })

            if harness and harness.limits and not force_final and harness.limits.exceeded(result.total_tokens):
                force_final = True
                verify_rounds_left = 0
                harness.stats.out_of_budget = True
                harness.emit(type="status", note=True, text="Batas agent ini tercapai, menulis hasilnya")
                current_messages.append({
                    "role": "user",
                    "content": (
                        "Batas waktu dan token untuk tugasmu sudah habis. Jangan panggil tool lagi. "
                        "Tulis hasilmu sekarang: apa yang ditemukan atau selesai, dan apa yang belum."
                    ),
                })

            # Out of budget: without this the run ends on a tool call and the
            # user gets nothing, however much useful work was already done.
            offered_tools = harness.tools if harness and not force_final else None
            if harness and offered_tools and iteration >= iteration_limit:
                offered_tools = None
                current_messages.append({
                    "role": "user",
                    "content": (
                        "Batas langkah tercapai. Jangan panggil tool lagi. Tulis jawaban akhir: "
                        "apa yang sudah selesai, apa yang belum, dan langkah berikutnya."
                    ),
                })
            if harness:
                dropped = compact_messages(current_messages, harness.scaffold.context_chars)
                harness.stats.compactions += dropped

            logger.debug(
                f"[agent_loop] Iteration {iteration}/{iteration_limit}, "
                f"messages={len(current_messages)}"
            )

            # Call the model
            try:
                parsed = await self._call_with_budget(
                    model_id=model_id,
                    messages=current_messages,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    stream=stream,
                    on_content_chunk=on_content_chunk,
                    on_thinking_chunk=on_thinking_chunk,
                    result=result,
                    tools=offered_tools,
                )
            except Exception as exc:
                # Before any tool ran, the fallback chain can simply start over.
                # After that it would repeat writes and commands, so finish here.
                if not harness or not result.tool_calls_history:
                    raise
                target = self._escalate(harness, model_id, result)
                if target != model_id:
                    model_id = target
                    continue
                if not recovery_tried:
                    recovery_tried = True
                    force_final = True
                    stream = False
                    logger.warning(f"[agent_loop] Model failed after tool work, asking once more for the answer: {exc}")
                    if harness.recovery_model and harness.recovery_model != model_id:
                        model_id = harness.recovery_model
                        result.model = model_id
                        harness.emit(type="status", note=True, text=f"Model tadi tidak tersedia, jawaban ditulis {model_id}")
                    else:
                        harness.emit(type="status", note=True, text="Koneksi model terputus, menulis ulang jawabannya")
                    if harness.on_reset:
                        harness.on_reset()   # half a sentence from the broken stream must not stay on screen
                    # A picture the provider refuses would fail the retry the same way; the answer comes from text.
                    current_messages = [m for m in current_messages if not _seen_pictures(m)]
                    current_messages.append({
                        "role": "user",
                        "content": (
                            "Panggilan sebelumnya terputus. Jangan panggil tool lagi. Tulis jawaban akhir sekarang "
                            "dari hasil tool di atas: apa yang selesai, apa hasilnya, dan apa yang belum."
                        ),
                    })
                    continue
                logger.warning(f"[agent_loop] Model failed after tool work: {exc}")
                problem = f"Model gagal sebelum menulis ringkasan: {str(exc)[:200]}"
                harness.stats.unresolved = [problem]
                result.notes = f"\n\n> **Belum selesai:** {problem}"
                result.finish_reason = "error"
                return result

            # Accumulate token counts
            result.total_prompt_tokens += parsed.prompt_tokens
            result.total_completion_tokens += parsed.completion_tokens
            result.finish_reason = parsed.finish_reason
            result.parsed_response = parsed
            if recovery_tried and not stream and parsed.content and on_content_chunk:
                on_content_chunk(parsed.content)   # the recovery call does not stream, so show it whole

            # Many cheap models write tool calls as text instead of using the
            # API field. Treat them as real calls and take the text back.
            if (
                harness
                and (offered_tools or (harness.text_tools and not force_final))
                and not parsed.has_tool_calls
                and parsed.content
            ):
                # rust/core/src/toolcall.rs reads the formats of DeepSeek, Qwen, Hermes, Mistral, Llama, GLM,
                # Kimi and Gemma; a bare JSON object or Python-style call counts only for an offered tool.
                known = [str((t.get("function") or {}).get("name") or "") for t in harness.tools]
                extracted, remaining = rust_core.core().toolcall.extract(parsed.content, known)
                if extracted:
                    parsed.tool_calls = [
                        {"id": c["id"], "name": c["name"], "arguments": c["arguments"]} for c in extracted
                    ]
                    parsed.content = remaining
                    if harness.tools:
                        harness.stats.repairs += 1
                    if harness.on_reset:
                        harness.on_reset()

            # A call without a name cannot run, and kept in the history the model copies it. Run the calls that
            # have one; with none, say what was missing. Markup with no readable call is never the answer.
            if harness:
                nameless = [c for c in parsed.tool_calls if not c.get("name")]
                parsed.tool_calls = [c for c in parsed.tool_calls if c.get("name")]
                stripped = None
                if not parsed.tool_calls and parsed.content:
                    stripped = rust_core.core().toolcall.unreadable(parsed.content)
                    if stripped is not None:
                        parsed.content = stripped
                        result.content_parts.clear()
                        if harness.on_reset:
                            harness.on_reset()
                        if stripped and on_content_chunk and (force_final or not offered_tools):
                            on_content_chunk(stripped)
                if parsed.tool_calls:
                    unreadable_streak = 0
                elif (nameless or stripped is not None) and not (force_final and parsed.content):
                    unreadable_streak += 1
                    harness.stats.nudges += 1
                    logger.warning(
                        f"[agent_loop] {model_id}: tool call without a name (streak={unreadable_streak}): "
                        f"{str(nameless)[:200]}"
                    )
                    if force_final or unreadable_streak > MAX_UNREADABLE_CALLS:
                        problem = "Model ini terus mengirim panggilan tool yang rusak (tanpa nama), jadi belum ada jawaban."
                        result.content = parsed.content
                        result.notes = f"\n\n> **Belum selesai:** {problem} Coba model lain."
                        result.finish_reason = "error"
                        harness.stats.unresolved = [problem]
                        return result
                    if parsed.content:
                        current_messages.append({"role": "assistant", "content": parsed.content})
                    current_messages.append({"role": "user", "content": self._unreadable_call_message(
                        harness, final=unreadable_streak >= MAX_UNREADABLE_CALLS)})
                    force_final = unreadable_streak >= MAX_UNREADABLE_CALLS
                    continue

            # Check for tool calls
            if parsed.has_tool_calls:
                logger.info(
                    f"[agent_loop] {len(parsed.tool_calls)} tool call(s) "
                    f"in iteration {iteration}"
                )

                # Append assistant message with tool calls
                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "content": parsed.content or None,
                }
                if parsed.tool_calls:
                    # ParsedResponse uses a flat internal representation. The
                    # model API requires the nested OpenAI-compatible format.
                    assistant_msg["tool_calls"] = [
                        {
                            "id": call.get("id", ""),
                            "type": "function",
                            "function": {
                                "name": call.get("name", ""),
                                "arguments": json.dumps(
                                    call.get("arguments", {}), ensure_ascii=False
                                ),
                            },
                        }
                        for call in parsed.tool_calls
                    ]
                current_messages.append(assistant_msg)

                # Execute the tool calls. Lookups in the same turn run together;
                # anything that changes state keeps the order the model chose.
                calls = parsed.tool_calls
                if harness and len(calls) > 1 and all(
                    is_read_only(self._tool_registry.resolve_name(c.get("name", ""))) for c in calls
                ):
                    outcomes = list(await asyncio.gather(*(self._run_tool(c, harness) for c in calls)))
                else:
                    outcomes = [await self._run_tool(c, harness) for c in calls]

                pictures: list[str] = []
                for tool_call, tool_result in zip(calls, outcomes, strict=True):
                    payload = tool_result.get("result")
                    if isinstance(payload, dict) and "_see" in payload:
                        # Never into the text: a data URL there would cost thousands of tokens.
                        pictures.extend(str(url) for url in payload.pop("_see") or [])
                    # share_file, and any tool that shared its own output (doc_create, sheet_create...).
                    if (
                        isinstance(payload, dict)
                        and payload.get("ok") and payload.get("markdown")
                        and (payload.get("shared") is True
                             or self._tool_registry.resolve_name(str(tool_result.get("tool_name") or "")) == "share_file")
                        and payload.get("markdown") not in result.shared
                    ):
                        result.shared.append(str(payload["markdown"]))
                    result.tool_calls_history.append({
                        "tool_call": tool_call,
                        "result": tool_result,
                        "iteration": iteration,
                    })

                    # Append tool result message
                    tool_call_id = tool_call.get("id", "")
                    current_messages.append({
                        "role": "tool",
                        "tool_call_id": tool_call_id,
                        "content": self._serialize_tool_result(tool_result),
                    })
                if pictures and self._sees_images is not None and self._sees_images(model_id):
                    current_messages.append({"role": "user", "content": [
                        {"type": "text", "text": SEEN_PICTURES_NOTE},
                        *({"type": "image_url", "image_url": {"url": url}} for url in pictures[:MAX_SEEN_PICTURES]),
                    ]})

                # Tool work is progress: reset the thinking-only streak.
                thinking_only_streak = 0

                if harness and guard:
                    # Separates text written before the tools from what follows.
                    if parsed.content and on_content_chunk:
                        on_content_chunk("\n\n")
                    nudges = [
                        nudge
                        for entry in result.tool_calls_history[-len(parsed.tool_calls):]
                        if (nudge := guard.observe(
                            entry["tool_call"].get("name", ""),
                            entry["tool_call"].get("arguments", {}),
                            tool_failed(entry["result"]),
                        ))
                    ]
                    if nudges:
                        harness.stats.nudges += 1
                        message = nudges[-1]
                        if guard.needs_help and advisor_calls_left > 0:
                            advisor_calls_left -= 1
                            advice = await self._consult(harness, result, message)
                            if advice:
                                message = f"{message}\n\nSaran dari reviewer senior:\n{advice}"
                        elif guard.needs_help:
                            model_id = self._escalate(harness, model_id, result)
                        guard.needs_help = False
                        current_messages.append({"role": "user", "content": message})
                    if guard.give_up:
                        force_final = True
                        current_messages.append({
                            "role": "user",
                            "content": (
                                "Hentikan tool call. Tulis jawaban akhir dari hasil yang sudah ada, "
                                "dan jujur tentang apa yang belum berhasil."
                            ),
                        })

                # Continue loop for model to process tool results
                continue

            # No tool calls — we have a final response
            # Accumulate content
            if parsed.content:
                if not result.content_parts:
                    result.content_parts.append(parsed.content)
                result.content = parsed.content

            if parsed.thinking:
                result.thinking = parsed.thinking

            # Handle reasoning-model pattern: thinking present but no content.
            # Do NOT force a final answer on the first occurrence — the model
            # has not read anything yet. Nudge it to keep working instead.
            if not parsed.content and parsed.thinking:
                thinking_only_streak += 1
                empty_streak = 0  # thinking is non-empty; reset the empty guard
                logger.info(
                    "[agent_loop] Thinking present but no content "
                    f"(streak={thinking_only_streak}) — asking model to continue"
                )
                current_messages.append({
                    "role": "assistant",
                    "content": f"<thinking>\n{parsed.thinking.strip()}\n</thinking>",
                })
                if thinking_only_streak >= MAX_THINKING_ONLY_ITERATIONS:
                    # Budget exhausted; record the finish reason and let the
                    # while-loop condition (iteration < iteration_limit) terminate
                    # the loop naturally so all allocated iterations are used.
                    logger.warning(
                        "[agent_loop] Thinking-only after "
                        f"{thinking_only_streak} nudge(s) — budget exhausted"
                    )
                    result.finish_reason = "thinking_only"
                if thinking_only_streak >= 2:
                    nudge = (
                        "Lanjutkan pekerjaan: panggil tool yang diperlukan, atau "
                        "tulis hasil bila sudah benar-benar selesai. Jangan "
                        "mengarang isi berkas yang belum kamu baca."
                    )
                else:
                    nudge = (
                        "Lanjutkan. Jika masih ada berkas yang belum kamu baca, "
                        "baca dulu. Jangan menyimpulkan sebelum membaca."
                    )
                current_messages.append({"role": "user", "content": nudge})
                continue

            # Guard: fully-empty response (no content, no thinking, no tool calls).
            # This can happen when the model returns a stop token with an empty
            # body.  Nudge once; on the second empty in a row raise so the
            # orchestrator can fall back to a different model.
            # NOTE: whitespace-only content (e.g. "\n\n") is treated as empty —
            # strip() before the check so those cases enter the nudge path here
            # rather than escaping to the orchestrator's EmptyResponseError
            # without retry.
            content_empty = not parsed.content or not parsed.content.strip()
            if content_empty and not parsed.thinking:
                empty_streak += 1
                logger.warning(
                    f"[agent_loop] Fully-empty response (streak={empty_streak})"
                )
                if empty_streak >= 2:
                    raise RuntimeError(
                        f"Model returned {empty_streak} consecutive empty responses"
                    )
                current_messages.append({
                    "role": "user",
                    "content": "Respons kosong. Lanjutkan dan berikan jawaban.",
                })
                continue

            empty_streak = 0  # reset on any non-empty turn

            # Gate the claimed result before the user relies on it.
            if harness:
                harness.emit(type="status", text="Memeriksa hasil")
                issues, passed = await verify_turn(
                    parsed.content or "",
                    result.tool_calls_history,
                    harness.workspace,
                    bool(harness.tools) or harness.text_tools,
                )
                sourced: list[str] = []
                # A cut-off answer has no reference list yet; the orchestrator checks it once it is whole.
                if harness.references and parsed.finish_reason != "length":
                    harness.emit(type="status", text="Memeriksa referensi")
                    sourced, confirmed = await self.check_references(harness, parsed.content or "", result)
                    issues, passed = [*issues, *sourced], [*passed, *confirmed]
                harness.stats.verified = passed
                harness.stats.unresolved = issues
                may_redo = verify_rounds_left > 0 or (bool(sourced) and reference_rounds_left > 0 and not force_final)
                if issues and may_redo and iteration < iteration_limit:
                    verify_rounds_left = max(0, verify_rounds_left - 1)
                    reference_rounds_left -= 1
                    harness.stats.verify_rounds += 1
                    logger.info(f"[agent_loop] Verification failed: {issues}")
                    harness.emit(type="status", note=True, text=f"Pemeriksaan menemukan {len(issues)} masalah, diperbaiki")
                    problem = "\n".join(f"- {issue}" for issue in issues)
                    feedback = (
                        "Pemeriksaan otomatis menemukan masalah pada hasilmu:\n"
                        f"{problem}\n\nPerbaiki, periksa lagi, lalu tulis ulang jawaban akhir."
                    )
                    if sourced:
                        feedback += f" {HOW_TO_FIX}"
                    if verify_rounds_left == 0:
                        if advisor_calls_left > 0:
                            advisor_calls_left -= 1
                            advice = await self._consult(harness, result, problem)
                            if advice:
                                feedback += f"\n\nSaran dari reviewer senior:\n{advice}"
                        else:
                            model_id = self._escalate(harness, model_id, result)
                    current_messages.append({"role": "assistant", "content": parsed.content})
                    current_messages.append({"role": "user", "content": feedback})
                    result.content_parts.clear()
                    if harness.on_reset:
                        harness.on_reset()
                    continue
                result.notes = open_points(issues, harness.references)

            # Final response obtained
            logger.info(
                f"[agent_loop] Completed in {iteration} iteration(s), "
                f"tokens={result.total_tokens}"
            )
            break

        else:
            # Max iterations reached
            logger.warning(
                f"[agent_loop] Max iterations ({iteration_limit}) reached "
                f"without convergence"
            )

        return result

    async def _call_model(
        self,
        model_id: str,
        messages: list[dict[str, Any]],
        temperature: float,
        max_tokens: int,
        stream: bool,
        on_content_chunk: Callable[[str], None] | None,
        on_thinking_chunk: Callable[[str], None] | None,
        result: LoopResult,
        tools: list[dict[str, Any]] | None = None,
    ) -> ParsedResponse:
        """Call the model with given parameters.

        Args:
            model_id: Model to call.
            messages: Messages to send.
            temperature: Temperature setting.
            max_tokens: Max tokens.
            stream: Whether to stream.
            on_content_chunk: Content chunk callback.
            on_thinking_chunk: Thinking chunk callback.
            result: LoopResult to accumulate streaming parts.
            tools: Tool schemas to offer, if any.

        Returns:
            ParsedResponse from the model.
        """
        # Only sent when present: a null or empty list makes some providers
        # disable tool use or reject the request.
        tool_kwargs: dict[str, Any] = {"tools": tools} if tools else {}
        if self._sees_images is not None and not self._sees_images(model_id):
            # A model reached later in the turn (one tier up) may take no images: the pictures go, the maps stay.
            messages = [m for m in messages if not _seen_pictures(m)]
        if stream:
            content_parts: list[str] = []

            def _on_content(chunk: str) -> None:
                content_parts.append(chunk)
                if on_content_chunk:
                    on_content_chunk(chunk)

            def _on_thinking(chunk: str) -> None:
                if on_thinking_chunk:
                    on_thinking_chunk(chunk)

            aggregator = StreamAggregator(
                on_content_chunk=_on_content,
                on_thinking_chunk=_on_thinking,
                on_tool_delta=self._tool_progress() if self._harness else None,
            )
            stream_iter = self._api_client.chat_completion_stream(
                model=model_id,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                **tool_kwargs,
            )
            parsed = await aggregator.aggregate(stream_iter)

            # Store streaming content parts
            if content_parts:
                result.content_parts.extend(content_parts)

            return parsed
        else:
            raw_response = await self._api_client.chat_completion(
                model=model_id,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                **tool_kwargs,
            )
            return ResponseHandler.handle(raw_response)

    _WRITE_HINTS = ("write", "patch", "edit", "create", "save", "append", "replace")

    def _wrote_anything(self, result: Any) -> bool:
        """True once any tool that writes a file has run (file_write, file_patch, doc_create, ...)."""
        for entry in result.tool_calls_history:
            call = entry.get("tool_call") or {}
            name = str((call.get("function") or {}).get("name") or call.get("name") or "")
            name = self._tool_registry.resolve_name(name) or name
            if any(hint in name.lower() for hint in self._WRITE_HINTS):
                return True
            if name == "execute_command":
                args = str((call.get("function") or {}).get("arguments") or "")
                # cp -r template, tee, > redirects: a command that writes counts too.
                if any(token in args for token in ("cp ", "> ", "tee ", "mkdir ", "mv ")):
                    return True
        return False

    async def _call_with_budget(self, max_tokens: int, **call: Any) -> ParsedResponse:
        """Call the model, waiting out a lockout and raising the reasoning budget."""
        harness = self._harness
        ceiling = (harness.max_output if harness else 0) or MAX_REASONING_TOKENS
        for attempt in range(REASONING_RETRIES + 1):
            try:
                return await self._call_model(max_tokens=max_tokens, **call)
            except ReasoningBudgetError as exc:
                if attempt == REASONING_RETRIES:
                    raise
                wait = min(exc.retry_after or 0.0, MAX_LOCKOUT_WAIT_SECONDS)
                max_tokens = min(max_tokens * 2, ceiling)
                logger.warning(
                    f"[agent_loop] No answer from {call.get('model_id')}; retrying in {wait:.0f}s "
                    f"with max_tokens={max_tokens}"
                )
                if harness:
                    harness.emit(type="status", note=True, text=f"Model sibuk, mencoba lagi dalam {wait:.0f} detik")
                await asyncio.sleep(wait)
        raise AssertionError("unreachable")

    def _tool_progress(self) -> Callable[[int, str, str], None]:
        """Report a tool call while the model is still writing it, at a sensible rate."""
        harness = self._harness
        reported: dict[int, tuple[str, int]] = {}

        def report(index: int, name: str, arguments: str) -> None:
            detail = _PARTIAL_TARGET_RE.search(arguments)
            target = detail.group(1)[:120] if detail else ""
            last_target, last_size = reported.get(index, ("", -_TOOL_PROGRESS_STEP))
            if target == last_target and len(arguments) - last_size < _TOOL_PROGRESS_STEP:
                return
            reported[index] = (target, len(arguments))
            if harness:
                harness.emit(type="tool", phase="prepare", index=index, name=name, detail=target, chars=len(arguments))

        return report

    @staticmethod
    def _result_meta(tool_call: dict[str, Any], tool_result: dict[str, Any]) -> str:
        """A short fact about what a tool did, shown next to it."""
        name = tool_call.get("name", "")
        arguments = tool_call.get("arguments")
        arguments = arguments if isinstance(arguments, dict) else {}
        payload = tool_result.get("result")
        payload = payload if isinstance(payload, dict) else {}
        if tool_failed(tool_result):
            return ""
        if name == "file_patch":
            removed = str(arguments.get("search") or "").count("\n") + 1
            added = str(arguments.get("replace") or "").count("\n") + 1
            return f"+{added} −{removed}"
        if name == "file_write":
            return f"{str(arguments.get('content') or '').count(chr(10)) + 1} baris"
        if name == "web_research":
            return f"{payload.get('pages_read', 0)} halaman dibaca"
        if name == "web_search":
            return f"{len(payload.get('results') or [])} hasil"
        if name == "web_read":
            return f"{int(payload.get('total_chars') or 0) // 1000} rb karakter"
        if name == "run_checks" and payload.get("passed") is not None:
            return "lulus" if payload["passed"] else "gagal"
        if name == "share_file" and payload.get("name"):
            return str(payload["name"])
        if name == "aislop_scan" and payload.get("score") is not None:
            return f"skor {payload['score']}"
        return ""

    async def _run_tool(self, tool_call: dict[str, Any], harness: Harness | None) -> dict[str, Any]:
        """Execute one call, reporting progress when supervised."""
        if harness:
            harness.emit(
                type="tool", phase="start",
                name=tool_call.get("name", ""),
                detail=self._call_detail(tool_call),
            )
        tool_result = await self._execute_tool_call(tool_call)
        if harness:
            self._offer_unlocked(harness, tool_result)
            harness.emit(
                type="tool", phase="end",
                name=tool_call.get("name", ""),
                ok=tool_failed(tool_result) is None,
                ms=round(tool_result.get("latency_ms", 0)),
                detail=self._call_detail(tool_call),
                error=tool_failed(tool_result) or "",
                meta=self._result_meta(tool_call, tool_result),
            )
        return tool_result

    # Room find_tools may add on top of the tier's limit, so the next request can call what it found.
    _UNLOCK_ROOM = 8

    def _offer_unlocked(self, harness: Harness, tool_result: dict[str, Any]) -> None:
        """After find_tools, offer the unlocked tools natively from the next request on."""
        if self._tool_registry.resolve_name(str(tool_result.get("tool_name") or "")) != "find_tools":
            return
        payload = tool_result.get("result")
        if not harness.tools or not isinstance(payload, dict):
            return
        from brain.harness.tool_select import _for_model

        offered = {t.get("function", {}).get("name") for t in harness.tools}
        limit = (harness.scaffold.max_tools or len(harness.tools)) + self._UNLOCK_ROOM
        for name in payload.get("unlocked") or []:
            if name in offered or name in harness.disabled_tools or len(harness.tools) >= limit:
                continue
            schema = self._tool_registry.get_schema(str(name))
            if schema is None:
                continue
            harness.tools.append(_for_model(schema.to_openai_schema()))
            offered.add(name)
            harness.stats.tools_offered = len(harness.tools)

    @staticmethod
    def _unreadable_call_message(harness: Harness, *, final: bool) -> str:
        """What to tell a model whose tool call had no name."""
        if final:
            return (
                "Panggilan tool-mu tetap tanpa nama. Jangan panggil tool lagi. Tulis jawaban akhir dari yang sudah ada, "
                "dan jujur tentang apa yang belum dikerjakan."
            )
        names = [str((t.get("function") or {}).get("name") or "") for t in harness.tools]
        usual = [n for n in ("list_directory", "read_file", "file_write", "file_patch", "execute_command", "web_search",
                             "find_tools") if n in names]
        return (
            "Panggilan tool tadi tidak dijalankan karena nama tool-nya kosong. Kirim lagi dengan nama dan argumen dalam "
            f"satu panggilan. Tool yang sering dipakai: {', '.join(usual or names[:12])}."
        )

    @staticmethod
    async def check_references(harness: Harness, answer: str, result: LoopResult) -> tuple[list[str], list[str]]:
        """The gate on the answer's sources. A fault in the check itself is said, never taken for a pass."""
        assert harness.references is not None
        try:
            return await harness.references.after_answer(answer, result.tool_calls_history)
        except Exception as exc:  # noqa: BLE001 - checking must never cost the user their answer
            logger.warning(f"[agent_loop] reference check failed: {type(exc).__name__}: {exc}")
            harness.references.failed()
            return [], []

    async def _consult(self, harness: Harness, result: LoopResult, problem: str) -> str:
        """Ask the advisor model, if there is one, and count the call."""
        if not harness.advisor_model:
            return ""
        harness.emit(type="status", note=True, text="Meminta saran model yang lebih kuat")
        harness.stats.advisor_calls += 1
        return await ask_advisor(
            self._api_client,
            harness.advisor_model,
            harness.user_input,
            result.tool_calls_history,
            problem,
        )

    def _escalate(self, harness: Harness, model_id: str, result: LoopResult) -> str:
        """Hand the rest of the run to the stronger model once advice has not helped."""
        target = harness.advisor_model
        if not target or target == model_id:
            return model_id
        logger.info(f"[agent_loop] Escalating {model_id} -> {target}")
        harness.emit(type="status", note=True, text=f"Diserahkan ke {target}")
        harness.stats.escalated_to = target
        result.model = target
        return target

    @staticmethod
    def _call_detail(tool_call: dict[str, Any]) -> str:
        """Short, safe description of a call for the progress display."""
        arguments = tool_call.get("arguments")
        if isinstance(arguments, dict):
            for key in ("file_path", "path", "dir_path", "query", "command"):
                value = arguments.get(key)
                if isinstance(value, str) and value:
                    return " ".join(value.split())[:120]
        return ""

    async def _execute_tool_call(self, tool_call: dict[str, Any]) -> dict[str, Any]:
        """Execute a single tool call; when it fails, recover alone if that is safe, or say how to fix it."""
        outcome = await self._execute_tool_call_once(tool_call)
        failure = tool_failed(outcome)
        if failure is None or outcome.get("needs_approval") or outcome.get("refused"):
            return outcome
        from brain.harness import recovery

        name = self._tool_registry.resolve_name(str(outcome.get("tool_name") or tool_call.get("name") or ""))
        raw_arguments = tool_call.get("arguments")
        arguments: dict[str, Any] = raw_arguments if isinstance(raw_arguments, dict) else {}
        payload = outcome.get("result")
        if isinstance(payload, dict) and payload.get("stdout"):
            failure = f"{failure}\n{str(payload['stdout'])[-3000:]}"
        try:
            recovered, diag = await recovery.recover_tool_call(
                name, arguments, failure, lambda: self._execute_tool_call_once(tool_call),
                read_only=is_read_only(name), workspace=self._harness.workspace if self._harness else "",
            )
        except Exception as exc:  # recovery must never turn a failed call into a crash
            logger.warning(f"[agent_loop] recovery for {name} failed: {exc}")
            return outcome
        if recovered is not None:
            return recovered
        if diag is not None:
            outcome["recovery"] = recovery.note_for_agent(diag)
        return outcome

    async def _execute_tool_call_once(
        self,
        tool_call: dict[str, Any],
    ) -> dict[str, Any]:
        """Execute a single tool call once.

        Args:
            tool_call: Tool call dict from the model response.

        Returns:
            Dict with 'success', 'result'/'error' keys.
        """
        # Accept the flat ParsedResponse format and raw OpenAI-style calls.
        func = tool_call.get("function")
        if not isinstance(func, dict):
            func = {}
        tool_name = func.get("name") or tool_call.get("name") or "unknown"
        arguments_str = func.get("arguments", tool_call.get("arguments", {}))

        # Parse arguments
        harness = self._harness
        try:
            arguments = json.loads(arguments_str) if isinstance(arguments_str, str) else arguments_str
        except (ValueError, RecursionError) as e:  # JSONDecodeError, an int over 4300 digits, deep nesting
            arguments = repair_json_arguments(arguments_str) if harness else None
            if arguments is None:
                logger.warning(f"[agent_loop] Invalid tool arguments for {tool_name}: {e}")
                why = arguments_problem(arguments_str) if harness else f"{e}. Send a single valid JSON object."
                return {
                    "success": False,
                    "error": f"Invalid arguments JSON: {why}",
                    "tool_name": tool_name,
                }
            if harness:
                harness.stats.repairs += 1

        if harness:
            resolved_name = self._tool_registry.resolve_name(tool_name)
            only = harness.limits.only_tools if harness.limits else None
            if only is not None and resolved_name not in only:
                return {
                    "success": False,
                    "error": f"Tool '{tool_name}' tidak tersedia di percakapan ini.",
                    "tool_name": tool_name,
                }
            if resolved_name in harness.disabled_tools:
                return {
                    "success": False,
                    "error": f"Tool '{tool_name}' is disabled in this environment.",
                    "tool_name": tool_name,
                }
            schema = harness.parameters.get(resolved_name)
            repaired = repair_json_arguments(arguments)
            if repaired is None:
                repaired = bare_value_arguments(arguments, schema)
            if repaired is None:
                logger.info(f"[agent_loop] {tool_name}: arguments are not an object: {str(arguments)[:200]!r}")
                return {
                    "success": False,
                    "error": "Arguments must be a single JSON object, for example {\"path\": \"app/x.php\"}: "
                             f"{arguments_problem(arguments)}.",
                    "tool_name": tool_name,
                }
            if repaired is not arguments:
                harness.stats.repairs += 1
            arguments = repaired
            if schema:
                arguments, problem, was_repaired = normalize_arguments(arguments, schema)
                harness.stats.repairs += int(was_repaired)
                if problem:
                    return {"success": False, "error": problem, "tool_name": tool_name}
            # Record what actually ran: the verifier and playbooks read this, and
            # they need the repaired argument names, before paths become absolute.
            tool_call["arguments"] = dict(arguments)
            if harness.references:
                try:
                    refused = await harness.references.before_tool(resolved_name, arguments, self._history)
                except Exception as exc:  # noqa: BLE001 - a fault in the check must not stop the work
                    logger.warning(f"[agent_loop] reference check failed: {type(exc).__name__}: {exc}")
                    harness.references.failed(resolved_name)
                    refused = ""
                if refused:
                    harness.emit(type="status", note=True, text="Referensi dokumen belum benar, diperbaiki dulu")
                    return {"success": False, "error": refused, "tool_name": tool_name, "refused": True}
            self._apply_workspace(resolved_name, arguments, harness.workspace)

        # The workspace is the jail of every workspace-aware tool, so the harness sets it and whatever the model
        # sent is dropped (it is not in the schema the model sees). An alias ("grep") must get it too, so look
        # up the name the registry will actually run.
        resolved = self._tool_registry.resolve_name(tool_name)
        workspace_key = WORKSPACE_TOOLS.get(resolved)
        if workspace_key and isinstance(arguments, dict):
            import os as _os

            from brain.utils.workspace_context import get_active_workspace as _gaw
            arguments.pop(workspace_key, None)
            _ws = (harness.workspace if harness else "") or _gaw() or _os.getenv("SQUIDWINGS_WORKSPACE", "").strip()
            declared = self._tool_registry.get_schema(resolved)
            if _ws and declared and any(p.name == workspace_key for p in declared.parameters):
                arguments[workspace_key] = str(_ws)

        # Outside text in this chat: commands that run as root, run fetched installers, upload files or push need
        # the user's yes.
        if resolved in policy_engine.SHELL_TOOLS and isinstance(arguments, dict):
            command = str(arguments.get("command") or arguments.get("answer") or "")
            if command.strip():
                from brain.security import command_risk, taint
                from brain.utils.workspace_context import get_active_session

                risk = command_risk.assess(command, cwd=arguments.get("cwd"))
                ask = taint.needs_yes(get_active_session(), command, root=risk.root, fetches=risk.fetches,
                                      uploads=risk.uploads)
                if ask:
                    return {"success": False, "error": ask, "tool_name": tool_name, "needs_approval": True}

        # Execute
        logger.info(f"[agent_loop] Executing tool: {tool_name}")
        start_time = time.time()

        try:
            tool_result = await self._tool_registry.execute(tool_name, arguments)
            elapsed = (time.time() - start_time) * 1000

            logger.info(
                f"[agent_loop] Tool {tool_name} completed in {elapsed:.0f}ms"
            )
            from brain.security import taint

            if resolved in taint.UNTRUSTED_TOOLS:
                from brain.utils.workspace_context import get_active_session

                taint.mark(get_active_session(), resolved)
            return {
                "success": True,
                "result": tool_result,
                "tool_name": tool_name,
                "latency_ms": elapsed,
            }
        except ToolError as e:
            elapsed = (time.time() - start_time) * 1000
            logger.warning(
                f"[agent_loop] Tool {tool_name} failed ({elapsed:.0f}ms): {e.message}"
            )
            return {
                "success": False,
                "error": e.message,
                "tool_name": tool_name,
                "latency_ms": elapsed,
            }
        except Exception as e:
            elapsed = (time.time() - start_time) * 1000
            logger.error(
                f"[agent_loop] Tool {tool_name} unexpected error ({elapsed:.0f}ms): {e}"
            )
            return {
                "success": False,
                "error": f"Unexpected error: {e}",
                "tool_name": tool_name,
                "latency_ms": elapsed,
            }

    @staticmethod
    def _start_turn(messages: list[dict[str, Any]]) -> None:
        """Count down outside-content taint and take the user's yes, once per user message."""
        from brain.security import taint
        from brain.utils.workspace_context import get_active_session

        users = [m for m in messages if m.get("role") == "user"]
        content = users[-1].get("content") if users else ""
        if isinstance(content, list):
            content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        taint.new_turn(get_active_session(), str(content or ""), len(users))

    @staticmethod
    def _apply_workspace(tool_name: str, arguments: dict[str, Any], workspace: str) -> None:
        """Point tools that default to the server's cwd at the session workspace.

        file_write resolves against the workspace but these do not, so without
        this a model cannot read back or run the file it just wrote, and its
        commands run inside the agent's own source tree.
        """
        if not workspace:
            return
        if tool_name == "execute_command":
            if arguments.get("cwd") in (None, "", "."):
                arguments["cwd"] = workspace
            return
        key = {"read_file": "file_path", "list_directory": "dir_path"}.get(tool_name)
        if key is None:
            return
        value = arguments.get(key)
        if not isinstance(value, str) or Path(value).is_absolute():
            return
        candidate = Path(workspace) / value
        # A relative path that only exists outside the workspace is left alone.
        if candidate.exists() or not Path(value).exists():
            arguments[key] = str(candidate)

    def _serialize_tool_result(self, tool_result: dict[str, Any]) -> str:
        """Serialize a tool result for the API message.

        Args:
            tool_result: Tool execution result dict.

        Returns:
            JSON string of the result.
        """
        if tool_result.get("success"):
            content = tool_result.get("result")
        else:
            content = {"error": tool_result.get("error", "Unknown error")}

        try:
            text = json.dumps(content, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(content)
        from brain.security import taint

        if tool_result.get("success") and self._tool_registry.resolve_name(str(tool_result.get("tool_name"))) in taint.UNTRUSTED_TOOLS:
            text = taint.label(str(tool_result.get("tool_name")), text)
        if self._harness:
            limit = max(self._harness.scaffold.tool_result_chars, min(_RESULT_FLOOR.get(str(tool_result.get("tool_name")), 0), self._harness.scaffold.context_chars // 3))
            text = clip_text(text, limit)
        # The diagnosis goes last, after clipping, so a long output never cuts it off.
        for key in ("recovered", "recovery"):
            if tool_result.get(key):
                text = f"{text}\n{tool_result[key]}"
        return text
