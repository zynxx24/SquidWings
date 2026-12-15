"""
brain.utils.tunnel: Cloudflare quick tunnels (trycloudflare.com) to the web UI, for the phone.

A quick tunnel's address is new every time cloudflared starts. So the address the owner uses is
kept by its own process, ``main.py tunnel`` (the ``squidwings-tunnel`` service): it keeps one
cloudflared running for the gateway port, writes the address to ``<user data>/tunnel/link.json``,
and sends it to Telegram only when it changed. The web server (``main.py web --tunnel``) adopts
that address instead of opening a tunnel of its own, so restarting the app after an update keeps
the same link. Without the keeper running, the web server opens its own tunnel as before.
"""

from __future__ import annotations

import atexit
import contextlib
import functools
import json
import os
import re
import shutil
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from brain.utils.logger import get_logger

logger = get_logger(__name__)

_GLOBAL_TUNNEL: CloudflareTunnel | None = None

# What cloudflared logs once Cloudflare has removed a quick tunnel: it keeps retrying, the address is gone.
_GONE = "Unauthorized: Tunnel not found"
_CONNECTED = "Registered tunnel connection"


def link_gone(log: Path | None) -> bool:
    """Cloudflare removed this quick tunnel: cloudflared runs on, but its address no longer resolves."""
    if log is None:
        return False
    try:
        with log.open("rb") as handle:
            handle.seek(max(0, handle.seek(0, os.SEEK_END) - 8192))
            tail = handle.read().decode("utf-8", errors="ignore")
    except OSError:
        return False
    return tail.count(_GONE, tail.rfind(_CONNECTED) + 1) >= 3


def find_cloudflared_binary() -> Path | None:
    """Find cloudflared executable in PATH or standard user directories."""
    # 1. System PATH
    found = shutil.which("cloudflared")
    if found:
        return Path(found)

    # 2. Known standard paths (cloudflared.exe on Windows, where download_cloudflared puts it)
    name = "cloudflared.exe" if os.name == "nt" else "cloudflared"
    candidates = [
        Path.home() / ".local" / "bin" / name,
        Path("/usr/local/bin/cloudflared"),
        Path("/usr/bin/cloudflared"),
        Path.home() / "bin" / name,
        Path.cwd() / name,
    ]
    for c in candidates:
        if c.exists() and os.access(c, os.X_OK):
            return c

    return None


def download_cloudflared() -> Path | None:
    """The official cloudflared in ~/.local/bin (cloudflared.exe on Windows; macOS too), fetched from its GitHub
    release and kept only when its SHA-256 matches the one GitHub lists. Never needs sudo."""
    from brain.utils import release_fetch

    try:
        path, tag = release_fetch.install_cloudflared()
    except (release_fetch.FetchError, OSError) as exc:
        logger.error(f"[tunnel] cloudflared could not be fetched: {exc}")
        return None
    logger.info(f"[tunnel] cloudflared {tag} placed at {path} (SHA-256 checked)")
    return path


