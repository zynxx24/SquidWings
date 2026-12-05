"""Keeps the local tools current: graphify, aislop, yt-dlp, Agent Reach, cloudflared (the copy this app fetched)
and (when installed globally) HyperFrames and motlab.

Every 12 hours while the app runs (``UPDATE_EVERY_HOURS``, or ``TOOLS_UPDATE_HOURS``), and only when online, a
background thread compares the installed version of each program with
the newest release and upgrades it when there is a newer one. It never blocks a request.

* graphify is a Python tool: upgraded with ``uv tool upgrade`` (package ``graphifyy``).
* aislop is an npm package: upgraded with ``npm install -g aislop@latest``.
* yt-dlp lives in this app's own Python and is upgraded there: sites like YouTube change often,
  and a yt-dlp a few months old stops downloading from them.
* HyperFrames, only when installed with ``npm install -g hyperframes`` (``npx`` always fetches the newest).
* Agent Reach, when installed: ``agent-reach update`` when GitHub has a newer release.
* motlab (``@motlab/cli``), when installed: the motlab skills follow its releases, so an old engine
  would miss commands they use (``motlab working``). Its version is read from package.json.
* forma (``forma-3d``), when installed: the forma skill follows wrong-nebula/forma daily (skills/sources.json),
  so the engine follows its npm releases and the guide never names syntax the engine lacks.
* cloudflared, when it is the copy fetched into ``~/.local/bin`` (brain/utils/release_fetch.py): the newest
  official build, kept only when its SHA-256 matches GitHub's. A running tunnel keeps the old file until it
  restarts. A cloudflared from a system package is the system's to update.

Set ``TOOLS_AUTO_UPDATE=false`` to turn it off. Tests turn it off too, because they must not
touch the network or the global installs. The last check and its result go to
``.agent_memory/tool_updates.json``.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from brain.utils.logger import get_logger

logger = get_logger(__name__)

CHECK_EVERY_S = 12 * 3600


def check_every_s() -> float:
    """TOOLS_UPDATE_HOURS, else UPDATE_EVERY_HOURS, else 12 hours."""
    from brain.utils import online

    return online.every_hours("TOOLS_UPDATE_HOURS", CHECK_EVERY_S / 3600) * 3600
_NETWORK_TIMEOUT = 10.0
_UPGRADE_TIMEOUT = 600

GRAPHIFY_PACKAGE = "graphifyy"
AISLOP_PACKAGE = "aislop"
YTDLP_PACKAGE = "yt-dlp"
HYPERFRAMES_PACKAGE = "hyperframes"
MOTLAB_PACKAGE = "@motlab/cli"
FORMA_PACKAGE = "forma-3d"

_started = threading.Lock()
_started_once = False


def enabled() -> bool:
    return os.getenv("TOOLS_AUTO_UPDATE", "true").strip().lower() != "false"


def _numbers(version: str | None) -> tuple[int, ...] | None:
    """'0.19.1' -> (0, 19, 1). None when there is no version to compare."""
    if not version:
        return None
    found = re.findall(r"\d+", version)
    return tuple(int(x) for x in found) if found else None


def is_newer(latest: str | None, installed: str | None) -> bool:
    """True only when both versions are known and the latest is greater."""
    a, b = _numbers(latest), _numbers(installed)
    if a is None or b is None:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) > b + (0,) * (width - len(b))


def installed_version(command: str) -> str | None:
    """The version a program reports, e.g. 'graphify 0.9.91' or '0.19.1'. None if it is not installed."""
    if shutil.which(command) is None:
        return None
    try:
        done = subprocess.run([command, "--version"], capture_output=True, text=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"\d+(?:\.\d+)+", (done.stdout or "") + (done.stderr or ""))
    return match.group(0) if match else None


def latest_pypi(package: str) -> str | None:
    try:
        resp = httpx.get(f"https://pypi.org/pypi/{package}/json", timeout=_NETWORK_TIMEOUT)
        resp.raise_for_status()
        return str(resp.json()["info"]["version"])
    except (httpx.HTTPError, KeyError, ValueError):
        return None


def latest_npm(package: str) -> str | None:
    try:
        resp = httpx.get(f"https://registry.npmjs.org/{package}/latest", timeout=_NETWORK_TIMEOUT)
        resp.raise_for_status()
        return str(resp.json()["version"])
    except (httpx.HTTPError, KeyError, ValueError):
        return None


def _run_upgrade(argv: list[str]) -> tuple[bool, str]:
    try:
        done = subprocess.run(argv, capture_output=True, text=True, timeout=_UPGRADE_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    tail = ((done.stderr or "") + (done.stdout or "")).strip()[-300:]
    return done.returncode == 0, tail


def _ytdlp_version() -> str | None:
    """yt-dlp in this app's Python; one on PATH is the system's and is left alone."""
    import importlib.metadata

    try:
        return importlib.metadata.version(YTDLP_PACKAGE)
    except importlib.metadata.PackageNotFoundError:
        return None


def _motlab_version() -> str | None:
    """The installed @motlab/cli, read from its package.json: engines before 0.4 do not know --version."""
    binary = shutil.which("motlab")
    if binary is None:
        return None
    for parent in Path(binary).resolve().parents:
        package = parent / "package.json"
        if package.is_file():
            with contextlib.suppress(OSError, ValueError):
                data = json.loads(package.read_text(encoding="utf-8"))
                if data.get("name") == MOTLAB_PACKAGE:
                    return str(data.get("version") or "") or None
            break
    return installed_version("motlab")


def _update_one(name: str, command: str | Callable[[], str | None], latest: str | None,
                upgrade: list[str]) -> dict[str, Any]:
    installed = command() if callable(command) else installed_version(command)
    result: dict[str, Any] = {"tool": name, "installed": installed, "latest": latest, "action": "none"}
    if installed is None:
        result["action"] = "not installed"
        return result
    if not is_newer(latest, installed):
        return result
    if shutil.which(upgrade[0]) is None:
        result["action"] = f"newer version available, but {upgrade[0]} is not installed"
        return result
    ok, tail = _run_upgrade(upgrade)
    after = command() if callable(command) else installed_version(command)
    result.update(action="upgraded" if ok else "upgrade failed", installed_after=after, output=tail if not ok else "")
    return result


def _pip_upgrade(requirement: str) -> list[str]:
    import importlib.util
    import sys

    if importlib.util.find_spec("pip") is not None:
        return [sys.executable, "-m", "pip", "install", "-q", "-U", requirement]
    return ["uv", "pip", "install", "-q", "--python", sys.executable, "-U", requirement]


def _update_agent_reach() -> dict[str, Any]:
    """Agent Reach updates itself (program, every added platform's tools, its skill copy) with ``agent-reach update``;
    the harness then keeps its skill out of other AIs' folders (brain/utils/agent_reach.py)."""
    from brain.utils import agent_reach

    installed = agent_reach.version()
    if installed is None:
        return {"tool": "agent-reach", "installed": None, "latest": None, "action": "not installed"}
    latest = agent_reach.latest_release()
    result: dict[str, Any] = {"tool": "agent-reach", "installed": installed, "latest": latest, "action": "none"}
    if not is_newer(latest, installed):
        return result
    done = agent_reach.update()
    after = agent_reach.version()
    raw_error = done.get("error")
    error: dict[str, Any] = raw_error if isinstance(raw_error, dict) else {}
    result.update(action="upgraded" if done.get("ok") else "upgrade failed", installed_after=after,
                  output="" if done.get("ok") else str(error.get("message", ""))[-300:])
    return result


def _update_cloudflared() -> dict[str, Any]:
    """cloudflared, when this app fetched it into ~/.local/bin, to its newest checked release."""
    from brain.utils import release_fetch

    ours = release_fetch.user_bin() / ("cloudflared.exe" if os.name == "nt" else "cloudflared")
    if not ours.is_file():
        return {"tool": "cloudflared", "action": "not installed"}
    installed = installed_version(str(ours))
    try:
        release = release_fetch.latest("cloudflare/cloudflared", release_fetch.cloudflared_asset())
    except release_fetch.FetchError as exc:
        return {"tool": "cloudflared", "action": "check failed", "installed": installed, "output": str(exc)[:300]}
    if not is_newer(release.tag, installed):
        return {"tool": "cloudflared", "action": "none", "installed": installed, "latest": release.tag}
    try:
        data = release_fetch.download(release)
        if release.asset.endswith(".tgz"):
            data = release_fetch.unpack_tgz(data, "cloudflared")
        release_fetch.place(data, ours.name, ours.parent)
    except (release_fetch.FetchError, OSError) as exc:
        return {"tool": "cloudflared", "action": "upgrade failed", "installed": installed, "output": str(exc)[:500]}
    return {"tool": "cloudflared", "action": "upgraded", "installed": installed, "latest": release.tag,
            "installed_after": installed_version(str(ours))}


def run_check(state_path: Path, *, force: bool = False, now: float | None = None) -> dict[str, Any]:
    """One check-and-upgrade pass. Skipped when the last one was less than a day ago unless forced."""
    now = time.time() if now is None else now
    state: dict[str, Any] = {}
    with contextlib.suppress(OSError, ValueError):
        state = json.loads(state_path.read_text(encoding="utf-8"))
    if not force and now - float(state.get("checked_at", 0)) < check_every_s():
        return {"skipped": True, "reason": "checked recently", **state}

    results = [
        _update_one("graphify", "graphify", latest_pypi(GRAPHIFY_PACKAGE),
                    ["uv", "tool", "upgrade", GRAPHIFY_PACKAGE]),
        _update_one("aislop", "aislop", latest_npm(AISLOP_PACKAGE),
                    ["npm", "install", "-g", f"{AISLOP_PACKAGE}@latest"]),
        _update_one("yt-dlp", _ytdlp_version, latest_pypi(YTDLP_PACKAGE), _pip_upgrade("yt-dlp[default]")),
        _update_one("hyperframes", "hyperframes", latest_npm(HYPERFRAMES_PACKAGE),
                    ["npm", "install", "-g", f"{HYPERFRAMES_PACKAGE}@latest"]),
        # The motlab skills in skills follow upstream releases; the engine has to keep up with them.
        _update_one("motlab", _motlab_version, latest_npm(MOTLAB_PACKAGE),
                    ["npm", "install", "-g", f"{MOTLAB_PACKAGE}@latest"]),
        # The same for forma: its skill moves with upstream, the 3D engine has to keep up.
        _update_one("forma", "forma", latest_npm(FORMA_PACKAGE), ["npm", "install", "-g", f"{FORMA_PACKAGE}@latest"]),
        # YouTube, Reddit, X and the other platforms change often; Agent Reach follows them.
        _update_agent_reach(),
        # Cloudflare changes the quick-tunnel protocol now and then; an old cloudflared stops getting links.
        _update_cloudflared(),
    ]
    out = {"checked_at": now, "results": results}
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    except OSError as exc:
        logger.debug(f"[tools] Could not save update state: {exc}")
    for item in results:
        if item["action"] in {"upgraded", "upgrade failed"}:
            logger.info(f"[tools] {item['tool']}: {item['action']} ({item.get('installed')} -> {item.get('installed_after', item.get('latest'))})")
    return out


def start_background(state_path: Path) -> bool:
    """Start the daily check in a daemon thread. Returns False when disabled or already started."""
    global _started_once
    if not enabled():
        return False
    with _started:
        if _started_once:
            return False
        _started_once = True

    def _worker() -> None:
        from brain.utils import online

        # While the app runs: every few minutes, see whether a check is due (12 hours by default) and the network
        # answers. Offline, nothing is tried and nothing is recorded, so the check runs as soon as it is back.
        while True:
            try:
                if check_every_s() > 0 and online.is_online():
                    run_check(state_path)
            except Exception as exc:  # noqa: BLE001 - a failed update must never stop the server
                logger.warning(f"[tools] auto-update check failed: {exc}")
            time.sleep(online.RETRY_OFFLINE_S)

    threading.Thread(target=_worker, name="tool-auto-update", daemon=True).start()
    return True


__all__ = ["enabled", "is_newer", "run_check", "start_background", "installed_version"]
