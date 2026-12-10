"""A fresh clone must have every source file.

The broad rules in .gitignore (*.json, *.md, build/) once swallowed the video template, the editor's build
sources and test fixtures: they existed only on the developer's machine, so every other clone was broken.
Anything git ignores inside a source folder must be listed here as built or local on purpose."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ["addons", "brain", "tools", "web", "skills/builtin", "skills/adapters", "go", "rust", "input", "tests",
          "scripts", "docs"]
BUILT_OR_LOCAL = re.compile(
    r"(^|/)(node_modules|__pycache__|target|bin|renders|\.sources|\.pytest_cache|\.ruff_cache|\.mypy_cache)(/|$)"
    r"|\.(pyc|so|log)$"
    r"|^(web/data|brain/memory/chat_store|brain/memory/store|addons/trading/data|addons/enabled\.json)(/|$)"
    r"|^addons/game/source/(dist/|riso-range\.html$)")


def test_no_source_file_is_ignored_by_git() -> None:
    if not shutil.which("git") or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    listed = subprocess.run(["git", "ls-files", "--others", "--ignored", "--exclude-standard", "--", *SOURCE],
                            cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
    swallowed = [path for path in listed if not BUILT_OR_LOCAL.search(path)]
    assert not swallowed, f"git ignores these, so a fresh clone will not have them: {swallowed[:20]}"