class CloudflareTunnel:
    """Manages a quick Cloudflare Tunnel process."""

    def __init__(self, port: int, host: str = "127.0.0.1", *, log_file: Path | None = None, primary: bool = True) -> None:
        """``primary`` is the tunnel for the agent's own page; a preview of a dev server is not."""
        self.port = port
        self.host = host
        self.primary = primary
        self.process: subprocess.Popen[str] | None = None
        self.public_url: str | None = None
        self.last_error: str | None = None
        self._log_file: Path | None = log_file

    def start(self, timeout: float = 20.0) -> str | None:
        """Start the tunnel and wait up to timeout seconds for public URL."""
        global _GLOBAL_TUNNEL
        cf_bin = find_cloudflared_binary()
        if not cf_bin:
            logger.info("[tunnel] cloudflared not found, attempting auto-download...")
            cf_bin = download_cloudflared()

        if not cf_bin:
            logger.error("[tunnel] cloudflared binary could not be found or downloaded.")
            return None

        if self._log_file is None:
            from brain.config.paths import log_file

            # Never the keeper's log for this port (_log_for): each cloudflared takes the first address in its log,
            # and with one file for two the keeper once announced the web app's tunnel as its own.
            self._log_file = log_file(f"tunnel-app-{self.port}.log")
        target_url = f"http://{self.host}:{self.port}"

        cmd = [
            str(cf_bin),
            "tunnel",
            "--url",
            target_url,
            "--no-autoupdate",
        ]

        logger.info(f"[tunnel] Launching Cloudflare Tunnel to {target_url}...")
        try:
            with open(self._log_file, "w", encoding="utf-8") as log_f:
                self.process = subprocess.Popen(
                    cmd,
                    stdout=log_f,
                    stderr=subprocess.STDOUT,
                    text=True,
                )
        except Exception as e:
            logger.error(f"[tunnel] Failed to start cloudflared process: {e}")
            return None

        if self.primary:
            _GLOBAL_TUNNEL = self
        atexit.register(self.stop)

        # Poll for URL in log file
        start_t = time.time()
        url_regex = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
        while time.time() - start_t < timeout:
            if self.process.poll() is not None:
                logger.error(f"[tunnel] cloudflared process exited unexpectedly with code {self.process.returncode}")
                break

            if self._log_file.exists():
                try:
                    content = self._log_file.read_text(encoding="utf-8", errors="ignore")
                    m = url_regex.search(content)
                    if m:
                        self.public_url = m.group(0)
                        logger.info(f"[tunnel] Cloudflare Tunnel online: {self.public_url}")
                        return self.public_url
                except Exception:
                    pass

            time.sleep(0.4)

        if not self.public_url:
            self._read_failure()
            logger.warning(f"[tunnel] Tunnel started but public URL not detected within timeout. Check {self._log_file}")

        return self.public_url

    def _read_failure(self) -> None:
        """Remember the last error line of this tunnel's log so the CLI can show it."""
        if self._log_file is None:
            return
        try:
            lines = [ln.strip() for ln in self._log_file.read_text(encoding="utf-8", errors="ignore").splitlines()]
        except Exception:
            return
        for ln in reversed(lines):
            if "failed" in ln.lower() or " ERR " in ln:
                self.last_error = ln[:200]
                return

    def gone(self) -> bool:
        return link_gone(self._log_file)

    def stop(self) -> None:
        """Stop the tunnel process cleanly."""
        global _GLOBAL_TUNNEL
        if self.process:
            logger.info("[tunnel] Stopping Cloudflare Tunnel...")
            try:
                self.process.terminate()
                try:
                    self.process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.process.kill()
            except Exception as e:
                logger.debug(f"[tunnel] Error stopping process: {e}")
            self.process = None

        if _GLOBAL_TUNNEL is self:
            _GLOBAL_TUNNEL = None


def get_current_tunnel() -> CloudflareTunnel | None:
    """Get the currently active Cloudflare tunnel instance."""
    return _GLOBAL_TUNNEL


def get_public_url() -> str | None:
    """The public address: this process's own tunnel, else the kept one it adopted."""
    if _GLOBAL_TUNNEL:
        return None if _GLOBAL_TUNNEL.gone() else _GLOBAL_TUNNEL.public_url
    if _ADOPTED_PORT is not None:
        return kept_link(_ADOPTED_PORT, wait=0)
    return None


def link_active() -> bool:
    """A public address is up now (own tunnel running, or the kept one alive)."""
    if _GLOBAL_TUNNEL is not None:
        process = _GLOBAL_TUNNEL.process
        return bool(_GLOBAL_TUNNEL.public_url and process and process.poll() is None and not _GLOBAL_TUNNEL.gone())
    return _ADOPTED_PORT is not None and kept_link(_ADOPTED_PORT, wait=0) is not None


