"""Chrome profiles on this machine, and the assistant's own twin of each.

Chrome 136 and later refuse remote debugging on the user's own profile folder, so the assistant never drives
that folder. Each profile gets a twin folder in SquidWings' data (``browser/profiles/<profile>``) where the
assistant logs in with the email and password the user gave it. The real profile is only read for its name,
email (``Local State``), history and bookmarks.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from brain.config.paths import user_data_root

BINARIES = ("google-chrome", "google-chrome-stable", "chrome", "chromium", "chromium-browser")


@dataclass(frozen=True)
class Profile:
    """One Chrome profile: its folder name ("Profile 12"), the name shown in Chrome, and its Google account."""

    dir: str
    name: str
    email: str
    root: Path            # the Chrome user-data folder that holds it

    @property
    def path(self) -> Path:
        return self.root / self.dir

    def public(self) -> dict[str, str]:
        return {"profile": self.dir, "name": self.name, "email": self.email}


def chrome_roots() -> list[Path]:
    """Chrome's user-data folders on this platform (``SQ_CHROME_USER_DATA`` overrides, for tests)."""
    override = os.getenv("SQ_CHROME_USER_DATA", "").strip()
    if override:
        return [Path(override)]
    home = Path.home()
    if sys.platform == "win32":
        local = Path(os.getenv("LOCALAPPDATA", "").strip() or home / "AppData" / "Local")
        candidates = [local / "Google" / "Chrome" / "User Data", local / "Chromium" / "User Data"]
    elif sys.platform == "darwin":
        support = home / "Library" / "Application Support"
        candidates = [support / "Google" / "Chrome", support / "Chromium"]
    else:
        config = Path(os.getenv("XDG_CONFIG_HOME", "").strip() or home / ".config")
        candidates = [config / "google-chrome", config / "chromium"]
    return [c for c in candidates if (c / "Local State").is_file()]


def profiles() -> list[Profile]:
    """Every profile listed in ``Local State``, in Chrome's order. Only names and emails are read."""
    found: list[Profile] = []
    for root in chrome_roots():
        with contextlib.suppress(OSError, ValueError):
            state = json.loads((root / "Local State").read_text(encoding="utf-8"))
            cache = (state.get("profile") or {}).get("info_cache") or {}
            for folder, info in cache.items():
                if not isinstance(info, dict) or not (root / folder).is_dir():
                    continue
                found.append(Profile(folder, str(info.get("name") or folder), str(info.get("user_name") or ""), root))
    return found


def _words(text: str) -> set[str]:
    return {w for w in re.split(r"[^a-z0-9]+", text.lower()) if w}


def resolve(hint: str) -> list[Profile]:
    """Profiles that fit ``hint`` (folder, email, name, or words of them), best first. Empty hint: all of them."""
    every = profiles()
    text = (hint or "").strip().lower()
    if not text:
        return every
    exact = [p for p in every if text in (p.dir.lower(), p.email.lower(), p.name.lower())]
    if exact:
        return exact
    wanted = _words(text)
    scored = []
    for p in every:
        have = _words(f"{p.dir} {p.name} {p.email}")
        hits = len(wanted & have) + sum(0.5 for w in wanted if len(w) >= 4 and w in p.email.lower())
        if hits:
            scored.append((hits, p))
    scored.sort(key=lambda item: -item[0])
    return [p for _, p in scored]


def agent_dir(profile: Profile) -> Path:
    """The assistant's own Chrome folder for ``profile`` (made on first use)."""
    slug = re.sub(r"[^A-Za-z0-9_-]+", "-", profile.dir).strip("-") or "default"
    return user_data_root() / "browser" / "profiles" / slug


def chrome_binary() -> str | None:
    """The Chrome (or Chromium) to start, or None when none is installed."""
    found = next((p for name in BINARIES if (p := shutil.which(name))), None)
    if found:
        return found
    fixed = {
        "darwin": ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                   "/Applications/Chromium.app/Contents/MacOS/Chromium"],
        "win32": [os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
                  os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
                  os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")],
    }.get(sys.platform, [])
    return next((p for p in fixed if Path(p).is_file()), None)
