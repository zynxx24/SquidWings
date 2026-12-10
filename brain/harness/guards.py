"""Argument repair, tool-result trimming, and stuck detection."""

from __future__ import annotations

import json
import re
from collections import deque
from typing import Any

from brain.utils import rust_core

# Names small models commonly use instead of the declared parameter.
_ALIASES: dict[str, tuple[str, ...]] = {
    "file_path": ("path", "filepath", "filename", "file"),
    "path": ("file_path", "filepath", "filename", "file", "rel_path"),
    "dir_path": ("path", "directory", "dir", "folder"),
    "query": ("q", "search", "search_query", "keyword"),
    "pattern": ("query", "q", "search", "regex", "keyword"),
    "dotted_path": ("query", "key", "json_path", "jsonpath"),
    "text": ("query", "content", "q"),
    "body": ("content", "text", "contents"),
    "rel_path": ("path", "file_path", "filename"),
    "content": ("text", "body", "data", "contents"),
    "command": ("cmd", "shell", "script"),
    "search": ("old", "old_text", "old_string", "find"),
    "replace": ("new", "new_text", "new_string", "replacement"),
}

def _unwrapped(raw: Any) -> Any:
    """The value inside the markers parsers leave on bad JSON (``{"_raw": text}``) or a one-item list."""
    if isinstance(raw, dict) and set(raw) in ({"_raw"}, {"raw"}):
        return _unwrapped(next(iter(raw.values())))
    if isinstance(raw, list) and len(raw) == 1:
        return _unwrapped(raw[0])
    return raw


def repair_json_arguments(raw: Any) -> dict[str, Any] | None:
    """Best-effort parse of malformed tool arguments. None if beyond repair (``arguments_problem`` says why).

    Some models send ``null`` for a tool without arguments, or wrap the object in a one-item list. Text is read
    by the Rust core (rust/core/src/repair.rs): a code fence or sentence around the object, trailing commas,
    Python's quotes and literals, keys without quotes, comments, a newline typed inside a string, quotes left
    unescaped inside one. Arguments cut off by the output limit are refused, never closed by guessing."""
    raw = _unwrapped(raw)
    if raw is None:
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return None
    found, _fixes, _problem = rust_core.core().repair.arguments(raw)
    return found


def arguments_problem(raw: Any) -> str:
    """Why ``repair_json_arguments`` could not read ``raw``, in words the model can act on."""
    raw = _unwrapped(raw)
    if isinstance(raw, str):
        problem = rust_core.core().repair.arguments(raw)[2]
        if problem:
            return problem
    return f"the arguments are {type(raw).__name__}, not a JSON object"


def bare_value_arguments(raw: Any, schema: dict[str, Any] | None) -> dict[str, Any] | None:
    """A bare value (``"app/x.php"`` instead of ``{"path": "app/x.php"}``) for a tool with one required parameter
    becomes that parameter. None when the tool has no single parameter to give it to."""
    if isinstance(raw, list) and len(raw) == 1:
        raw = raw[0]
    if not isinstance(raw, str | int | float) or isinstance(raw, bool) or not schema:
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
    props = schema.get("properties") or {}
    required = [name for name in schema.get("required") or [] if name in props]
    names = required if len(required) == 1 else list(props) if len(props) == 1 else []
    return {names[0]: raw} if names else None


_TRUE = {"true", "yes", "ya", "y", "1", "on", "benar", "iya"}
_FALSE = {"false", "no", "tidak", "n", "0", "off", "salah", "nggak", "gak"}


