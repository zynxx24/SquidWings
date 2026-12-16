"""Which account serves the next request.

Three strategies, chosen per provider:

* ``round_robin``  every enabled account in turn, in proportion to its weight.
* ``fill_first``   the first account in the list that is not at its parallel limit; a request that
                   fails there moves down the list (dispatch). For a paid main key with free backups.
* ``smart``        (default) round robin that pays attention:
    - No account rests after an error (the owner's choice, 2026-12-16, replacing the 15 s rest of
      2026-12-09). A key that answered 429, ran out of quota, was refused or kept failing is asked
      again on the next request; the request that failed moves to the next account at once.
    - Each account's share follows its health: recent success rate, speed compared with the
      other accounts, and how many requests it is serving now. A slow or failing key gets less
      traffic, not none, so its next good answer shows it has recovered.
    - A 401/403 that names the model ("model qwen4-max tidak termasuk paket key ini"), or a 404
      "model not found", means the key's plan lacks that model, not that the key is bad: its record
      stays clean and the request moves to another account.
    - Sticky sessions: one chat keeps using the same account while it stays healthy. Prompt
      caches live per account, so this is what turns repeated context into cached tokens.
      Different chats still spread over all accounts, and a key that fails gives up its chats.
    - Smooth weighted round robin (as in nginx) does the spreading, so a heavier account is
      chosen more often without being chosen several times in a row.

The state lives in memory: a restart forgets the accounts' records, which is harmless.
"""

from __future__ import annotations

import statistics
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass

from brain.model.router.store import Account, ProviderConfig

STICKY_TTL_S = 15 * 60
STICKY_MAX = 5000
EWMA = 0.2


@dataclass
class Health:
    inflight: int = 0
    failures: int = 0           # in a row
    success: float = 1.0        # EWMA of 1 = ok, 0 = failed
    latency_ms: float = 0.0     # EWMA of successful requests
    current: float = 0.0        # smooth weighted round robin counter
    requests: int = 0
    errors: int = 0
    last_used: float = 0.0
    last_error: str = ""


@dataclass
class Pick:
    account: Account
    sticky: bool = False


