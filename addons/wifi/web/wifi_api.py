"""The Wi-Fi page's API: a checked proxy to wifid, the Rust daemon that keeps reading the home router.

wifid listens on loopback only and wants its key (a file in the add-on's data folder) on every call, so a web
page in the browser cannot reach it directly. Every change is validated here first and again in wifid, which
reads the router back afterwards and says whether the change really landed.

``start()`` (called once when the server starts) makes sure wifid runs and sends the important news to Telegram:
a device seen for the first time, the internet going down or coming back, a weak fiber signal.
``WIFI_TELEGRAM=off`` keeps those messages off.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Literal

import httpx
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from addons.wifi import service

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/wifi", tags=["wifi"])

NOTIFY_KINDS = {"new_device", "internet_down", "internet_up", "optic_low"}
NOTIFY_EVERY_S = 20
MAC = r"^[0-9A-Fa-f]{2}([:-][0-9A-Fa-f]{2}){5}$"
_started_at = 0.0


def _config() -> tuple[str, str]:
    """wifid's address and key. The key file is made by wifid on its first start."""
    folder = service.data_dir()
    listen = os.getenv("WIFI_LISTEN", "").strip() or "127.0.0.1:8766"
    if not os.getenv("WIFI_LISTEN", "").strip():
        with contextlib.suppress(OSError, ValueError):
            listen = json.loads((folder / "config.json").read_text(encoding="utf-8")).get("listen") or listen
    try:
        key = (folder / "key").read_text(encoding="utf-8").strip()
    except OSError:
        key = ""
    return f"http://{listen}", key


async def _call(method: str, path: str, *, body: dict[str, Any] | None = None, timeout: float = 8.0,
                start: bool = True) -> tuple[int, Any]:
    base, key = _config()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            reply = await client.request(method, base + path, json=body, headers={"X-Wifi-Key": key})
    except httpx.ConnectError:
        if not start:
            raise HTTPException(503, "Layanan Wi-Fi (wifid) belum jalan.") from None
        how = await asyncio.to_thread(service.start)
        await asyncio.sleep(2.5)
        if how not in ("systemd", "child"):
            raise HTTPException(503, f"Layanan Wi-Fi (wifid) belum jalan: {how}") from None
        return await _call(method, path, body=body, timeout=timeout, start=False)
    except httpx.TimeoutException:
        raise HTTPException(504, "Router lama menjawab. Coba lagi sebentar.") from None
    except httpx.HTTPError as exc:
        raise HTTPException(502, f"Layanan Wi-Fi tidak bisa dihubungi ({type(exc).__name__}).") from None
    if reply.status_code == 401:
        # The key file changed under a running daemon (rebuilt data folder): restart it once.
        raise HTTPException(503, "Kunci layanan Wi-Fi tidak cocok. Restart layanannya: systemctl --user restart squidwings-wifi")
    try:
        return reply.status_code, reply.json()
    except ValueError:
        raise HTTPException(502, "Layanan Wi-Fi menjawab sesuatu yang tidak bisa dibaca.") from None


@router.get("/status")
async def status() -> Any:
    _, data = await _call("GET", "/status")
    return data


@router.get("/history")
async def history() -> Any:
    _, data = await _call("GET", "/history")
    return data


@router.get("/events")
async def events(after: int = Query(0, ge=0)) -> Any:
    _, data = await _call("GET", f"/events?after={after}")
    return data


@router.get("/plan")
async def plan() -> Any:
    _, data = await _call("GET", "/plan")
    return data


@router.post("/scan")
async def scan() -> Any:
    _, data = await _call("POST", "/scan", body={}, timeout=45)
    return data


