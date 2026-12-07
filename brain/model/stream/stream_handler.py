"""
brain.model.stream.stream_handler — Handle and aggregate SSE streams.

Processes Server-Sent Events (SSE) from the streaming API
and aggregates chunks into a complete ParsedResponse.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from brain.model.connection.response_handler import ParsedResponse
from brain.model.connection.tool_calls import join_tool_calls
from brain.utils.logger import get_logger

logger = get_logger(__name__)


@dataclass
class StreamState:
    """Tracks the state of an ongoing stream.

    Accumulates content, thinking, and tool calls as chunks arrive.
    """

    content_parts: list[str] = field(default_factory=list)
    thinking_parts: list[str] = field(default_factory=list)
    tool_calls_buffer: dict[int, dict[str, Any]] = field(default_factory=dict)
    # Provider index -> buffer key. They differ when a provider sends every call under the same index.
    tool_call_keys: dict[int, int] = field(default_factory=dict)
    finish_reason: str = ""
    model: str = ""
    usage: dict[str, int] = field(default_factory=dict)

    @property
    def content(self) -> str:
        return "".join(self.content_parts)

    @property
    def thinking(self) -> str:
        return "".join(self.thinking_parts)

    @property
    def tool_calls(self) -> list[dict[str, Any]]:
        return list(self.tool_calls_buffer.values())

    def tool_call_for(self, delta: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        """The call a delta belongs to, and its number. Another id and a name under a used index is a new call."""
        index = delta.get("index")
        index = index if isinstance(index, int) else 0
        key = self.tool_call_keys.get(index)
        if key is not None:
            call = self.tool_calls_buffer[key]
            function = delta.get("function")
            named = isinstance(function, dict) and function.get("name")
            if not (named and call["name"] and delta.get("id") and call["id"] and delta["id"] != call["id"]):
                return key, call
        key = len(self.tool_calls_buffer)
        self.tool_call_keys[index] = key
        self.tool_calls_buffer[key] = {"id": "", "name": "", "arguments": ""}
        return key, self.tool_calls_buffer[key]


class StreamAggregator:
    """Aggregates streaming chunks into a complete ParsedResponse.

    Processes each SSE chunk, accumulates content and thinking,
    and builds the final response when the stream ends.
    """

    def __init__(
        self,
        on_content_chunk: Callable[[str], None] | None = None,
        on_thinking_chunk: Callable[[str], None] | None = None,
        on_tool_delta: Callable[[int, str, str], None] | None = None,
    ) -> None:
        """Initialize the aggregator.

        Args:
            on_content_chunk: Optional callback for each content chunk (for live display).
            on_thinking_chunk: Optional callback for each thinking chunk.
            on_tool_delta: Optional callback with (index, name, arguments so far)
                while a tool call is still being written. Writing a large file can
                take the model a long time, and nothing else is visible meanwhile.
        """
        self.on_content_chunk = on_content_chunk
        self.on_thinking_chunk = on_thinking_chunk
        self.on_tool_delta = on_tool_delta

    async def aggregate(
        self,
        stream: AsyncIterator[dict[str, Any]],
    ) -> ParsedResponse:
        """Aggregate a stream of chunks into a ParsedResponse.

        Args:
            stream: Async iterator of SSE chunk dicts.

        Returns:
            ParsedResponse with all accumulated content.
        """
        state = StreamState()

        async for chunk in stream:
            self._process_chunk(chunk, state)

        return ParsedResponse(
            content=state.content.strip(),
            thinking=state.thinking.strip(),
            tool_calls=join_tool_calls(state.tool_calls),
            finish_reason=state.finish_reason,
            model=state.model,
            usage=state.usage,
            raw={"_streamed": True},
        )

    def _process_chunk(self, chunk: dict[str, Any], state: StreamState) -> None:
        """Process a single SSE chunk.

        Args:
            chunk: Parsed SSE data chunk.
            state: Current stream state to update.
        """
        if not chunk or not isinstance(chunk, dict):
            return

        choices = chunk.get("choices")
        if not choices or not isinstance(choices, list) or len(choices) == 0:
            # Usage-only chunk (at end of stream)
            usage = chunk.get("usage")
            if isinstance(usage, dict):
                state.usage = usage
            return

        choice = choices[0]
        if not isinstance(choice, dict):
            return

        delta = choice.get("delta")
        if not isinstance(delta, dict):
            delta = {}

        state.model = chunk.get("model") or state.model

        # Finish reason
        if choice.get("finish_reason"):
            state.finish_reason = choice["finish_reason"]

        # Content delta
        content_delta = delta.get("content") or ""
        if content_delta:
            state.content_parts.append(content_delta)
            if self.on_content_chunk:
                try:
                    self.on_content_chunk(content_delta)
                except Exception as cb_err:
                    logger.debug(f"[stream] on_content_chunk display error: {cb_err}")

        # Thinking delta
        thinking_delta = delta.get("thinking") or delta.get("reasoning_content") or ""
        if thinking_delta:
            state.thinking_parts.append(thinking_delta)
            if self.on_thinking_chunk:
                try:
                    self.on_thinking_chunk(thinking_delta)
                except Exception as cb_err:
                    logger.debug(f"[stream] on_thinking_chunk display error: {cb_err}")

        # Tool call deltas
        tool_call_deltas = delta.get("tool_calls")
        if isinstance(tool_call_deltas, list):
            for tc_delta in tool_call_deltas:
                if not isinstance(tc_delta, dict):
                    continue
                idx, buf = state.tool_call_for(tc_delta)
                if tc_delta.get("id"):
                    buf["id"] = tc_delta["id"]

                func = tc_delta.get("function")
                if isinstance(func, dict):
                    if func.get("name"):
                        buf["name"] = func["name"]
                    if func.get("arguments"):
                        buf["arguments"] += func["arguments"]
                    if self.on_tool_delta and buf["name"]:
                        try:
                            self.on_tool_delta(idx, buf["name"], buf["arguments"])
                        except Exception as cb_err:
                            logger.debug(f"[stream] on_tool_delta display error: {cb_err}")

        # Usage in chunk
        usage = chunk.get("usage")
        if isinstance(usage, dict):
            state.usage = usage
