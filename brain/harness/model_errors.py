"""What went wrong with a model, in words the user can act on.

A model the user picked is never swapped for another one behind their back. When it fails, the
chat says why (key refused, budget spent, rate limited, model unknown, too long a conversation,
provider down, timeout) and what to do, and the request ends there.

The words and the message are Rust (rust/core/src/recovery.rs); this file reads what only a Python
exception object holds: its type, its status attribute, its retry_after, the model's context window.
"""

from __future__ import annotations

from typing import Any

from brain.utils import rust_core


def _rules() -> Any:
    return rust_core.core().recovery


def _status(exc: BaseException) -> int:
    attribute = None
    for attr in ("status_code", "status", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value < 600:
            attribute = value
            break
    return int(_rules().model_error_status(attribute, str(exc)))


def classify(exc: BaseException) -> str:
    """One word for the kind of failure: auth, billing, rate_limit, not_found, context, timeout,
    connection, server, empty, or other."""
    return str(_rules().model_error_kind(str(exc), _status(exc), type(exc).__name__))


def explain(exc: BaseException, model_id: str, model: Any = None) -> str:
    """A short Indonesian message: what failed, why, and what to do."""
    retry = getattr(exc, "retry_after", None)
    window = int(getattr(model, "context_window", 0) or 0)
    return str(_rules().model_error_explain(str(exc), type(exc).__name__, _status(exc), model_id,
                                            int(retry) if retry else None, window, _known_fix(exc)))


_AUTO_HINT = "Mode Auto sudah mencoba model lain yang tersedia. Coba lagi sebentar, atau periksa provider di halaman Router."


def explain_all_failed(exc: BaseException, model_id: str, model: Any = None) -> str:
    """``explain`` for Auto mode once every candidate failed: the same cause, a different next step."""
    # The last paragraph of ``explain`` is about a model the user picked; Auto picked this one.
    return explain(exc, model_id, model).rsplit("\n\n", 1)[0] + "\n\n" + _AUTO_HINT


def _known_fix(exc: BaseException) -> str | None:
    """The recovery catalog's exact fix for this error, when it knows it (e.g. which parameter to drop)."""
    from brain.harness.recovery import diagnose

    try:
        diag = diagnose(exc, domains=("model", "network"))
    except Exception:  # the message must still go out when the catalog cannot be read
        return None
    return diag.case.fix if diag else None


def unknown_model(model_id: str) -> str:
    return str(_rules().model_error_unknown(model_id))


__all__ = ["classify", "explain", "explain_all_failed", "unknown_model"]