# ── The kept link: one cloudflared outliving app restarts (main.py tunnel) ──────

_ADOPTED_PORT: int | None = None
CHECK_EVERY_S = 5.0
ANNOUNCE_RETRY_S = 60.0


GATEWAY_PORT = 8080


def link_file(port: int = GATEWAY_PORT) -> Path:
    """One file per port, so a second link (the game's own port) never replaces the app's link."""
    from brain.config.paths import user_data_root

    return user_data_root() / "tunnel" / ("link.json" if port == GATEWAY_PORT else f"link-{port}.json")


def _log_for(port: int) -> Path:
    """One cloudflared log per port, so one tunnel's log never speaks for another."""
    from brain.config.paths import log_file

    return log_file("tunnel.log" if port == GATEWAY_PORT else f"tunnel-{port}.log")


def _read_state(port: int) -> dict[str, Any]:
    try:
        data = json.loads(link_file(port).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_state(state: dict[str, Any]) -> None:
    path = link_file(state["port"])
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state), encoding="utf-8")
    tmp.replace(path)


def _alive(pid: Any) -> bool:
    from brain.utils.platform_compat import process_alive

    return isinstance(pid, int) and pid > 0 and process_alive(pid)


def _cloudflared_alive(pid: Any) -> bool:
    """``pid`` is still a cloudflared, not another process that got its number after it stopped."""
    if not _alive(pid):
        return False
    cmdline = Path(f"/proc/{pid}/cmdline")
    if not cmdline.parent.exists():          # no /proc (Windows, macOS): the pid check is all there is
        return True
    try:
        return b"cloudflared" in cmdline.read_bytes()
    except OSError:
        return False


def kept_link(port: int, wait: float = 30.0) -> str | None:
    """The kept address for ``port`` while its keeper runs, waiting up to ``wait`` seconds when the keeper
    is still opening it. None when no keeper runs for this port."""
    deadline = time.monotonic() + wait
    while True:
        state = _read_state(port)
        if state.get("port") != port or not _alive(state.get("keeper_pid")):
            return None
        url = state.get("url")
        if isinstance(url, str) and url and _cloudflared_alive(state.get("cloudflared_pid")) and not link_gone(_log_for(port)):
            return url
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.5)


def keeper_running(port: int) -> bool:
    """A keeper (``main.py tunnel``) runs for ``port``, whether or not its address is up yet."""
    state = _read_state(port)
    return state.get("port") == port and _alive(state.get("keeper_pid"))


def adopt(port: int, wait: float = 30.0) -> str | None:
    """Use the kept address for ``port`` in this process (``get_public_url``), when there is one.

    A keeper that runs without an address yet (at boot it waits for the network) is adopted too: the address shows
    in ``get_public_url`` once it is there, and the keeper sends it to Telegram. A second tunnel of the app's own next
    to it would send another address, one that dies when the app restarts.
    """
    global _ADOPTED_PORT
    url = kept_link(port, wait)
    _ADOPTED_PORT = port if url or keeper_running(port) else None
    return url


def adopted() -> bool:
    """This process uses a keeper's link (``adopt``) instead of a tunnel of its own."""
    return _ADOPTED_PORT is not None