def _coerce(value: Any, expected: str) -> Any:
    """Fix the type confusions small models make: "5" for 5, "[1,2]" or "a, b" for a list, "{...}" for an object."""
    if expected == "array" and not isinstance(value, list):
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    parsed = None
                if isinstance(parsed, list):
                    return parsed
            if "\n" in text:
                return [line.strip() for line in text.splitlines() if line.strip()]
            if "," in text and not text.startswith("{"):
                return [part.strip() for part in text.split(",") if part.strip()]
            return [text] if text else []
        if isinstance(value, (int, float, dict)):
            return [value]
        return value
    if expected == "object" and isinstance(value, str) and value.strip().startswith("{"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return value
        return parsed if isinstance(parsed, dict) else value
    if expected == "string" and isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if expected == "integer" and isinstance(value, float) and value.is_integer():
        return int(value)
    if expected in ("integer", "number") and isinstance(value, bool):
        return value
    if not isinstance(value, str):
        return value
    lowered = value.strip().lower()
    if expected == "integer" and re.fullmatch(r"-?\d+(\.0+)?", lowered):
        return int(float(lowered))
    if expected == "number":
        if re.fullmatch(r"-?\d+(\.\d+)?(e-?\d+)?", lowered):
            return float(lowered)
        # "1,5" is a decimal comma; "1.250.000" is Indonesian thousands.
        if re.fullmatch(r"-?\d+,\d+", lowered):
            return float(lowered.replace(",", "."))
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+", lowered):
            return float(lowered.replace(".", ""))
    if expected == "boolean":
        if lowered in _TRUE:
            return True
        if lowered in _FALSE:
            return False
    return value


def normalize_arguments(
    arguments: dict[str, Any], parameters: dict[str, Any]
) -> tuple[dict[str, Any], str | None, bool]:
    """Fit arguments to a JSON schema.

    Returns:
        ``(arguments, error, repaired)``. ``error`` describes what is still
        wrong, in terms the model can act on, instead of a Python TypeError.
    """
    properties = parameters.get("properties") or {}
    if not properties:
        return arguments, None, False

    # "null" means "not given": a tool then uses its default instead of failing on None.
    fixed = {k: v for k, v in arguments.items() if v is not None}
    repaired = len(fixed) != len(arguments)
    for name in properties:
        if name in fixed:
            continue
        for alias in _ALIASES.get(name, ()):
            if alias in fixed and alias not in properties:
                fixed[name] = fixed.pop(alias)
                repaired = True
                break

    unknown = [k for k in fixed if k not in properties]
    missing_now = [n for n in parameters.get("required") or [] if n not in fixed]
    # One unknown argument and one missing required one: the model used another name.
    if len(unknown) == 1 and len(missing_now) == 1:
        fixed[missing_now[0]] = fixed.pop(unknown[0])
        unknown = []
        repaired = True
    for key in unknown:
        del fixed[key]
        repaired = True

    for name, spec in properties.items():
        if name in fixed:
            coerced = _coerce(fixed[name], str(spec.get("type", "")))
            if coerced is not fixed[name]:
                fixed[name] = coerced
                repaired = True

    missing = [n for n in parameters.get("required") or [] if n not in fixed]
    if missing:
        expected = ", ".join(
            f"{n} ({properties[n].get('type', 'any')})" for n in properties
        )
        return fixed, f"Missing required argument(s): {', '.join(missing)}. Expected: {expected}.", repaired
    return fixed, None, repaired


def clip_text(text: str, limit: int) -> str:
    """Keep the head and tail of long output; errors usually sit at the end."""
    if len(text) <= limit:
        return text
    head = int(limit * 0.7)
    tail = limit - head
    omitted = len(text) - limit
    return (
        f"{text[:head]}\n...[{omitted} characters omitted; re-read a narrower range if needed]...\n"
        f"{text[-tail:]}"
    )


# A picture costs the model a few thousand tokens, whatever the length of its base64.
_PICTURE_CHARS = 6_000


def _content_chars(content: Any) -> int:
    if isinstance(content, list):
        return sum(len(str(part.get("text") or "")) if part.get("type") == "text" else _PICTURE_CHARS
                   for part in content if isinstance(part, dict))
    return len(str(content or ""))


def compact_messages(messages: list[dict[str, Any]], max_chars: int, keep_recent: int = 6) -> int:
    """Blank the oldest tool results once the conversation is too large.

    The tool call stays in place so the model still knows what it did and can
    repeat it. Returns the number of results dropped.
    """
    total = sum(_content_chars(m.get("content")) for m in messages)
    if total <= max_chars:
        return 0

    tool_indexes = [i for i, m in enumerate(messages) if m.get("role") == "tool"]
    dropped = 0
    for index in tool_indexes[:-keep_recent] if keep_recent else tool_indexes:
        if total <= max_chars:
            break
        size = len(str(messages[index].get("content") or ""))
        if size <= 200:
            continue
        messages[index] = {
            **messages[index],
            "content": "[old result removed to save space; call the tool again if you still need it]",
        }
        total -= size
        dropped += 1
    return dropped


def tool_failed(tool_result: dict[str, Any]) -> str | None:
    """Return the error text when a tool failed, including soft ``ok: false`` results."""
    if not isinstance(tool_result, dict):
        return None
    if not tool_result.get("success"):
        return str(tool_result.get("error") or "unknown error")
    payload = tool_result.get("result")
    if isinstance(payload, dict):
        if payload.get("ok") is False or payload.get("success") is False:
            return str(payload.get("error") or payload.get("stderr") or "tool reported failure")
        if payload.get("timed_out"):
            return "command timed out"
    return None


def tool_trace(history: list[dict[str, Any]], limit: int = 500) -> str:
    """One line on what a run's tools did, kept with the answer for later turns."""
    parts: list[str] = []
    for entry in history:
        call = entry.get("tool_call") or {}
        args = call.get("arguments")
        gist = ""
        if isinstance(args, dict):
            gist = next(
                (str(args[k]) for k in ("path", "file_path", "dir_path", "query", "command") if args.get(k)),
                "",
            )
        failed = " (failed)" if tool_failed(entry.get("result") or {}) else ""
        parts.append(f"{call.get('name')} {' '.join(gist.split())[:60]}".strip() + failed)
    return "; ".join(dict.fromkeys(parts))[:limit]


class LoopGuard:
    """Spots a run that is going in circles."""

    def __init__(self, stuck_after: int) -> None:
        self._stuck_after = max(1, stuck_after)
        self._last_signature = ""
        self._repeats = 0
        self._failures = 0
        # Recent signatures: a run going A, B, A, B never repeats itself twice in a row, but is as stuck.
        self._recent: deque[str] = deque(maxlen=2 * self._stuck_after + 2)
        self._cycle_warned = False
        # Failed calls by signature since the last one that worked: A, B, A, B that all fail is a dead end.
        self._dead_ends: dict[str, int] = {}
        self.needs_help = False
        self.give_up = False

    def observe(self, name: str, arguments: Any, error: str | None) -> str | None:
        """Record one tool call. Returns a nudge for the model when it is stuck."""
        signature = f"{name}:{json.dumps(arguments, sort_keys=True, default=str)}"
        self._repeats = self._repeats + 1 if signature == self._last_signature else 0
        self._last_signature = signature
        self._failures = self._failures + 1 if error else 0
        self._recent.append(signature)
        if error:
            self._dead_ends[signature] = self._dead_ends.get(signature, 0) + 1
        else:
            self._dead_ends.clear()

        if self._repeats >= self._stuck_after + 3 or self._dead_ends.get(signature, 0) >= self._stuck_after + 4:
            self.give_up = True
        if self._repeats >= self._stuck_after:
            self.needs_help = True
            return (
                f"Kamu sudah memanggil {name} dengan argumen yang sama {self._repeats + 1} kali "
                "dan hasilnya tidak akan berubah. Gunakan hasil yang sudah ada, atau coba "
                "pendekatan lain."
            )
        seen = self._recent.count(signature)
        if seen > self._stuck_after and not self._repeats and not self._cycle_warned and not error:
            self._cycle_warned = True
            self.needs_help = True
            return (
                f"Kamu berputar: {name} dengan argumen ini sudah dipanggil {seen} kali di antara panggilan lain, "
                "dan jawabannya sama setiap kali. Pakai hasil yang sudah ada dan lanjut ke langkah berikutnya."
            )
        if self._failures >= self._stuck_after:
            self.needs_help = True
            return (
                f"{self._failures} tool call terakhir gagal (terakhir: {error}). Berhenti "
                "sejenak: baca pesan errornya, periksa asumsimu (path, nama argumen, keberadaan "
                "berkas), lalu ubah pendekatan."
            )
        return None
