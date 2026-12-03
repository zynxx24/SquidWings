"""
security - Defense-in-depth primitives for the agent runtime.

Layers (cheapest first):
    redactor        - outbound secret scrubbing (logs, audit, API payloads)
    prompt_shield   - prompt-injection / jailbreak detection
    path_jail       - canonical path containment (symlink-safe)
    rate_guard      - token-bucket rate limiting per principal
    policy_engine   - declarative allow/deny policy for tool execution
    audit_chain     - tamper-evident hash-chained audit log
    headers         - HTTP security headers + CSP middleware
    guard           - composed facade that wires all of the above

`guard.Guard` is the recommended entry point for call sites; the individual
modules remain importable for tests and specialised use.
"""

from brain.security.audit_chain import AuditChain, AuditRecord, ChainStatus, audit, get_chain
from brain.security.guard import (
    Guard,
    GuardContext,
    GuardError,
    GuardVerdict,
    configure,
    get_guard_facade,
)
from brain.security.headers import (
    DEFAULT_CSP,
    DEFAULT_HEADERS,
    SecurityHeadersMiddleware,
    apply_headers,
    build_csp,
)
from brain.security.path_jail import PathJail, PathJailError
from brain.security.policy_engine import (
    Decision,
    PolicyDenied,
    PolicyEngine,
    PolicyError,
    PolicyResult,
    Rule,
)
from brain.security.prompt_shield import PromptShield, Severity, ShieldVerdict
from brain.security.rate_guard import RateGuard, RateLimitExceeded, TokenBucket
from brain.security.redactor import Redactor, redact, redact_text

__all__ = [
    # audit
    "AuditChain",
    "AuditRecord",
    "ChainStatus",
    "audit",
    "get_chain",
    # guard
    "Guard",
    "GuardContext",
    "GuardError",
    "GuardVerdict",
    "configure",
    "get_guard_facade",
    # headers
    "DEFAULT_CSP",
    "DEFAULT_HEADERS",
    "SecurityHeadersMiddleware",
    "apply_headers",
    "build_csp",
    # path jail
    "PathJail",
    "PathJailError",
    # policy
    "Decision",
    "PolicyDenied",
    "PolicyEngine",
    "PolicyError",
    "PolicyResult",
    "Rule",
    # prompt shield
    "PromptShield",
    "Severity",
    "ShieldVerdict",
    # rate guard
    "RateGuard",
    "RateLimitExceeded",
    "TokenBucket",
    # redactor
    "Redactor",
    "redact",
    "redact_text",
]