def keep(port: int, announce: Callable[[str], bool], *, sleep: Callable[[float], None] = time.sleep,
         rounds: int | None = None) -> None:
    """Keep a cloudflared open to ``port``; send the address with ``announce`` only when it is new.

    When cloudflared stops (network gone, killed), or Cloudflare removes its tunnel, a new one starts after a
    short pause and its new address is announced. ``rounds`` limits the restarts (tests); None runs until stopped.
    """
    log = _log_for(port)
    previous = _read_state(port)
    state: dict[str, Any] = {"port": port, "keeper_pid": os.getpid(), "url": None, "cloudflared_pid": None,
                             "announced": previous.get("announced")}
    url = previous.get("url")
    if previous.get("port") == port and isinstance(url, str) and url and _cloudflared_alive(previous.get("cloudflared_pid")):
        # A cloudflared still runs from before this keeper (an earlier keeper, or one handed over from the
        # app): keep its address instead of opening a new one.
        state.update(url=url, cloudflared_pid=previous["cloudflared_pid"], since=previous.get("since"))
    _write_state(state)
    done = 0
    try:
        if state["url"]:
            logger.info(f"[tunnel] keeping the running link: {state['url']}")
            pid = state["cloudflared_pid"]
            _watch(state, announce, sleep, lambda: _cloudflared_alive(pid) and not link_gone(log))
            logger.warning("[tunnel] the adopted link stopped working; opening a new one")
            if _cloudflared_alive(pid):        # still running a removed tunnel: only this process goes
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGTERM)
            state.update(url=None, cloudflared_pid=None)
            _write_state(state)
        while rounds is None or done < rounds:
            done += 1
            tunnel = CloudflareTunnel(port=port, log_file=log, primary=False)
            url = tunnel.start(timeout=60.0)
            if url and tunnel.process is not None:
                state.update(url=url, cloudflared_pid=tunnel.process.pid, since=time.time())
                _write_state(state)
                logger.info(f"[tunnel] kept link: {url}")
                _watch(state, announce, sleep, functools.partial(_running, tunnel))
                logger.warning("[tunnel] the link stopped working; opening a new one")
            else:
                logger.warning(f"[tunnel] no link yet: {tunnel.last_error or 'see tunnel.log'}")
            tunnel.stop()
            state.update(url=None, cloudflared_pid=None)
            _write_state(state)
            sleep(10.0)
    finally:
        if not _cloudflared_alive(state.get("cloudflared_pid")):
            state.update(url=None, cloudflared_pid=None)
        state["keeper_pid"] = None     # a cloudflared outside this service stays adoptable by the next keeper
        _write_state(state)


def _running(tunnel: CloudflareTunnel) -> bool:
    return tunnel.process is not None and tunnel.process.poll() is None and not tunnel.gone()


def _watch(state: dict[str, Any], announce: Callable[[str], bool], sleep: Callable[[float], None],
           running: Callable[[], bool]) -> None:
    """Wait while the link's cloudflared runs, sending the address until Telegram took it."""
    last_try = 0.0
    while running():
        url = state["url"]
        if state.get("announced") != url and time.monotonic() - last_try >= ANNOUNCE_RETRY_S:
            last_try = time.monotonic()
            if announce(url):
                state["announced"] = url
                _write_state(state)
        sleep(CHECK_EVERY_S)


def announce(public_url: str) -> bool:
    """Send the address to the owner's Telegram with a button that opens it inside Telegram (a Mini App) and
    one for the browser, and point the bot's menu button at it. True when sent, or when sending is switched off
    (TELEGRAM_ACCESS_LINK=0); False when Telegram could not be reached."""
    if os.getenv("TELEGRAM_ACCESS_LINK", "1").strip().lower() in {"0", "false", "no", "off"}:
        return True
    import asyncio

    import httpx

    from brain.agent.team_outputs import OutputError, send_rich
    from brain.security import access_gate
    from brain.utils import telegram_webview

    pin = access_gate.required()
    link = f"{public_url.rstrip('/')}/access/link/{access_gate.link_token()}" if pin else public_url

    async def send() -> None:
        await send_rich([telegram_webview.announce_text(public_url, pin)],
                        buttons=telegram_webview.announce_buttons(link))
        # The menu button lasts longer than a login link, so it opens the address itself.
        await telegram_webview.set_menu(public_url)

    try:
        asyncio.run(send())
    except (OutputError, httpx.HTTPError, RuntimeError) as exc:
        logger.warning(f"[tunnel] Could not send the link to Telegram: {exc}")
        return False
    logger.info("[tunnel] Link sent to Telegram")
    return True