class NoAccountError(RuntimeError):
    """No account is switched on, or every one is at its parallel limit. ``retry_after`` is set only in the second
    case: a slot frees when a running request ends, so a short wait can help."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def family_of(model: str) -> str:
    """The upstream a model id belongs to: "kg" for "kg/minimax-m2.7", "" for a bare id."""
    return model.split("/", 1)[0].strip().lower() if "/" in (model or "") else ""


_MISSING_MODEL = ("not found", "does not exist", "not exist", "tidak ditemukan", "tidak ada", "unknown model",
                  "no such model", "not available", "not supported")


def denies_model(status: int, message: str, model: str) -> bool:
    """True when the key works but its plan does not include this model.

    A 401/403 that names the model, or a 404 that says the model is missing ("model not found: ag/x").
    """
    name = (model or "").strip().lower()
    short = name.rsplit("/", 1)[-1]
    lowered = (message or "").lower()
    if status in (401, 403):
        return bool(short) and (name in lowered or short in lowered)
    if status == 404:
        return "model" in lowered and any(word in lowered for word in _MISSING_MODEL)
    return False


class Rotator:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._health: dict[tuple[str, str], Health] = {}
        self._sticky: OrderedDict[tuple[str, str], tuple[str, float]] = OrderedDict()

    def health(self, provider_id: str, account_id: str) -> Health:
        key = (provider_id, account_id)
        found = self._health.get(key)
        if found is None:
            found = self._health[key] = Health()
        return found

    # ------------------------------------------------------------ choosing

    def pick(self, provider: ProviderConfig, session: str = "", exclude: set[str] | frozenset[str] = frozenset()) -> Pick:
        with self._lock:
            now = self._clock()
            enabled = [a for a in provider.accounts if a.enabled and a.id not in exclude]
            if not enabled:
                tried = " lain" if exclude else ""
                raise NoAccountError(f"Provider {provider.name} tidak punya akun{tried} yang aktif.")
            ready = [a for a in enabled
                     if a.max_concurrency <= 0 or self.health(provider.id, a.id).inflight < a.max_concurrency]
            if not ready:
                raise NoAccountError(f"Semua akun {provider.name} sedang penuh (batas paralel tercapai).", retry_after=1.0)

            if provider.strategy == "fill_first":
                return self._take(provider, ready[0], now)
            if provider.strategy == "smart" and session:
                sticky = self._sticky.get((provider.id, session))
                if sticky and now - sticky[1] < STICKY_TTL_S:
                    account = next((a for a in ready if a.id == sticky[0]), None)
                    if account is not None and self._good(provider, account):
                        self._sticky.move_to_end((provider.id, session))
                        self._sticky[(provider.id, session)] = (account.id, now)
                        return Pick(self._take(provider, account, now).account, sticky=True)
            weights = self._weights(provider, ready) if provider.strategy == "smart" else {a.id: a.weight for a in ready}
            account = self._smooth(provider, ready, weights)
            if provider.strategy == "smart" and session:
                self._sticky[(provider.id, session)] = (account.id, now)
                self._sticky.move_to_end((provider.id, session))
                while len(self._sticky) > STICKY_MAX:
                    self._sticky.popitem(last=False)
            return self._take(provider, account, now)

    def _good(self, provider: ProviderConfig, account: Account) -> bool:
        h = self.health(provider.id, account.id)
        return h.failures == 0 and h.success >= 0.6

    def _weights(self, provider: ProviderConfig, ready: list[Account]) -> dict[str, float]:
        latencies = [self.health(provider.id, a.id).latency_ms for a in ready if self.health(provider.id, a.id).latency_ms > 0]
        median = statistics.median(latencies) if latencies else 0.0
        out: dict[str, float] = {}
        for a in ready:
            h = self.health(provider.id, a.id)
            speed = 1.0
            if median > 0 and h.latency_ms > 0:
                speed = min(1.5, max(0.5, median / h.latency_ms))
            out[a.id] = max(0.01, a.weight * (0.1 + 0.9 * h.success ** 2) * speed / (1 + h.inflight))
        return out

    def _smooth(self, provider: ProviderConfig, ready: list[Account], weights: dict[str, float]) -> Account:
        total = sum(weights.values())
        best: Account | None = None
        for a in ready:
            h = self.health(provider.id, a.id)
            h.current += weights[a.id]
            if best is None or h.current > self.health(provider.id, best.id).current:
                best = a
        assert best is not None
        self.health(provider.id, best.id).current -= total
        return best

    def _take(self, provider: ProviderConfig, account: Account, now: float) -> Pick:
        h = self.health(provider.id, account.id)
        h.inflight += 1
        h.requests += 1
        h.last_used = now
        return Pick(account)

    # ------------------------------------------------------------ outcomes

    def release(self, provider_id: str, account_id: str) -> None:
        with self._lock:
            h = self.health(provider_id, account_id)
            h.inflight = max(0, h.inflight - 1)

    def success(self, provider_id: str, account_id: str, latency_ms: float) -> None:
        with self._lock:
            h = self.health(provider_id, account_id)
            h.failures = 0
            h.success = h.success * (1 - EWMA) + EWMA
            h.latency_ms = latency_ms if h.latency_ms <= 0 else h.latency_ms * (1 - EWMA) + latency_ms * EWMA

    def failure(self, provider_id: str, account_id: str, *, status: int = 0, message: str = "", model: str = "") -> None:
        """Record a failed request. Nothing rests: the account is asked again on the next request, with a share that
        follows its record, and the chats it held move to other accounts. A model outside the key's plan
        (``denies_model``) leaves the record clean."""
        with self._lock:
            h = self.health(provider_id, account_id)
            h.errors += 1
            h.last_error = message[:200]
            if denies_model(status, message, model):
                return
            h.failures += 1
            h.success = h.success * (1 - EWMA)
            for key in [k for k, v in self._sticky.items() if k[0] == provider_id and v[0] == account_id]:
                self._sticky.pop(key, None)

    def reset(self, provider_id: str, account_id: str | None = None) -> None:
        with self._lock:
            for key in [k for k in self._health if k[0] == provider_id and (account_id is None or k[1] == account_id)]:
                self._health[key] = Health()

    # ------------------------------------------------------------ for the page

    def snapshot(self, provider: ProviderConfig) -> dict[str, dict[str, object]]:
        with self._lock:
            out: dict[str, dict[str, object]] = {}
            for a in provider.accounts:
                h = self.health(provider.id, a.id)
                out[a.id] = {
                    "inflight": h.inflight, "requests": h.requests, "errors": h.errors,
                    "success_pct": round(h.success * 100), "latency_ms": round(h.latency_ms),
                    "last_error": h.last_error,
                    "sessions": sum(1 for k, v in self._sticky.items() if k[0] == provider.id and v[0] == a.id),
                    "status": ("mati" if not a.enabled else
                               "penuh" if a.max_concurrency and h.inflight >= a.max_concurrency else "siap"),
                }
            return out


_rotator = Rotator()


def get_rotator() -> Rotator:
    return _rotator


__all__ = ["Rotator", "Health", "Pick", "NoAccountError", "family_of", "get_rotator"]