class Action(BaseModel):
    """One change. Fields beyond the kind's own are ignored by wifid."""

    kind: Literal["block", "unblock", "rename", "wifi", "radio", "advanced", "optimize", "reboot", "relogin", "refresh"]
    mac: str | None = Field(default=None, pattern=MAC)
    minutes: int | None = Field(default=None, ge=0, le=60 * 24 * 30)
    name: str | None = Field(default=None, max_length=32)
    band: Literal["2g", "5g"] | None = None
    ssid: str | None = Field(default=None, min_length=1, max_length=32)
    password: str | None = Field(default=None, min_length=8, max_length=64)
    enabled: bool | None = None
    visible: bool | None = None
    security: Literal["wpa2-psk", "wpa/wpa2-psk", "wpa2/wpa3-psk"] | None = None
    isolation: bool | None = None
    max_clients: int | None = Field(default=None, ge=1, le=64)
    channel: int | None = Field(default=None, ge=0, le=165)
    width: int | None = Field(default=None, ge=0, le=3)
    power: Literal[100, 80, 60, 40, 20] | None = None
    standard: Literal["11b", "11g", "11n", "11bg", "11gn", "11bgn", "11a", "11na", "11ac"] | None = None
    confirm: str | None = Field(default=None, max_length=16)


_NEEDS = {"block": ("mac",), "unblock": ("mac",), "rename": ("mac", "name"), "wifi": ("band",),
          "radio": ("band", "enabled"), "advanced": ("band",), "reboot": ("confirm",)}


@router.post("/action")
async def action(change: Action) -> Any:
    missing = [f for f in _NEEDS.get(change.kind, ()) if getattr(change, f) is None]
    if missing:
        raise HTTPException(422, f"Kurang isian: {', '.join(missing)}.")
    body = change.model_dump(exclude_none=True)
    if body.get("mac"):
        body["mac"] = body["mac"].upper().replace("-", ":")
    if change.kind in ("wifi", "advanced") and len(body) <= 2:
        raise HTTPException(422, "Tidak ada yang diubah.")
    # optimize may change both bands, each read back after the radio reloads
    code, data = await _call("POST", "/action", body=body, timeout=300 if change.kind == "optimize" else 120)
    if code != 200:
        raise HTTPException(409, data.get("message") if isinstance(data, dict) else "Perubahan gagal.")
    return data


# ── Telegram: the news worth a message ──────────────────────────────────

def _notify_file() -> Path:
    return service.data_dir() / "telegram.json"


def _message(event: dict[str, Any]) -> str:
    icon = {"new_device": "🆕", "internet_down": "🔴", "internet_up": "🟢", "optic_low": "⚠️"}.get(event.get("kind", ""), "•")
    when = time.strftime("%H:%M", time.localtime(int(event.get("t") or time.time())))
    return f"{icon} Wi-Fi rumah, {when}\n{event.get('text', '')}"


async def _notify_loop() -> None:
    from brain.agent.team_outputs import OutputError, send_telegram

    try:
        last = int(json.loads(_notify_file().read_text(encoding="utf-8")).get("last", -1))
    except (OSError, ValueError):
        last = -1
    while True:
        try:
            code, data = await _call("GET", f"/events?after={max(last, 0)}", start=last < 0)
            if code == 200 and isinstance(data, dict):
                if last < 0:
                    last = int(data.get("last") or 0)     # first run: no replay of old history
                for event in data.get("events") or []:
                    last = max(last, int(event.get("id") or 0))
                    fresh = time.time() - float(event.get("t") or 0) < 15 * 60
                    if event.get("kind") in NOTIFY_KINDS and fresh:
                        try:
                            await send_telegram(_message(event))
                        except OutputError as exc:
                            logger.info(f"[wifi] Telegram not sent: {exc}")
                _notify_file().write_text(json.dumps({"last": last}), encoding="utf-8")
        except HTTPException as exc:
            logger.debug(f"[wifi] events not read: {exc.detail}")
        except Exception as exc:  # noqa: BLE001 - the loop must outlive one bad round
            logger.warning(f"[wifi] notify round failed: {exc}")
        await asyncio.sleep(NOTIFY_EVERY_S)


_tasks: set[asyncio.Task[None]] = set()


def start() -> None:
    """Called once at server start: the daemon up, then the Telegram notices."""
    global _started_at
    _started_at = time.time()
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return
    if os.getenv("WIFI_TELEGRAM", "on").strip().lower() not in {"0", "off", "false", "no"}:
        task = asyncio.create_task(_notify_loop())
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)
