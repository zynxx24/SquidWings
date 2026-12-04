"""Scan code for the vulnerability and backdoor classes a model leaves behind, in Rust.

The rule set is the redhat skill's scan_patterns.py, ported to rust/core/src/security.rs and run in-process,
so it is fast enough to run on every change: the harness scans the files a turn wrote before it is called
done (``findings_for_changes``), and the agent can scan the whole workspace on demand (``security_scan``).
A hit is a lead to confirm, not a verdict; a reviewed, safe line is silenced with a trailing ``# nosec``.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from brain.config.settings import get_settings
from brain.utils import rust_core
from brain.utils.logger import get_logger
from tools.local_ops.path_guard import PathGuardError, resolve_workspace

logger = get_logger(__name__)

# Files with no extension but these names are scanned (their pseudo-suffix is the name itself).
SPECIAL_NAMES = {"Dockerfile", "Containerfile"}
# Files the scanner understands (matches CODE_EXTS in rust/core/src/security.rs).
SCANNED_SUFFIXES = {
    ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".vue", ".php", ".rb", ".go", ".java",
    ".html", ".htm", ".ejs", ".erb", ".twig", ".tpl", ".svelte", ".astro",
    ".env", ".yml", ".yaml", ".json", ".ini", ".conf", ".cfg", ".toml", ".sh", ".sql",
    ".cs", ".rs", ".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh", ".kt", ".kts", ".swift",
    ".scala", ".dart", ".ex", ".exs", ".pl", ".pm", ".rake", ".tf", ".tfvars",
} | SPECIAL_NAMES
# The classes that are almost always a real vulnerability or a backdoor: the gate blocks on these so a
# cheap model cannot ship them. The rest (medium/low) are leads the on-demand scan and redhat skill cover.
SEVERITIES = ("critical", "high", "medium", "low")
GATE_SEVERITIES = {"critical", "high"}
_MAX_FINDINGS = 25
_MAX_GATE = 10
_MAX_FILE_BYTES = 2_000_000


def _workspace(workspace_path: str | None) -> Path:
    return resolve_workspace(workspace_path, get_settings().project_root)


def _auto() -> bool:
    return os.getenv("SECURITY_SCAN_AUTO", "true").lower() != "false"


def _suffix(path: Path) -> str:
    if path.name.endswith(".blade.php"):
        return ".blade"
    if path.name in SPECIAL_NAMES:
        return path.name
    return path.suffix.lower()


def scan_workspace(root: Path, min_sev: str = "low") -> dict[str, Any]:
    """Every finding under ``root`` at or above ``min_sev``, worst first (rust/core/src/security.rs)."""
    return rust_core.core().security.scan_tree(str(root), min_sev)


async def security_scan(min_severity: str = "medium", workspace_path: str | None = None) -> dict[str, Any]:
    """Scan this chat's code for dangerous patterns (injection, RCE, secrets, weak crypto, open CORS, ...)."""
    try:
        root = _workspace(workspace_path)
    except PathGuardError as exc:
        return {"ok": False, "error": str(exc)}
    report = scan_workspace(root, min_severity if min_severity in SEVERITIES else "medium")
    findings = report["findings"]
    return {
        "ok": True,
        "total": report["total"],
        "counts": dict(report["counts"]),
        "findings": [
            {"severity": f["severity"], "class": f["class"], "where": f"{f['file']}:{f['line']}",
             "code": f["code"], "fix": f["note"]}
            for f in findings[:_MAX_FINDINGS]
        ],
        "more": max(0, report["total"] - _MAX_FINDINGS),
        "note": ("A hit is a lead, not a verdict: read the line and, for a running app, confirm by attack "
                 "(redhat skill). Silence a reviewed, safe line with a trailing '# nosec'."),
    }


def findings_for_changes(workspace: str | Path, changed: list[Path]) -> list[str]:
    """High/critical dangerous patterns in the files this turn wrote, for the completion gate. Never raises.

    The agent fixes them or, for a reviewed and safe line, adds a trailing ``# nosec``.
    """
    if not _auto():
        return []
    root = Path(workspace)
    out: list[str] = []
    for path in changed:
        if _suffix(path) not in SCANNED_SUFFIXES:
            continue
        try:
            if path.stat().st_size > _MAX_FILE_BYTES:
                continue
            raw = path.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        try:
            rel = str(path.resolve().relative_to(root.resolve()))
        except ValueError:
            rel = path.name
        try:
            found = rust_core.core().security.scan_text(raw.decode("utf-8", "replace"), _suffix(path), rel)
        except Exception as exc:  # a scanner failure must never block the turn
            logger.debug(f"[security] scan skipped for {path}: {exc}")
            continue
        for f in found:
            if f["severity"] in GATE_SEVERITIES:
                out.append(f"[{f['severity']}] {f['class']} {f['file']}:{f['line']} - {f['note']}")
    return out[:_MAX_GATE]
