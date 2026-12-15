"""
web.server — FastAPI web server for Agent Router GUI.

Provides REST + WebSocket endpoints for the agent:
- WebSocket /ws/chat — Streaming chat
- GET /api/models — List models
- GET /api/health — Health check
- GET /api/session/{id}/stats — Session stats
- POST /api/model/select — Select override model
- Static file serving for the frontend
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import importlib
import inspect
import io
import json
import os
import secrets
import shutil
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from brain.agent import session_stack
from brain.agent.group_chat import GroupChat, GroupStore
from brain.agent.orchestrator import Orchestrator
from brain.agent.team_orchestrator import TeamOrchestrator, TeamStore
from brain.browser import session as browser_session
from brain.config import paths
from brain.config.constants import upload_limit_bytes
from brain.config.settings import get_settings
from brain.model.router.groups import group_of, provider_labels
from brain.model.settings.model_picker import is_chat_model
from brain.security import access_gate, sandbox
from brain.security.headers import LOOPBACK_FRAMES, csp_with, embeddable_headers, shell_headers
from brain.security.rate_guard import Limit as RateLimit
from brain.security.rate_guard import RateGuard, RateLimitExceeded
from brain.security.web_access import (
    WebSecurityMiddleware,
    is_local_request,
    is_loopback_host,
    set_public_mode,
)
from brain.utils import (
    cache,
    chat_widgets,
    daily_brief,
    file_history,
    local_ocr,
    preview,
    quick_actions,
    rust_core,
    rust_worker,
    shared_files,
    web_terminal,
)
from brain.utils.extract import (
    DOCUMENT_SUFFIXES,
    UNREADABLE,
    Extracted,
    extract,
    has_text,
    intent_of,
    save_images,
)
from brain.utils.extract import Image as ExtractedImage
from brain.utils.helpers import format_tokens, generate_session_id, is_valid_session_id
from brain.utils.logger import get_logger
from brain.utils.markdown_compact import compact_markdown, fit_markdown
from brain.utils.session_names import quick_title
from brain.utils.workspace_context import (
    forget_session_folder,
    name_session_folder,
    reserve_session_name,
    session_workspace,
)
from tools.code_intel import quality_tools
from web import live_turns, pending_uploads
from web.asset_version import AssetVersions
from web.data_api import router as data_router
from web.db_api import router as db_router
from web.group_api import router as group_router
from web.live_socket import router as live_router
from web.team_api import pages_router as team_pages_router
from web.team_api import router as team_router
from web.unhandled import UnhandledErrors

logger = get_logger(__name__)

# ─── Global State ────────────────────────────────────────────────────
_orchestrator: Orchestrator | None = None
_override_models: dict[str, str] = {}  # session_id → model_id


async def shutdown_event() -> None:
    """Clean up on shutdown."""
    global _orchestrator
    if app.state.group_chat:
        await app.state.group_chat.close()
        app.state.group_chat = None
    if app.state.team_orchestrator:
        await app.state.team_orchestrator.close()
        app.state.team_orchestrator = None
    if _orchestrator:
        await _orchestrator.close()
        _orchestrator = None
    browser_session.close_all()     # the assistant's Chrome windows; saved logins and sessions stay on disk
    logger.info("[web] Server shutdown complete")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """FastAPI lifespan context manager for startup and shutdown."""
    # Build the shared backend at startup instead of on first request. The team
    # canvas streams runs through the same orchestrator, so a lazy build left
    # ``app.state.team_orchestrator`` as ``None`` for any team request that
    # arrived before the first chat call (the 500 on ``None.store``).
    try:
        get_orchestrator()
    except Exception as exc:  # pragma: no cover - defensive
        logger.warning(f"[web] eager orchestrator init failed: {exc}")
    # The Rust worker (Office documents, file search, web pages) is built now if missing or older
    # than its sources.
    rust_worker.warm()
    # The in-process Rust core (brain/ ported to Rust, fase 11) likewise.
    rust_core.warm()
    # The recovery catalog (600+ patterns) compiles off the loop, so the first failed tool call does not wait for it.
    from brain.harness import recovery

    asyncio.get_running_loop().run_in_executor(None, recovery.catalog)
    # Endpoints in .env move to the Router page once; from then on they are managed there.
    try:
        from brain.model.router.store import get_store

        imported = get_store().import_env() if os.getenv("ROUTER_IMPORT_ENV", "1").strip() != "0" else []
        if imported:
            logger.info(f"[web] imported {len(imported)} provider(s) from .env into the Router page")
    except Exception as exc:  # noqa: BLE001 - a broken store must not stop the server
        logger.warning(f"[web] .env import into the Router page failed: {exc}")
    # Folders from before "[web] <title>" naming get their names (once; nothing runs in them yet).
    try:
        renamed = await asyncio.to_thread(_name_old_folders)
        if app.state.team_orchestrator:
            renamed += await asyncio.to_thread(app.state.team_orchestrator.name_old_folders)
        if renamed:
            logger.info(f"[web] named {renamed} old session folder(s) [web]/[team] <title>")
    except Exception as exc:  # noqa: BLE001 - naming is cosmetic
        logger.warning(f"[web] naming old folders failed: {exc}")
    # Daily, in the background: keeps graphify and aislop on their latest release.
    from tools.code_intel import tool_updates

    tool_updates.start_background(get_settings().project_root / ".agent_memory" / "tool_updates.json")
    # Skills from GitHub: clone what is missing, pull daily, link the chosen ones into Claude Code.
    from skills import sources as skill_sources

    skill_sources.start_background()
    # Add-ons with their own upstream data (the OSINT add-on's site database) follow it the same way.
    from addons import manager as addon_manager

    addon_manager.start_background()
    # Teams validate models against the registry, which is empty until the first
    # sync. In the background: a slow provider must not delay startup.
    sync_task = asyncio.create_task(_startup_sync())
    refresh_task = asyncio.create_task(_model_refresh_loop())
    brief_task = asyncio.create_task(_brief_loop())
    if app.state.team_orchestrator:
        app.state.team_orchestrator.start_scheduler()
    if app.state.group_chat:
        app.state.group_chat.ensure_examples()
    web_terminal.enable(True)
    _start_addon_pages()
    yield
    web_terminal.close_all()
    preview.close_all()
    sync_task.cancel()
    refresh_task.cancel()
    brief_task.cancel()
    await shutdown_event()


# ─── App Setup ───────────────────────────────────────────────────────
app = FastAPI(
    title="Agent Router",
    description="Multi-Model AI Agent with Web GUI",
    version="1.0.0",
    lifespan=lifespan,
)
app.state.team_orchestrator = None
app.state.group_chat = None

# The team canvas is a development-optional feature: it is not mounted at all
# when disabled, so the endpoints 404 instead of leaking a half-wired surface.
# Menu cepat: the action list and the auto menu of the chat (web/quick_api.py).
from web.browser_api import router as browser_router  # noqa: E402 - the digital assistant's login form
from web.quick_api import router as quick_router  # noqa: E402 - next to the other routers it joins

app.include_router(quick_router)
app.include_router(live_router)
app.include_router(db_router)
app.include_router(browser_router)

_TEAMS_ENABLED = get_settings().teams_enabled
if _TEAMS_ENABLED:
    app.include_router(team_router)
    app.include_router(team_pages_router)
    app.include_router(data_router)
    app.include_router(group_router)

# Trading: the MT5 panel, the MT4 EA bridge and the quant API. They are mounted only when the
# trading module's files are all present; without them there are no trading routes at all.
# The MT5 order endpoints stay closed unless MT5_TRADE_TOKEN is set.
from brain.config.edition import (  # noqa: E402
    ENTERPRISE_NOTE,
    STUDIO_NOTE,
    addon_enabled,
    edition,
    studio_enabled,
    studio_module,
    trading_enabled,
)
from brain.config.edition import pages as addon_pages  # noqa: E402

if trading_enabled():
    from addons.trading.web.lab_api import router as lab_router
    from addons.trading.web.mt4_bridge import router as mt4_router
    from addons.trading.web.mt5_api import router as mt5_router
    from addons.trading.web.quant_api import router as quant_router

    app.include_router(mt5_router)
    app.include_router(mt4_router)
    app.include_router(quant_router)
    app.include_router(lab_router)
    from addons.trading.web.proxy import TradingServerProxy

    # Added before WebSecurityMiddleware, so it runs inside it: host, rate limit and access PIN come first.
    app.add_middleware(TradingServerProxy)
from web.router_api import router as model_router_api  # noqa: E402


def _router_models_sink(provider_id: str, models: list[dict[str, Any]] | None) -> int:
    """Put a Router-page provider's freshly fetched models in the registry, and drop the ones it no longer lists."""
    registry = get_orchestrator().registry
    keep = {m["id"] for m in models or []}
    pinned: set[str] = getattr(registry, "_static_ids", set())
    for model in list(registry.get_all()):
        if model.provider == provider_id and model.id not in keep and model.id not in pinned:
            registry.unregister(model.id)
    if models:
        registry.register_from_api_models(models)
    return len(models or [])


from brain.model.router import sync as _router_sync  # noqa: E402

_router_sync.set_registry_sink(_router_models_sink)

app.include_router(model_router_api)
if studio_enabled():   # optional module: the video Studio
    from addons.studio.web.studio_api import router as studio_router

    app.include_router(studio_router)
studio_context = studio_module("addons.studio.studio_context")
if addon_enabled("ide"):   # optional module: the IDE for the projects the AI made
    from addons.ide.web.ide_api import router as ide_router

    app.include_router(ide_router)


def _hook(spec: str) -> Any:
    module, attr = spec.split(":")
    return getattr(importlib.import_module(module), attr)


# Add-ons that bring their own page (addon.json "page"): their API, files, startup and menu entry come from the
# add-on itself, so a local add-on needs no code here. One that fails to load is left out, not the server.
ADDON_PAGES: list[dict[str, Any]] = []
for _spec in addon_pages():
    try:
        if _spec["api"]:
            app.include_router(_hook(_spec["api"]))
        ADDON_PAGES.append(_spec)
    except Exception as exc:  # noqa: BLE001 - one broken add-on must not stop the server
        logger.warning(f"[web] add-on page {_spec['name']} not loaded: {exc}")


def _start_addon_pages() -> None:
    for spec in ADDON_PAGES:
        if spec["start"]:
            try:
                _hook(spec["start"])()
            except Exception as exc:  # noqa: BLE001
                logger.warning(f"[web] add-on {spec['name']} did not start: {exc}")


def _csv(value: str) -> tuple[str, ...]:
    return tuple(item.strip() for item in value.split(",") if item.strip())


_settings = get_settings()
_allowed_origins = _csv(_settings.web_allowed_origins)

# The agent can run tools, so the web edge fails closed: this import is not
# wrapped, and a server that cannot load it must not start.
app.add_middleware(
    WebSecurityMiddleware,
    max_users=_settings.web_max_users,
    allowed_origins=_allowed_origins,
    allowed_hosts=_csv(_settings.web_allowed_hosts),
    requests_per_minute=_settings.web_rate_limit_rpm,
)
if _allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(_allowed_origins),
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# An uncaught error answers 500 on an open connection (the gateway reuses it). Added before the security
# headers, so it runs inside them.
app.add_middleware(UnhandledErrors)

# Security headers (CSP, X-Frame-Options, HSTS, nosniff, referrer-policy).
# Imported lazily so the web layer still boots if the security package is
# unavailable; a failure is logged rather than fatal.
try:
    from brain.security.headers import SecurityHeadersMiddleware

    app.add_middleware(SecurityHeadersMiddleware)
except Exception as _sec_exc:  # pragma: no cover - defensive
    logger.warning(f"[web] security headers middleware unavailable: {_sec_exc}")


def open_to_public() -> None:
    """Prepare for access from other machines: they need the access PIN (made now if there is none).

    With no working sandbox, commands would run on this machine itself, so the tools that run commands are
    switched off for public use as a second line behind the PIN.
    """
    set_public_mode(True)
    if not access_gate.required():
        logger.warning("[web] REMOTE_PIN=off: anyone with the address can use the agent, no PIN is asked")
    else:
        fresh = access_gate.ensure_pin()
        if fresh:
            print(f"\n  PIN akses jarak jauh: {fresh}  (simpan; ganti dari komputer ini lewat PUT /api/access/pin)\n",
                  flush=True)
        logger.info("[web] Remote access needs the access PIN (/access)")
    try:
        backend = sandbox.active_backend()
    except sandbox.SandboxError:
        backend = sandbox.BACKEND_NONE
    if backend == sandbox.BACKEND_NONE:
        disabled = {name for name in os.getenv("AGENT_DISABLED_TOOLS", "").split(",") if name}
        os.environ["AGENT_DISABLED_TOOLS"] = ",".join(disabled | {"execute_command", "run_checks", "terminal_run"})
        logger.warning("[web] Public access without a sandbox: command tools are disabled")


_login_guard = RateGuard(requests=RateLimit(capacity=5, window=60.0), max_principals=4096)


class AccessLogin(BaseModel):
    pin: str = Field(default="", max_length=128)


class AccessPin(BaseModel):
    pin: str = Field(default="", max_length=128)


@app.get("/a/{token}/{path:path}", include_in_schema=False)
async def html_app(token: str, path: str = "") -> Any:
    """An HTML file shared as an app: a frozen copy, sandboxed (brain/utils/app_links.py)."""
    from brain.utils import app_links

    return app_links.response(token, path)


@app.get("/access", include_in_schema=False)
async def access_page() -> HTMLResponse:
    return HTMLResponse(access_gate.LOGIN_PAGE, headers=_NO_CACHE)


@app.post("/api/access/login")
async def access_login(payload: AccessLogin, request: Request) -> JSONResponse:
    client = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")
    try:
        _login_guard.check(f"login:{client}")
    except RateLimitExceeded as exc:
        raise HTTPException(429, "Terlalu banyak percobaan. Tunggu sebentar.",
                            headers={"Retry-After": str(max(1, int(exc.retry_after)))}) from None
    if not access_gate.has_pin():
        raise HTTPException(403, "Akses jarak jauh belum diaktifkan di komputer ini.")
    if not access_gate.check_pin(payload.pin):
        raise HTTPException(401, "PIN salah.")
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"
    response = JSONResponse({"ok": True})
    response.set_cookie(access_gate.COOKIE, access_gate.issue(), max_age=access_gate.MAX_AGE_S, httponly=True,
                        secure=secure, samesite="lax", path="/")
    return response


@app.get("/access/link/{token}", include_in_schema=False)
async def access_link(token: str, request: Request) -> Any:
    """A login link sent to the owner's Telegram: a valid one sets the access cookie, so no PIN is typed."""
    client = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")
    try:
        _login_guard.check(f"login:{client}")
    except RateLimitExceeded as exc:
        raise HTTPException(429, "Terlalu banyak percobaan. Tunggu sebentar.",
                            headers={"Retry-After": str(max(1, int(exc.retry_after)))}) from None
    if not access_gate.link_valid(token):
        return HTMLResponse(access_gate.LOGIN_PAGE, status_code=401, headers=_NO_CACHE)
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"
    response = RedirectResponse("/", status_code=303, headers=_NO_CACHE)
    response.set_cookie(access_gate.COOKIE, access_gate.issue(), max_age=access_gate.MAX_AGE_S, httponly=True,
                        secure=secure, samesite="lax", path="/")
    return response


def send_access_link(public_url: str) -> bool:
    """Send the tunnel address with a one-tap login link to the owner's Telegram (TELEGRAM_ACCESS_LINK=0 stops it)."""
    from brain.utils.tunnel import announce

    return announce(public_url)


@app.post("/api/access/logout")
async def access_logout() -> JSONResponse:
    response = JSONResponse({"ok": True})
    response.delete_cookie(access_gate.COOKIE, path="/")
    return response


@app.put("/api/access/pin")
async def access_set_pin(payload: AccessPin, request: Request) -> dict[str, Any]:
    """This machine only: set the access PIN, or leave it empty for a new random one (shown once)."""
    if not is_local_request(request):
        raise HTTPException(403, "PIN akses hanya bisa diganti dari komputer ini.")
    try:
        if payload.pin.strip():
            access_gate.set_pin(payload.pin)
            return {"ok": True, "pin": None}
        access_gate.set_pin(fresh := f"{secrets.randbelow(10**8):08d}")
        return {"ok": True, "pin": fresh}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


def _read_group_file(name: str, data: bytes, group_id: str) -> dict[str, Any]:
    """A file sent in a Grup AI chat: checked, kept in the group's folder and read, as in a normal chat."""
    return _upload_payload(name, Path(name).suffix.lower(), data, group_id)


def get_orchestrator() -> Orchestrator:
    """Get or create the global Orchestrator instance."""
    global _orchestrator
    if _orchestrator is None:
        settings = get_settings()
        _orchestrator = Orchestrator.from_settings(settings)
        if settings.teams_enabled:
            app.state.team_orchestrator = TeamOrchestrator(
                _orchestrator, TeamStore(Path(__file__).parent / "data" / "teams")
            )
            app.state.group_chat = GroupChat(_orchestrator, GroupStore(paths.data_dir() / "groups"), _read_group_file)
        logger.info("[web] Orchestrator initialized")
    return _orchestrator


# ─── Static Files ────────────────────────────────────────────────────
STATIC_DIR = Path(__file__).parent / "static"


_NO_CACHE = {"Cache-Control": "no-cache, no-store, must-revalidate"}
# The pages the chat page opens inside itself, and their files.
# Add-ons keep their pages in their own folder and are served under /static/<add-on>/.
ADDON_STATIC = {"trading": Path(__file__).resolve().parents[1] / "addons" / "trading" / "web" / "static",
                "studio": Path(__file__).resolve().parents[1] / "addons" / "studio" / "web" / "static",
                "ide": Path(__file__).resolve().parents[1] / "addons" / "ide" / "web" / "static",
                "game": Path(__file__).resolve().parents[1] / "addons" / "game" / "web" / "static"}
_APP_PAGES = {"trading": ADDON_STATIC["trading"] / "index.html", "router": STATIC_DIR / "router" / "index.html",
              "studio": ADDON_STATIC["studio"] / "index.html", "ide": ADDON_STATIC["ide"] / "index.html",
              "game": ADDON_STATIC["game"] / "index.html", "database": STATIC_DIR / "database" / "index.html"}
_ENTERPRISE_PAGE = """<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Trading · tidak terpasang</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;font:15px/1.6 system-ui,sans-serif;
background:#0f1115;color:#e6e8ee}main{max-width:30rem;padding:2rem;text-align:center}
h1{font-size:1.2rem;margin:0 0 .5rem}p{color:#a6adbb;margin:0}</style></head>
<body><main><h1>Modul trading tidak terpasang</h1><p>%s</p></main></body></html>"""


_NOT_FOUND_PAGE = """<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Halaman tidak ada · SquidWings</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;padding:24px;font:16px/1.6 system-ui,sans-serif;
background:#F2F8F7;color:#141B1A}main{max-width:28rem;text-align:center}h1{font-size:1.4rem;margin:0 0 .5rem}
p{color:#55605E;margin:0 0 1.2rem}a{display:inline-block;min-height:44px;line-height:44px;padding:0 20px;border-radius:10px;
background:#007467;color:#fff;font-weight:600;text-decoration:none}a:focus-visible{outline:3px solid #141B1A;outline-offset:2px}
@media (prefers-color-scheme:dark){body{background:#0A100F;color:#E9EEED}p{color:#A4ADAB}a{background:#4EBFAE;color:#08201C}
a:focus-visible{outline-color:#E9EEED}}</style></head>
<body><main><h1>Halaman ini tidak ada</h1><p>Alamatnya mungkin salah ketik, atau halamannya sudah dipindah.</p>
<a href="/">Kembali ke chat</a></main></body></html>"""


@app.exception_handler(RequestValidationError)
async def invalid_request(_request: Request, exc: RequestValidationError) -> JSONResponse:
    """422 without the input: echoing a deeply nested or NaN body failed while the error was being written."""
    detail = [{"type": error.get("type"), "loc": list(error.get("loc", ())), "msg": str(error.get("msg", ""))}
              for error in exc.errors()[:20]]
    return JSONResponse({"detail": detail}, status_code=422)


@app.exception_handler(404)
async def not_found(request: Request, exc: HTTPException) -> Response:
    """A person following a link gets a page that leads back; programs keep the JSON."""
    if (request.method == "GET" and "text/html" in request.headers.get("accept", "")
            and not request.url.path.startswith("/api/")):
        return HTMLResponse(_NOT_FOUND_PAGE, status_code=404)
    return await http_exception_handler(request, exc)


# Static URLs in the pages carry a fingerprint so the browser keeps those files (filled in after the mounts below).
_ASSETS = AssetVersions()


def _page(path: Path, headers: dict[str, str]) -> HTMLResponse:
    if not path.exists():
        raise HTTPException(status_code=404, detail=f"{path.parent.name or path.name} page not found")
    return HTMLResponse(content=_ASSETS.stamp(path.read_text(encoding="utf-8")), headers={**_NO_CACHE, **headers})


def _shell() -> HTMLResponse:
    return _page(STATIC_DIR / "index.html", shell_headers())


@app.get("/", response_class=HTMLResponse)
async def serve_index() -> HTMLResponse:
    """The main page: chat, agent teams, and the trading and router pages inside it."""
    return _shell()


@app.get("/trading", response_class=HTMLResponse)
async def serve_trading(embed: bool = False) -> HTMLResponse:
    """The main page opened on the trading panel. ``?embed=1`` is the panel itself, for its frame."""
    if not trading_enabled():
        if not embed:
            return _shell()
        return HTMLResponse(content=_ENTERPRISE_PAGE % ENTERPRISE_NOTE, headers={**_NO_CACHE, **embeddable_headers()})
    return _page(_APP_PAGES["trading"], embeddable_headers()) if embed else _shell()


@app.get("/router", response_class=HTMLResponse)
async def serve_router(embed: bool = False) -> HTMLResponse:
    """The main page opened on the model router. ``?embed=1`` is the router page itself, for its frame."""
    return _page(_APP_PAGES["router"], embeddable_headers()) if embed else _shell()


@app.get("/database", response_class=HTMLResponse)
async def serve_database(embed: bool = False) -> HTMLResponse:
    """The main page opened on the harness database. ``?embed=1`` is the Database page itself, for its frame."""
    return _page(_APP_PAGES["database"], embeddable_headers()) if embed else _shell()


@app.get("/studio", response_class=HTMLResponse)
async def serve_studio(embed: bool = False) -> HTMLResponse:
    """The main page opened on the video Studio. ``?embed=1`` is the Studio itself, for its frame."""
    if not embed:
        return _shell()
    if not studio_enabled():
        return HTMLResponse(content=(_ENTERPRISE_PAGE % STUDIO_NOTE).replace("Trading · tidak terpasang", "Studio · tidak terpasang")
                            .replace("Modul trading tidak terpasang", "Studio video tidak terpasang"),
                            headers={**_NO_CACHE, **embeddable_headers()})
    return _page(_APP_PAGES["studio"], embeddable_headers())


IDE_NOTE = "Add-on IDE belum aktif. Nyalakan dengan: python main.py addon install ide, lalu jalankan ulang server."


@app.get("/ide", response_class=HTMLResponse)
async def serve_ide(embed: bool = False) -> HTMLResponse:
    """The main page opened on the IDE. ``?embed=1`` is the IDE itself, for its frame."""
    if not embed:
        return _shell()
    if not addon_enabled("ide"):
        return HTMLResponse(content=(_ENTERPRISE_PAGE % IDE_NOTE).replace("Trading · tidak terpasang", "IDE · tidak terpasang")
                            .replace("Modul trading tidak terpasang", "IDE tidak terpasang"),
                            headers={**_NO_CACHE, **embeddable_headers()})
    # Its preview shows the AI's dev servers (other loopback ports) as well as the project's own pages.
    return _page(_APP_PAGES["ide"], {"Content-Security-Policy": csp_with(frame_src=LOOPBACK_FRAMES, frame_ancestors="'self'"),
                                     "X-Frame-Options": "SAMEORIGIN"})


GAME_NOTE = "Add-on game belum aktif. Nyalakan dengan: python main.py addon install game, lalu jalankan ulang server."
# The game reads the phone's tilt for aiming (gyro). The server turns those sensors off everywhere else; the game's
# own tab may use them for itself. In the chat page's frame they stay off, since the shell does not pass them on.
GAME_PERMISSIONS = ("accelerometer=(self), gyroscope=(self), magnetometer=(self), camera=(), geolocation=(), "
                    "microphone=(), payment=(), usb=()")


def _game_off() -> HTMLResponse:
    return HTMLResponse(content=(_ENTERPRISE_PAGE % GAME_NOTE).replace("Trading · tidak terpasang", "Game · tidak terpasang")
                        .replace("Modul trading tidak terpasang", "Game tidak terpasang"),
                        headers={**_NO_CACHE, **embeddable_headers()})


@app.get("/game", response_class=HTMLResponse)
async def serve_game(embed: bool = False) -> HTMLResponse:
    """The main page opened on the game (add-on). ``?embed=1`` is the game itself, for its frame."""
    if not embed:
        return _shell()
    if not addon_enabled("game"):
        return _game_off()
    return _page(_APP_PAGES["game"], embeddable_headers())


@app.get("/game/play", response_class=HTMLResponse)
async def serve_game_page() -> HTMLResponse:
    """The game in a tab of its own: full screen on a phone, with the gyro."""
    if not addon_enabled("game"):
        return _game_off()
    return _page(_APP_PAGES["game"], {"Permissions-Policy": GAME_PERMISSIONS})


@app.get("/studio/frame", response_class=HTMLResponse)
async def serve_studio_frame() -> HTMLResponse:
    """Frames of a Studio video side by side, drawn by the Studio's own renderer (for studio_still)."""
    if not studio_enabled():
        raise HTTPException(status_code=404, detail=STUDIO_NOTE)
    return _page(ADDON_STATIC["studio"] / "frame.html", {})


@app.get("/studio/code", response_class=HTMLResponse)
async def serve_studio_code() -> HTMLResponse:
    """The Video Editor for code projects (HyperFrames, Remotion, HTML): texts, colours, timings and media as fields."""
    if not studio_enabled():
        raise HTTPException(status_code=404, detail=STUDIO_NOTE)
    # Its preview frames the project's sandboxed /a/ copy on this same origin.
    return _page(ADDON_STATIC["studio"] / "code.html", {"Content-Security-Policy": csp_with(frame_src="'self'", frame_ancestors="'self'"),
                                                        "X-Frame-Options": "SAMEORIGIN"})


def _addon_page_route(spec: dict[str, Any]) -> None:
    async def serve(embed: bool = False) -> HTMLResponse:
        return _page(spec["index"], embeddable_headers()) if embed else _shell()

    serve.__doc__ = f"The main page opened on the {spec['name']} add-on. ``?embed=1`` is its page, for the frame."
    app.add_api_route(spec["path"], serve, methods=["GET"], response_class=HTMLResponse, name=f"addon-page-{spec['name']}")


for _spec in ADDON_PAGES:
    _addon_page_route(_spec)


# Mount static files (CSS, JS, assets)
# Specific mounts first: Starlette takes the first mount whose prefix matches.
for _spec in ADDON_PAGES:
    if _spec["static"] is not None:
        app.mount(f"/static/{_spec['name']}", StaticFiles(directory=str(_spec["static"])), name=f"static-{_spec['name']}")
if trading_enabled() and ADDON_STATIC["trading"].is_dir():
    app.mount("/static/trading", StaticFiles(directory=str(ADDON_STATIC["trading"])), name="static-trading")
if studio_enabled() and ADDON_STATIC["studio"].is_dir():
    app.mount("/static/studio", StaticFiles(directory=str(ADDON_STATIC["studio"])), name="static-studio")
if addon_enabled("ide") and ADDON_STATIC["ide"].is_dir():
    app.mount("/static/ide", StaticFiles(directory=str(ADDON_STATIC["ide"])), name="static-ide")
if addon_enabled("game") and ADDON_STATIC["game"].is_dir():
    app.mount("/static/game", StaticFiles(directory=str(ADDON_STATIC["game"])), name="static-game")
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
_ASSETS.use_mounts(app.routes)


# ─── Dynamic Models (auto-fetched from /models) ─────────────────────

_models_synced = False
_models_synced_at = 0.0
# The registry is re-read from the API this often, so models the provider adds appear in routing
# without a restart or a manual refresh. 0 turns it off.
MODEL_SYNC_EVERY_S = float(os.getenv("MODEL_SYNC_EVERY_S", "1800") or 0)
_models_lock = asyncio.Lock()
AUTO_MODEL = "auto"


def _registry_size() -> int:
    """Number of registered models; 0 if the registry is unavailable or not countable."""
    try:
        n = get_orchestrator().registry.count
    except Exception:  # noqa: BLE001
        return 0
    return n if isinstance(n, int) else 0


async def _model_refresh_loop() -> None:
    """Re-sync the model list on a timer, so the routing pool sees what the providers list now."""
    if MODEL_SYNC_EVERY_S <= 0:
        return
    while True:
        await asyncio.sleep(MODEL_SYNC_EVERY_S)
        try:
            await ensure_models(force=True)
        except Exception as exc:  # noqa: BLE001 - a failed sync keeps the last good list
            logger.warning(f"[web] scheduled model refresh failed: {exc}")


async def _brief_loop() -> None:
    """Write the daily brief when the server starts and again at BRIEF_TIME every day."""
    if not daily_brief.enabled():
        return
    first = True
    while True:
        try:
            store = get_orchestrator().conversation_store
            await asyncio.to_thread(daily_brief.ensure_today, store, None, None, force=not first)
        except Exception as exc:  # noqa: BLE001 - a brief is a nicety; the server must not care
            logger.warning(f"[web] daily brief failed: {exc}")
        first = False
        await asyncio.sleep(daily_brief.seconds_until(daily_brief.brief_time()) + 1)


async def _startup_sync() -> None:
    """Startup model sync with retries for unreachable providers."""
    for attempt in range(1, 4):
        counts = await ensure_models()
        total = sum(counts.values()) if counts else 0
        if total > 0 or _registry_size() > 0:
            return
        delay = attempt * 5
        logger.warning(
            f"[web] Startup sync attempt {attempt}/3 got 0 models; "
            f"retrying in {delay}s..."
        )
        await asyncio.sleep(delay)
    logger.error("[web] All startup sync attempts failed; models may be incomplete")


async def ensure_models(force: bool = False) -> dict[str, int]:
    """Fetch /models from every endpoint once, then reuse the registry.

    Only marks as synced when at least one provider returned models.
    If every provider fails the flag stays False so the next request retries.
    """
    global _models_synced, _models_synced_at
    orch = get_orchestrator()
    async with _models_lock:
        stale = MODEL_SYNC_EVERY_S > 0 and time.time() - _models_synced_at >= MODEL_SYNC_EVERY_S
        if _models_synced and not force and not stale:
            return {}
        syncer = getattr(orch.api_client, "sync_all_models", None)
        if not callable(syncer):
            _models_synced = True
            return {}
        try:
            result = syncer(orch.registry)
            if inspect.isawaitable(result):
                result = await result
            counts = result if isinstance(result, dict) else {}
        except Exception as exc:  # offline / mocked client must not break the UI
            logger.warning(f"[web] Model sync failed: {exc}")
            counts = {}
        total_fetched = sum(counts.values()) if counts else 0
        # Only mark synced when at least one provider returned models.
        # This lets the next /api/models request retry automatically.
        if total_fetched > 0 or _registry_size() > 0:
            _models_synced = True
            _models_synced_at = time.time()
            logger.info(f"[web] Models synced: {counts}")
        else:
            logger.warning(
                f"[web] Model sync returned 0 models from all providers; "
                f"will retry on next request. Counts: {counts}"
            )
        return counts


def default_model_id() -> str:
    """The model chosen on the Router page, else DEFAULT_MODEL, if registered; otherwise the first known model."""
    from brain.model.router.store import get_store

    orch = get_orchestrator()
    for configured in (get_store().meta("default_model", ""), get_settings().default_model):
        if configured and orch.registry.get(configured):
            return configured
    ids = orch.registry.model_ids
    ids = ids() if callable(ids) else ids
    return next((mid for mid in ids if is_chat_model(mid)), "")


def accepted_uploads(model: Any) -> list[str]:
    """File kinds a model can take. Text/code is always accepted."""
    kinds = ["text"]
    if model is None:
        return kinds
    if model.supports_vision:
        kinds.append("image")
    if model.capabilities.pdf:
        kinds.append("pdf")
    if model.supports_audio:
        kinds.append("audio")
    if model.supports_video:
        kinds.append("video")
    return kinds


def model_payload(m: Any) -> dict[str, Any]:
    return {
        "id": m.id,
        "display_name": m.display_name,
        "provider": m.provider or "unknown",
        "supports_vision": m.supports_vision,
        "supports_audio": m.supports_audio,
        "supports_search": m.supports_search,
        "supports_tools": m.supports_tools,
        "supports_reasoning": m.supports_reasoning,
        "context_window": m.context_window,
        "context_window_display": format_tokens(m.context_window),
        "max_output": m.max_output,
        "max_output_display": format_tokens(m.max_output),
        "thinking_format": m.thinking_format,
        "uploads": accepted_uploads(m),
    }


# ─── REST Endpoints ──────────────────────────────────────────────────

@app.get("/api/models")
async def list_models(refresh: bool = False) -> dict[str, Any]:
    """List every model fetched from the configured endpoints."""
    await ensure_models(force=refresh)
    orch = get_orchestrator()
    # Endpoints also list embedding and speech models, which cannot hold a chat.
    chat_models = [m for m in orch.registry.get_all() if is_chat_model(m.id)]
    models = sorted(chat_models, key=lambda m: (m.provider or "", m.id))
    names, prefixes = provider_labels()
    by_provider: dict[str, list[dict[str, Any]]] = {}
    groups: dict[str, dict[str, Any]] = {}
    for m in models:
        group = group_of(m.id, m.provider or "unknown", names, prefixes)
        payload = {**model_payload(m), "group": group.key, "group_label": group.label}
        by_provider.setdefault(m.provider or "unknown", []).append(payload)
        entry = groups.setdefault(group.key, {"key": group.key, "label": group.label, "provider": group.provider,
                                              "family": group.family, "count": 0})
        entry["count"] += 1
    return {
        "models": by_provider,
        "groups": sorted(groups.values(), key=lambda g: g["label"].lower()),
        "total": len(models),
        "providers": list(by_provider.keys()),
        "default_model": default_model_id(),
    }


@app.post("/api/models/refresh")
async def refresh_models() -> dict[str, Any]:
    """Re-fetch /models from all endpoints."""
    counts = await ensure_models(force=True)
    return {"status": "ok", "synced": counts, "total": get_orchestrator().registry.count}


def _env_bool(name: str, default: bool) -> bool:
    import os

    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    import os

    try:
        return int(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


MAX_UPLOAD_BYTES = upload_limit_bytes()   # MAX_UPLOAD_MB, default 100 (brain/config/constants.py)
# What goes into the message. A longer document is fitted to this with its outline and headings kept,
# and the whole text waits in the chat's folder for the doc_* tools to search (tools/toolbox/document_tools.py).
UPLOAD_INLINE_CHARS = _env_int("UPLOAD_INLINE_CHARS", 30_000)
MAX_CHAT_IMAGES = _env_int("MAX_CHAT_IMAGES", 4)
IMAGE_MAX_SIDE = _env_int("IMAGE_MAX_SIDE", 1536)
_DOC_EXTS = {
    ".pdf", ".docx", ".pptx", ".xlsx", ".xls", ".csv", ".json", ".xml", ".html", ".htm",
    ".epub", ".zip", ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".tsx", ".jsx",
    ".css", ".yaml", ".yml", ".toml", ".ini", ".log", ".sql", ".sh", ".go", ".rs",
    ".java", ".c", ".cpp", ".h", ".rb", ".php",
}
_PLAIN_EXTS = {
    ".txt", ".md", ".markdown", ".py", ".js", ".ts", ".tsx", ".jsx", ".css", ".yaml",
    ".yml", ".toml", ".ini", ".log", ".sql", ".sh", ".go", ".rs", ".java", ".c",
    ".cpp", ".h", ".rb", ".php", ".csv", ".json", ".xml",
}
_markitdown: Any = None
# Audio upload is intentionally unsupported. Video is a draft feature: it is
# off unless VIDEO_UPLOAD_ENABLED=true (needs ffmpeg + speech transcription).
_AUDIO_EXTS: set[str] = set()
_VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".webm", ".avi"}
_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
_DOC_EXTS |= _IMAGE_EXTS
_DOC_EXTS |= DOCUMENT_SUFFIXES
if _env_bool("VIDEO_UPLOAD_ENABLED", False):
    _DOC_EXTS |= _VIDEO_EXTS


def _ffmpeg_exe() -> str:
    from brain.utils.toolkit import ffmpeg_exe

    found = ffmpeg_exe()
    if found is None:
        raise RuntimeError("ffmpeg is not installed (python main.py tools install ffmpeg)")
    return found


def _transcribe_locally(wav: Path) -> str | None:
    """The speech in a WAV, read on this machine by faster-whisper. None when it is not installed."""
    from brain.utils import whisper_stt

    if not whisper_stt.available():
        return None
    language = os.getenv("VOICE_LANG", "").strip().lower()
    return whisper_stt.transcribe(wav, language).text


def _transcribe(name: str, data: bytes, is_video: bool) -> str:
    """Extract mono 16k WAV with ffmpeg, then transcribe it: locally with faster-whisper, else via MarkItDown."""
    import subprocess
    import tempfile

    global _markitdown
    from markitdown import MarkItDown, StreamInfo

    if _markitdown is None:
        _markitdown = MarkItDown(enable_plugins=False)
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / ("in" + Path(name).suffix.lower())
        wav = Path(tmp) / "out.wav"
        src.write_bytes(data)
        proc = subprocess.run(
            [_ffmpeg_exe(), "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", "-t", "600", str(wav)],
            capture_output=True, timeout=120,
        )
        if proc.returncode != 0 or not wav.exists():
            raise RuntimeError("No audio track could be extracted")
        text = _transcribe_locally(wav)
        if text is None:
            # Without faster-whisper, MarkItDown sends the audio to Google's online recogniser.
            try:
                result = _markitdown.convert_stream(io.BytesIO(wav.read_bytes()), stream_info=StreamInfo(extension=".wav"))
                text = result.markdown.strip()
            except Exception as exc:
                if "UnknownValueError" not in str(exc):
                    raise
                text = ""  # audio had no recognisable speech
    kind = "Video" if is_video else "Audio"
    return f"[{kind} transcript of {name}]\n{text or '(no speech detected)'}"


def _describe_image(name: str, data: bytes) -> str:

    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        return f"[Image {name}: {im.format} {im.width}x{im.height}, mode {im.mode}. Pixel content is not sent as text.]"


def _image_data_url(data: bytes, max_side: int = 1536) -> str:
    """Downscale an image and return it as a base64 data URL for vision models."""
    import base64

    from PIL import Image

    with Image.open(io.BytesIO(data)) as im:
        im.load()
        im.thumbnail((max_side, max_side))
        has_alpha = im.mode in ("RGBA", "LA", "P")
        buf = io.BytesIO()
        if has_alpha:
            im.convert("RGBA").save(buf, "PNG", optimize=True)
            mime = "image/png"
        else:
            im.convert("RGB").save(buf, "JPEG", quality=85)
            mime = "image/jpeg"
    return f"data:{mime};base64,{base64.b64encode(buf.getvalue()).decode()}"


def _image_text(data: bytes) -> str:
    """The text in an uploaded picture. Empty when OCR is off or the picture holds none."""
    return (local_ocr.read_images([data])[0] or "") if local_ocr.enabled() else ""


def _image_read(data: bytes) -> tuple[str, str]:
    """The text in an uploaded picture and where its colours and text sit (brain/utils/image_look.py), from
    one OCR reading. When the picture cannot be measured, the text alone, read the usual way."""
    from brain.utils import image_look

    try:
        found = image_look.picture(data)
    except image_look.LookError as exc:
        logger.info(f"[upload] tata letak gambar tidak terukur: {exc}")
        return _image_text(data), ""
    text = str(found["reading"]) if "reading" in found else _image_text(data)
    summary = str(found.get("summary") or "")
    return text, f"[Tata letak gambar, diukur per piksel]\n{summary}" if summary else ""


def _upload_folder(session: str) -> Path | None:
    return session_workspace(session) / "uploads" if session and is_valid_session_id(session) else None


def _upload_payload(name: str, ext: str, data: bytes, session: str) -> dict[str, Any]:
    """Everything the file holds: its text, its images, and the full copy in the chat's folder."""
    folder = _upload_folder(session)
    stem = Path(name).stem[:80]
    # The original goes into the chat's folder too: a ZIP is checked, unpacked and scanned, a skill installed.
    intake_note = ""
    received = None
    if folder is not None:
        from brain.utils import intake

        received = intake.accept(folder.parent, name, data)
        intake_note = received.note
        stem = Path(received.saved).stem[:80]   # "laporan (2)": a second upload never overwrites the first
        if ext == ".zip":
            return {"name": name, "pages": 0, "scanned": False, "markdown": f"[Unggahan] {intake_note}",
                    "chars": len(intake_note), "total_chars": len(intake_note), "truncated": False, "images": 0,
                    "saved": received.saved, "ocr_read": 0, "ocr_failed": 0, "intake": intake_note,
                    "skill": received.skill, "blocked": received.blocked}
    # A document is read once, by extract(); converting it here too would be thrown away.
    if ext in DOCUMENT_SUFFIXES:
        found = extract(data, name, f"uploads/{stem}_img/", ocr=True)
    else:
        found = Extracted(_convert_to_markdown(name, data))
    if ext in _IMAGE_EXTS:
        found = Extracted(found.markdown, images=[ExtractedImage(f"gambar{ext}", data)])
        text, layout = _image_read(data)
        found.images[0].text = text
        found.markdown = "\n\n".join(part for part in (found.markdown, text, layout) if part)
    full = compact_markdown(found.markdown.strip())
    unreadable = ext in DOCUMENT_SUFFIXES and not has_text(full)
    if unreadable:
        full = f"{full}\n\n{UNREADABLE}".strip()
    fitted = fit_markdown(full, UPLOAD_INLINE_CHARS)
    result: dict[str, Any] = {
        "name": name, "pages": found.pages, "scanned": found.scanned, "markdown": fitted, "chars": len(fitted),
        "total_chars": len(full), "truncated": len(fitted) < len(full), "images": len(found.images), "saved": "",
        "ocr_read": sum(bool(item.text) for item in found.images), "ocr_failed": found.ocr_failed,
        "unreadable": unreadable, "findings": received.findings if received is not None else [],
    }
    if folder and full:
        folder.mkdir(parents=True, exist_ok=True)
        if received is not None and ext in _PLAIN_EXTS:
            # A text file is searched and quoted as it came, from the copy intake kept.
            text_path, result["saved"] = folder.parent / received.saved, received.saved
        else:
            text_path, result["saved"] = folder / f"{stem}.md", f"uploads/{stem}.md"
            text_path.write_text(full, encoding="utf-8")
            save_images(found, folder / f"{stem}_img")
        if len(full) > UPLOAD_INLINE_CHARS:
            _point_to_the_whole(result, full, text_path, folder.parent)
    if intake_note:
        result["intake"] = intake_note
        result["markdown"] = f"{result['markdown']}\n\n[Unggahan] {intake_note}"
    return result


def _point_to_the_whole(result: dict[str, Any], full: str, text_path: Path, workspace: Path) -> None:
    """A document too long for the message: its outline and how to fetch the asked part, then its start.
    The doc_* tools are unlocked for the chat, so the next question is answered from the whole file."""
    from brain.utils import session_settings
    from tools.toolbox import document_tools

    note = document_tools.outline_note(text_path, result["saved"])
    budget = max(UPLOAD_INLINE_CHARS - len(note), UPLOAD_INLINE_CHARS // 3)
    result["markdown"] = f"{note}\n\n{fit_markdown(full, budget)}"
    result["chars"] = len(result["markdown"])
    session_settings.unlock_tools(workspace, list(document_tools.TOOLS))


def _convert_to_markdown(name: str, data: bytes) -> str:
    """Convert uploaded bytes to Markdown using MarkItDown (stream mode only)."""
    global _markitdown

    ext = Path(name).suffix.lower()
    if ext in _PLAIN_EXTS:
        return data.decode("utf-8", errors="replace")
    if ext in _AUDIO_EXTS or ext in _VIDEO_EXTS:
        return _transcribe(name, data, ext in _VIDEO_EXTS)
    if ext in _IMAGE_EXTS:
        return _describe_image(name, data)
    from markitdown import MarkItDown, StreamInfo

    if _markitdown is None:
        _markitdown = MarkItDown(enable_plugins=False)
    result = _markitdown.convert_stream(io.BytesIO(data), stream_info=StreamInfo(extension=ext))
    return compact_markdown(str(result.markdown))


@app.post("/api/upload")
async def upload_file(request: Request, name: str = "file.txt", session: str = "") -> dict[str, Any]:
    """Keep a file picked in the chat until its message is sent (web/pending_uploads.py). Body: the raw bytes.

    Only the type and size are checked here, so the chip appears at once; the file is read (text,
    images, OCR) by the chat turn when the message goes, and never when the chip is removed first.
    """
    safe_name = Path(name).name[:120] or "file.txt"
    ext = Path(safe_name).suffix.lower()
    if ext not in _DOC_EXTS:
        raise HTTPException(status_code=415, detail=f"File type '{ext or 'unknown'}' is not supported")
    too_large = HTTPException(
        status_code=413, detail=f"File lebih dari {MAX_UPLOAD_BYTES // (1024 * 1024)} MB. Batasnya diatur "
                                f"MAX_UPLOAD_MB di .env (lalu jalankan ulang aplikasi)."
    )
    # Refuse before buffering: Content-Length can be absent or wrong, so the
    # running total below is what actually enforces the limit.
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_UPLOAD_BYTES:
        raise too_large
    buffer = bytearray()
    async for chunk in request.stream():
        buffer.extend(chunk)
        if len(buffer) > MAX_UPLOAD_BYTES:
            raise too_large
    data = bytes(buffer)
    if not data:
        raise HTTPException(status_code=400, detail="Empty file")
    token = await asyncio.to_thread(pending_uploads.put, safe_name, data)
    return {"name": safe_name, "pending": token, "size": len(data)}


def _upload_summary(name: str, result: dict[str, Any]) -> str:
    """One line on what came out of a file, for the steps under the answer."""
    if result.get("blocked") or result.get("skill") or name.lower().endswith(".zip"):
        return f"{name}: {result.get('intake') or 'diterima'}"
    if result.get("unreadable"):
        parts = [f"{name}: teksnya tidak bisa dibaca (rusak, terkunci, atau gambar tanpa tulisan). "
                 "Coba simpan ulang atau kirim versi lain"]
    else:
        parts = [f"{name}: {result.get('total_chars', 0):,} karakter".replace(",", ".")]
    if result.get("pages"):
        parts.append(f"{result['pages']} halaman")
    if result.get("images"):
        parts.append(f"{result['images']} gambar, {result.get('ocr_read', 0)} berisi teks")
    if result.get("ocr_failed"):
        parts.append(f"{result['ocr_failed']} gambar belum terbaca")
    if result.get("truncated"):
        parts.append("teks lengkap tersimpan, AI mencari bagian yang diminta di seluruh file")
    if result.get("findings"):
        parts.append("catatan pemindaian: " + "; ".join(result["findings"][:3]))
    return ", ".join(parts)


async def _read_pending(live: live_turns.LiveTurn, session_id: str, message: str) -> tuple[str, list[str]]:
    """The message with every file still waiting read in place (web/pending_uploads.py), and the pictures
    to send along when SEND_IMAGES is on. A file that cannot be read becomes a note the AI sees."""
    blocks: list[tuple[str, str]] = []
    images: list[str] = []
    for match in pending_uploads.BLOCK.finditer(message):
        token = match.group(2)
        kept = await asyncio.to_thread(pending_uploads.take, token)
        if kept is None:
            note = f"[File {match.group(1)} sudah tidak ada di server (lebih dari 6 jam?). Minta pengguna melampirkannya lagi.]"
            blocks.append((match.group(0), f'<file name="{match.group(1)}">\n{note}\n</file>'))
            continue
        name, data = kept
        ext = Path(name).suffix.lower()
        live.emit({"type": "progress", "kind": "status", "text": f"Membaca {name}", "note": False})
        try:
            result = await asyncio.to_thread(_upload_payload, name, ext, data, session_id)
        except Exception as exc:  # noqa: BLE001 - one unreadable file must not stop the turn
            logger.error(f"[upload] {name}: {exc}")
            # The converter's own words ("File is not a zip file", an object address) help nobody here.
            note = (f"[File {name} tidak bisa dibaca: mungkin rusak, terkunci, atau isinya bukan jenis yang sesuai "
                    "namanya. Coba simpan ulang atau kirim versi lain.]")
            live.emit({"type": "progress", "kind": "status", "text": note.strip("[]"), "note": True})
            blocks.append((match.group(0), f'<file name="{name}">\n{note}\n</file>'))
            continue
        live.emit({"type": "progress", "kind": "status", "text": _upload_summary(name, result), "note": True})
        saved = f' saved="{result["saved"]}"' if result.get("saved") else ""
        safe = name.replace('"', "'")
        blocks.append((match.group(0), f'<file name="{safe}"{saved}>\n{result["markdown"]}\n</file>'))
        # The models take text only, so a picture goes as what OCR read. SEND_IMAGES=true is for a model that can see.
        if ext in _IMAGE_EXTS and _env_bool("SEND_IMAGES", False):
            try:
                images.append(await asyncio.to_thread(_image_data_url, data, IMAGE_MAX_SIDE))
            except Exception as exc:  # noqa: BLE001 - the text still goes
                logger.warning(f"[upload] {name}: image encode failed: {exc}")
    for block, filled in blocks:
        message = message.replace(block, filled, 1)
    return message, images


async def trading_server_running() -> bool:
    """True when the standalone trading server (the one holding the EA's data) answers on port 80."""
    from addons.trading.web.proxy import server_running

    return await server_running()


@app.get("/api/trading/panel")
async def trading_panel(request: Request) -> dict[str, Any]:
    """Which trading panel the chat page shows: the port-80 server's (with the EA data) or this one's."""
    if not trading_enabled():
        return {"external": False, "hint": ENTERPRISE_NOTE}
    local = is_loopback_host(request.client.host if request.client else "")
    external = local and await trading_server_running()
    return {
        "external": external,
        "hint": "" if external else (
            "Data EA MT4 ada di server trading port 80, yang belum jalan. Panel ini dari server web, "
            "cocok untuk backend sim atau MT5."),
    }


@app.get("/api/health")
async def health_check() -> dict[str, Any]:
    """Check API health."""
    try:
        orch = get_orchestrator()
        healthy = await orch.api_client.health_check()
        return {"status": "healthy" if healthy else "unhealthy", "healthy": healthy}
    except Exception as e:
        logger.warning(f"[health] check failed: {e}")  # the message can carry the provider URL
        return {"status": "error", "healthy": False, "error": type(e).__name__}


@app.get("/api/config")
async def client_config() -> dict[str, Any]:
    """Feature flags the frontend needs to render its navigation."""
    settings = get_settings()
    features = {"teams": settings.teams_enabled, "trading": trading_enabled(), "ide": addon_enabled("ide"),
                "game": addon_enabled("game")}
    pages = [{key: spec[key] for key in ("name", "path", "title", "icon", "hint")} for spec in ADDON_PAGES]
    return {"edition": edition(), "features": features, "pages": pages}


@app.get("/api/security")
async def security_status() -> dict[str, Any]:
    """Expose the security layer snapshot (policy, audit chain, rate)."""
    try:
        from brain.security.guard import get_guard_facade

        return get_guard_facade().status()
    except Exception as e:
        logger.warning(f"[guard] status failed: {e}")
        return {"enabled": False, "error": type(e).__name__}


@app.get("/api/update")
async def update_status() -> dict[str, Any]:
    """The newest GitHub update check. ``restart_needed`` means new code was pulled and waits for a restart."""
    from brain.utils import repo_update

    return repo_update.status()


@app.get("/api/tunnel")
async def tunnel_status() -> dict[str, Any]:
    """Get Cloudflare Tunnel status and public URL."""
    from brain.utils.tunnel import get_public_url, link_active

    return {"active": link_active(), "public_url": get_public_url()}


@app.get("/api/session/{session_id}/stats")
async def session_stats(session_id: str) -> dict[str, Any]:
    """Get session statistics."""
    orch = get_orchestrator()
    orch.session_manager.get_or_create_session(session_id)
    stats = orch.session_manager.get_session_stats(session_id)
    return stats


@app.get("/api/brief")
async def get_brief(refresh: bool = False) -> dict[str, Any]:
    """Today's brief: what happened since yesterday and what is still hanging."""
    store = get_orchestrator().conversation_store
    brief = await asyncio.to_thread(daily_brief.ensure_today, store, None, None, force=refresh)
    return {"enabled": daily_brief.enabled(), "brief": brief, "markdown": daily_brief.render(brief),
            "shown": not daily_brief.due(channel="web")}


@app.post("/api/brief/seen")
async def brief_seen() -> dict[str, Any]:
    """The page showed today's brief; it stays closed until tomorrow's."""
    day = dt.datetime.now().astimezone().strftime("%Y-%m-%d")
    daily_brief.mark_seen(day, channel="web")
    return {"ok": True, "day": day}


@app.get("/api/sessions")
async def list_sessions() -> dict[str, Any]:
    """List all saved chat sessions with metadata."""
    orch = get_orchestrator()
    sessions = orch.conversation_store.list_sessions()
    return {"sessions": sessions, "total": len(sessions)}


@app.get("/api/session/{session_id}/messages")
async def session_messages(session_id: str) -> dict[str, Any]:
    """Get conversation history messages and metadata for a session."""
    orch = get_orchestrator()
    history = orch.conversation_store.get_history(session_id)
    meta = orch.conversation_store.get_session_meta(session_id)
    model = _override_models.get(session_id) or meta.get("model_used") or default_model_id()
    model_info = None if model == AUTO_MODEL else orch.registry.get(model)
    return {
        "session_id": session_id,
        "title": orch.conversation_store.label(session_id),
        "created_at": meta.get("created_at"),
        "updated_at": meta.get("updated_at"),
        "model_used": model,
        "model_display": model_info.display_name if model_info else model,
        "messages": [
            {
                "role": m.role,
                "content": m.content,
                "timestamp": m.timestamp,
                "model_used": m.model_used,
                "token_count": m.token_count,
                "tool_trace": m.tool_trace,
            }
            for m in history
        ],
    }


@app.post("/api/session/{session_id}/title")
async def update_session_title(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Update title of a chat session."""
    given = payload.get("title")
    title = given.strip()[:120] if isinstance(given, str) else ""
    if not title:
        raise HTTPException(status_code=400, detail="Title cannot be empty")
    orch = get_orchestrator()
    orch.conversation_store.set_title(session_id, title)
    return {"status": "ok", "session_id": session_id, "title": title}


@app.get("/api/cache")
async def cache_stats() -> dict[str, Any]:
    """Every shared cache: entries, hits, misses, hit rate."""
    return {"caches": cache.stats()}


@app.get("/api/recovery")
async def recovery_stats() -> dict[str, Any]:
    """Self-recovery: how many error cases the catalog knows, which ones happened lately and how they ended."""
    from brain.harness import recovery

    return await asyncio.to_thread(recovery.stats)


@app.get("/api/prompt-stats")
async def prompt_stats_view(session: str = "", period: str = "24h") -> dict[str, Any]:
    """What prompts are made of. With ``session``: that chat's latest requests, part by part, and how much of
    each one's front equals the request before it. Without: totals per model from the usage log, the
    harness's own estimate next to the provider's reported cache hits."""
    from brain.model.connection import prompt_stats
    from brain.model.router import usage as router_usage

    if session:
        return {"session": session, "requests": prompt_stats.recent(session)}
    try:
        summary = await asyncio.to_thread(router_usage.get_usage_log().summary, period, "model")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    keep = ("requests", "input", "cached", "cache_hit_pct", "est_input", "reused", "prefix_reuse_pct")
    return {
        "period": period,
        "totals": {k: summary["totals"].get(k) for k in keep},
        "models": [{"model": row.get("model"), **{k: row.get(k) for k in keep}} for row in summary["rows"]],
        "note": "prefix_reuse_pct: perkiraan lokal (karakter/4) bagian depan prompt yang sama dengan permintaan "
                "sebelumnya di chat yang sama. cache_hit_pct: yang dilaporkan provider.",
    }


@app.post("/api/cache/clear")
async def cache_clear(name: str = "") -> dict[str, Any]:
    """Empty one cache by name, or all of them."""
    return {"cleared": cache.clear(name or None)}


@app.delete("/api/session/{session_id}")
@app.post("/api/session/{session_id}/delete")
async def delete_session(session_id: str) -> dict[str, Any]:
    """Delete a chat session completely from memory and disk."""
    orch = get_orchestrator()
    # An answer still being written would save itself again after the delete: stop it first.
    await live_turns.stop_chat(session_id)
    orch.conversation_store.delete_session(session_id)
    if hasattr(orch.session_manager, "delete_session"):
        orch.session_manager.delete_session(session_id)
    _override_models.pop(session_id, None)
    web_terminal.close(session_id)
    browser_session.close(session_id)  # the assistant's Chrome windows of this chat
    cache.clear_session(session_id)   # pages, decisions, anything cached for this chat
    chat_widgets.forget(session_id)   # its place and route cards
    # The chat's folder holds its vault, graph, memory, and files. Only ever a
    # direct child of the sessions folder, under an id already checked to be plain.
    if is_valid_session_id(session_id):
        folder = session_workspace(session_id, create=False)
        if folder.is_dir():
            await asyncio.to_thread(shutil.rmtree, folder, ignore_errors=True)
        forget_session_folder(session_id)
    return {"status": "ok", "session_id": session_id, "deleted": True}


def _stack(session_id: str) -> session_stack.SessionStack:
    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=400, detail="Invalid session id")
    # Just looking at a chat must not leave an empty folder behind.
    return session_stack.SessionStack(session_id, session_workspace(session_id, create=False))


# A shared video, audio clip or raster picture opened in its own tab: the browser's player page loads
# the file again from this origin, so it must keep its origin (`sandbox` would make it "null" and
# the player's own request would be refused). Media cannot run script; the policy still allows
# nothing but the file itself.
_MEDIA_TAB_CSP = "default-src 'none'; media-src 'self'; img-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'self'"


@app.get("/api/session/{session_id}/files/{relative:path}")
async def session_file(session_id: str, relative: str, download: bool = False) -> FileResponse:
    """A file the agent shared in this chat. Nothing else in the session can be read here.
    ``?download=1`` saves it instead of opening it (the Studio's export does that when it finishes)."""
    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=404, detail="File not shared in this chat")
    path = shared_files.resolve(session_workspace(session_id, create=False), relative)
    if path is None:
        raise HTTPException(status_code=404, detail="File not shared in this chat")
    kind = shared_files.kind_of(path.name)
    # Media plays inline. Anything else downloads, so an HTML file cannot run on this origin.
    disposition = "inline" if kind != "file" and not download else "attachment"
    # Opened directly in a tab, anything that is not plain media gets no script, forms, or origin.
    return FileResponse(
        path, filename=path.name, content_disposition_type=disposition,
        headers={"Content-Security-Policy": _MEDIA_TAB_CSP if kind != "file" else "sandbox",
                 "X-Content-Type-Options": "nosniff"},
    )


@app.get("/api/session/{session_id}/widget/{widget_id}")
async def session_widget(session_id: str, widget_id: str) -> dict[str, Any]:
    """A card a tool made in this chat (places to pick, a route on a map); the answer names it by id."""
    data = await asyncio.to_thread(chat_widgets.load, session_id, widget_id)
    if data is None:
        raise HTTPException(status_code=404, detail="Kartu ini sudah tidak ada.")
    return data


@app.get("/api/session/{session_id}/changes")
async def session_changes(session_id: str) -> dict[str, Any]:
    """The files the AI added, changed or removed in this chat's folder, turn by turn (oldest first)."""
    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=404, detail="Unknown session")
    folder = _session_folder(session_id)
    turns = await asyncio.to_thread(file_history.FileHistory(folder).turns) if folder.is_dir() else []
    return {"turns": [t.public() for t in turns], "ide": addon_enabled("ide")}


class RestoreInput(BaseModel):
    turn: str = Field(min_length=1, max_length=40)
    path: str | None = Field(default=None, max_length=1000)


@app.post("/api/session/{session_id}/changes/restore")
async def session_restore(session_id: str, payload: RestoreInput) -> dict[str, Any]:
    """Undo one turn's changes, or one file of it. The undo is written down as a turn of its own."""
    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=404, detail="Unknown session")
    history = file_history.FileHistory(_session_folder(session_id))
    try:
        turn = await asyncio.to_thread(history.restore, payload.turn, payload.path)
    except KeyError:
        raise HTTPException(status_code=404, detail="Perubahan itu tidak ada.") from None
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"turn": turn.public() if turn else None}


def _session_folder(session_id: str) -> Path:
    """The folder a chat's turns work in: SQUIDWINGS_WORKSPACE when set, else the chat's own folder."""
    explicit = os.getenv("SQUIDWINGS_WORKSPACE", "").strip()
    return Path(explicit) if explicit else session_workspace(session_id, create=False)


@app.get("/api/session/{session_id}/stack")
async def session_stack_status(session_id: str) -> dict[str, Any]:
    """Everything this chat owns: memory, vault, graph, score, and Ponytail mode."""
    return await asyncio.to_thread(_stack(session_id).status)


@app.post("/api/session/{session_id}/stack")
async def update_session_stack(session_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Change this chat's Ponytail mode, or switch graphify or aislop on and off."""
    stack = _stack(session_id)
    changes = {key: payload[key] for key in ("ponytail", "graphify", "aislop") if key in payload}
    await asyncio.to_thread(stack.update, **changes)
    return await asyncio.to_thread(stack.status)


# Media a session's files reference (``![chart](plot.png)``, ``![video](renders/share.mp4)``).
# Only raster images, video and audio, only from this session's own folder, and only through the
# path guard, so a link cannot reach another chat or the rest of the disk. Video and audio play
# in the chat (FileResponse answers Range requests, so seeking works); HTML or SVG never does,
# because served from this origin it could run script.
_SESSION_IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
}
_SESSION_MEDIA_TYPES = {
    ".mp4": "video/mp4", ".m4v": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".ogg": "audio/ogg", ".m4a": "audio/mp4",
}
_SESSION_IMAGE_MAX_BYTES = 10 * 1024 * 1024
_SESSION_MEDIA_MAX_BYTES = shared_files.MAX_SHARE_BYTES
_SESSION_FILE_HEADERS = {
    "Cache-Control": "private, max-age=300",
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
}


@app.get("/api/session/{session_id}/file")
async def session_image(session_id: str, path: str = Query(..., min_length=1, max_length=400)) -> FileResponse:
    from tools.local_ops.path_guard import PathGuardError, resolve_inside

    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=404, detail="file not found in this session")
    workspace = session_workspace(session_id, create=False).resolve()
    try:
        target = resolve_inside(workspace, path, must_exist=True)
    except PathGuardError as exc:
        raise HTTPException(status_code=404, detail="file not found in this session") from exc
    relative = target.relative_to(workspace).parts
    if relative and relative[0] in shared_files.PRIVATE_DIRS:
        raise HTTPException(status_code=404, detail="file not found in this session")
    suffix = target.suffix.lower()
    image = _SESSION_IMAGE_TYPES.get(suffix)
    media = image or _SESSION_MEDIA_TYPES.get(suffix)
    if media is None or not target.is_file():
        raise HTTPException(
            status_code=415,
            detail="only images (png, jpg, gif, webp, bmp), video (mp4, webm, mov) and audio (mp3, wav, ogg, m4a) can be shown",
        )
    limit = _SESSION_IMAGE_MAX_BYTES if image else _SESSION_MEDIA_MAX_BYTES
    if target.stat().st_size > limit:
        raise HTTPException(status_code=413, detail=f"file larger than {limit // (1024 * 1024)} MB")
    return FileResponse(target, media_type=media, headers=_SESSION_FILE_HEADERS)


@app.post("/api/session/{session_id}/graph")
async def build_session_graph(session_id: str) -> dict[str, Any]:
    """Build or rebuild this chat's code graph now."""
    stack = _stack(session_id)
    stack.workspace.mkdir(parents=True, exist_ok=True)
    result = await quality_tools.code_graph("build", workspace_path=str(stack.workspace))
    return {"result": result, "stack": await asyncio.to_thread(stack.status)}


@app.post("/api/session/{session_id}/aislop")
async def scan_session(session_id: str) -> dict[str, Any]:
    """Run aislop over this chat's folder now."""
    stack = _stack(session_id)
    stack.workspace.mkdir(parents=True, exist_ok=True)
    result = await quality_tools.aislop_scan(workspace_path=str(stack.workspace))
    return {"result": result, "stack": await asyncio.to_thread(stack.status)}


@app.post("/api/session/{session_id}/clear")
async def clear_session(session_id: str) -> dict[str, Any]:
    """Clear conversation history for a session."""
    orch = get_orchestrator()
    orch.conversation_store.clear_session(session_id)
    return {"status": "ok", "session_id": session_id}


@app.post("/api/model/select")
async def select_model(payload: dict[str, Any]) -> dict[str, Any]:
    """Set the model override for a session, restricted strictly to allowed models."""
    session_id = payload.get("session_id", "")
    if not is_valid_session_id(session_id):
        raise HTTPException(status_code=400, detail="Invalid session id")
    raw_model_id = payload.get("model_id")

    if raw_model_id == AUTO_MODEL:
        _override_models[session_id] = AUTO_MODEL
        return {"status": "ok", "model_id": AUTO_MODEL, "display_name": "Auto (hemat)"}

    if raw_model_id:
        normalized_id = raw_model_id
        await ensure_models()
        orch = get_orchestrator()
        model = orch.registry.get(normalized_id)
        if not model:
            raise HTTPException(status_code=404, detail=f"Model '{normalized_id}' not found in registry")
        _override_models[session_id] = normalized_id
        return {"status": "ok", "model_id": normalized_id, "display_name": model.display_name, "uploads": accepted_uploads(model)}
    else:
        # Default back to DEFAULT_MODEL
        default_id = default_model_id()
        _override_models[session_id] = default_id
        return {"status": "ok", "model_id": default_id, "display_name": default_id}


@app.get("/api/session/new")
async def new_session() -> dict[str, Any]:
    """Create a new session with DEFAULT_MODEL pre-assigned."""
    orch = get_orchestrator()
    await ensure_models()
    session = orch.session_manager.create_session()
    default_id = default_model_id()
    _override_models[session.session_id] = default_id
    return {"session_id": session.session_id, "default_model": default_id}


# ─── WebSocket Chat ──────────────────────────────────────────────────

def _start_naming(orch: Any, session_id: str, tag: str, message: str) -> asyncio.Task[str | None] | None:
    """Tag the chat, give its folder a quick name, and ask the AI for a title while the turn runs.

    Naming is cosmetic: any failure here leaves the chat unnamed, never stops the turn.
    """
    try:
        store = orch.conversation_store
        store.set_source(session_id, tag)
        if store.needs_ai_title(session_id) is not True:
            return None
        first = next((m.content for m in store.get_history(session_id)
                      if m.role == "user" and str(m.content).strip()), message)
        reserve_session_name(session_id, tag, quick_title(str(first)))
        pending = orch.title_for(str(first))
        return asyncio.ensure_future(pending) if inspect.isawaitable(pending) else None
    except Exception as exc:  # noqa: BLE001
        logger.debug(f"[ws] chat naming skipped: {exc}")
        return None


# The cheap models that write titles take 3 to 30 seconds. The answer's "done" no longer waits for
# them: the title is finished in the background and the page fetches it a little later.
NAMING_WAIT_S = 30
_naming_tasks: set[asyncio.Task[Any]] = set()


def _name_later(orch: Any, session_id: str, tag: str, task: asyncio.Task[str | None] | None) -> bool:
    """Finish the AI title after the turn, without holding up its "done". True when one is coming."""
    if task is None:
        return False
    later = asyncio.ensure_future(_finish_naming(orch, session_id, tag, task))
    _naming_tasks.add(later)
    later.add_done_callback(_naming_tasks.discard)
    return True


async def _finish_naming(orch: Any, session_id: str, tag: str, task: asyncio.Task[str | None] | None) -> str | None:
    """After the turn: keep the AI's title and rename the folder to match. Returns the new label."""
    if task is None:
        return None
    try:
        title = await asyncio.wait_for(task, timeout=NAMING_WAIT_S)
    except Exception:  # noqa: BLE001 - slow or failed: the quick title stays and the next turn asks again
        task.cancel()
        return None
    try:
        store = orch.conversation_store
        if not store.has_session(session_id):
            return None   # deleted while the title was being written: do not bring it back
        if isinstance(title, str) and title:
            store.set_title(session_id, title, ai=True)
        await asyncio.to_thread(name_session_folder, session_id, tag, str(store.get_session_meta(session_id).get("title", "")))
        return str(store.label(session_id))
    except Exception as exc:  # noqa: BLE001 - a folder that cannot be renamed keeps its name
        logger.debug(f"[ws] chat naming skipped: {exc}")
        return None


def _name_old_folders() -> int:
    """Give folders made before the naming a ``[web] <title>`` name. Runs once at start, nothing works in them then."""
    from brain.utils import workspace_context as wc

    store = get_orchestrator().conversation_store
    names = wc._read_names()
    done = 0
    for item in store.list_sessions():
        sid = item["session_id"]
        if not is_valid_session_id(sid) or sid in names or not (wc.SESSIONS_ROOT / sid).is_dir():
            continue
        if name_session_folder(sid, item.get("source") or "web", item.get("name") or ""):
            done += 1
    return done


async def _await_turn(websocket: WebSocket, turn: asyncio.Task[Any]) -> None:
    """Wait for a turn while listening, so the user can stop it.

    Only the stop button stops it. A page that goes away (a phone screen turning off, another
    app in front) leaves the turn running: its answer is saved, and the page picks it up again
    when it reconnects (``{"type": "attach"}``).

    Raises:
        asyncio.CancelledError: If the user pressed stop.
        WebSocketDisconnect: If the browser went away (the turn keeps running).
    """
    while not turn.done():
        incoming = asyncio.create_task(websocket.receive_text())
        await asyncio.wait({turn, incoming}, return_when=asyncio.FIRST_COMPLETED)
        if not incoming.done():
            incoming.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await incoming
            return
        try:
            raw = incoming.result()
        except WebSocketDisconnect:
            raise   # the turn is not cancelled: it finishes and saves its answer
        with contextlib.suppress(ValueError):
            if json.loads(raw).get("type") == "stop":
                turn.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await turn
                raise asyncio.CancelledError


def _terminal_allowed(connection: Request | WebSocket) -> bool:
    """A shell on this machine, sudo included: for the browser on this machine, the owner's Telegram (the page
    opened inside it proved who it is, brain/security/telegram_webapp.py), or anyone when the owner allows it."""
    from brain.security import telegram_webapp

    return (is_local_request(connection)
            or telegram_webapp.valid(connection.cookies.get(telegram_webapp.COOKIE))
            or os.getenv("WEB_TERMINAL_PUBLIC", "").strip().lower() in {"1", "true", "yes"})


class _TelegramWebApp(BaseModel):
    init_data: str = Field(default="", max_length=16384)


@app.post("/api/telegram/webapp")
async def telegram_webapp_login(payload: _TelegramWebApp) -> JSONResponse:
    """The page opened inside Telegram sends Telegram's signed data; the owner's gets the Terminal cookie."""
    from brain.security import telegram_webapp

    ok, why = await asyncio.to_thread(telegram_webapp.owner, payload.init_data)
    if not ok:
        raise HTTPException(403, why)
    response = JSONResponse({"owner": True, "terminal": True})
    response.set_cookie(telegram_webapp.COOKIE, telegram_webapp.issue(), max_age=telegram_webapp.MAX_AGE_S,
                        httponly=True, secure=True, samesite="strict", path="/")
    return response


@app.get("/api/terminal/status")
async def terminal_status(request: Request, session: str = Query("")) -> dict[str, Any]:
    allowed = _terminal_allowed(request)
    valid = bool(session) and is_valid_session_id(session)
    term = web_terminal.get(session) if valid else None
    explicit = os.getenv("SQUIDWINGS_WORKSPACE", "").strip()
    cwd = explicit or (str(session_workspace(session, create=False)) if valid else "")
    return {"allowed": allowed, "running": bool(term), "busy": bool(term and not term.at_prompt),
            "agent_command": term.agent_command if term else "", "cwd": cwd}


@app.get("/api/preview")
async def preview_list() -> dict[str, Any]:
    return {"previews": await asyncio.to_thread(preview.active)}


@app.post("/api/preview/open")
async def preview_open(request: Request) -> dict[str, Any]:
    """A link to the dev server on ``port``: local for a browser on this machine, a tunnel link from afar."""
    try:
        port = int((await request.json()).get("port"))
    except (AttributeError, TypeError, ValueError, RecursionError):   # not JSON, not an object, not a number
        raise HTTPException(status_code=400, detail="port must be a number") from None
    if not await asyncio.to_thread(preview.listening, port):
        raise HTTPException(status_code=404, detail=f"Belum ada server di port {port}.")
    if is_local_request(request):
        return {"port": port, "url": preview.local_url(port), "local": True}
    try:
        url = await preview.open_public(port)
    except (RuntimeError, ValueError, OSError) as exc:
        raise HTTPException(status_code=502, detail=f"Link publik gagal dibuat: {exc}") from exc
    return {"port": port, "url": url, "local": False, "ready_in": preview.ready_in(port)}


@app.websocket("/ws/terminal")
async def websocket_terminal(websocket: WebSocket, session: str = Query("")) -> None:
    """The chat's shell in the browser (xterm.js). See brain.utils.web_terminal.

    Client sends {"type": "input", "data": "..."}, {"type": "resize", "cols": n, "rows": n},
    or {"type": "restart"}. Server sends {"type": "output", "data": "..."} and {"type": "exit"}.
    """
    if not _terminal_allowed(websocket):
        await websocket.close(code=4403, reason="The terminal opens only on this computer or from the owner's Telegram "
                                                "(set WEB_TERMINAL_PUBLIC=true to allow anyone).")
        return
    if not is_valid_session_id(session):
        await websocket.close(code=4400, reason="Invalid session id")
        return
    await websocket.accept()
    explicit = os.getenv("SQUIDWINGS_WORKSPACE", "").strip()
    cwd = Path(explicit) if explicit else session_workspace(session)
    term = await web_terminal.open_terminal(session, cwd)
    queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=2048)

    def listener(data: bytes) -> None:
        with contextlib.suppress(asyncio.QueueFull):
            queue.put_nowait(data)

    history = term.subscribe(listener)

    async def pump() -> None:
        if history:
            await websocket.send_json({"type": "output", "data": history.decode("utf-8", errors="replace")})
        while True:
            chunk = await queue.get()
            # Batch what arrived meanwhile so a fast build log is not one message per read.
            while not queue.empty() and len(chunk) < 65536:
                chunk += queue.get_nowait()
            await websocket.send_json({"type": "output", "data": chunk.decode("utf-8", errors="replace")})

    sender = asyncio.create_task(pump())
    try:
        while True:
            message = await websocket.receive_json()
            kind = message.get("type") if isinstance(message, dict) else None
            if kind == "input":
                term.write(str(message.get("data", ""))[:65536])
            elif kind == "resize":
                term.resize(int(message.get("rows") or 30), int(message.get("cols") or 110))
            elif kind == "restart":
                term.unsubscribe(listener)
                web_terminal.close(session)
                term = await web_terminal.open_terminal(session, cwd)
                term.subscribe(listener)
            if not term.alive:
                await websocket.send_json({"type": "exit"})
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        sender.cancel()
        term.unsubscribe(listener)


async def _prepare_live_turn(
    orch: Any, live: live_turns.LiveTurn, session_id: str, message: str, override: str | None, *,
    locked: bool, images: list[str], continuation: bool,
) -> None:
    """Read the files the message brought (web/pending_uploads.py), classify, then run the turn."""
    try:
        await live_turns.wait_turn(live)
        if pending_uploads.BLOCK.search(message):
            message, pictures = await _read_pending(live, session_id, message)
            images = (images + pictures)[:MAX_CHAT_IMAGES]
        # Routed by what the user typed, not by an attached document (the orchestrator skips its own
        # classification when it is handed this one).
        classification, difficulty = orch.classifier.classify_with_difficulty(intent_of(message))
    except asyncio.CancelledError:
        live.emit({"type": "stopped"})   # stopped while the files were still being read
        live.finish()
        raise
    except Exception as exc:  # noqa: BLE001 - the page must hear about any failure
        logger.error(f"[ws] Preparing the turn failed: {exc}")
        live.emit({"type": "error", "content": str(exc)})
        live.finish()
        return
    live.emit({
        "type": "meta",
        "event": "classified",
        "task_type": classification.task_type.value,
        "difficulty": difficulty,
        "confidence": round(classification.confidence, 2),
        "continuation": continuation,
        "model": override or AUTO_MODEL,
    })
    await _run_live_turn(orch, live, session_id, message, override, locked=locked, images=images,
                         classification=classification, difficulty=difficulty)


async def _run_live_turn(
    orch: Any, live: live_turns.LiveTurn, session_id: str, message: str, override: str | None, *,
    locked: bool, images: list[str], classification: Any, difficulty: str,
) -> None:
    """One chat turn, start to finish, whether or not a browser is watching."""
    content_buf: list[str] = []
    thinking_buf: list[str] = []

    def on_content(chunk: str) -> None:
        content_buf.append(chunk)
        live.emit({"type": "content", "content": chunk})

    def on_reset() -> None:
        content_buf.clear()
        live.emit({"type": "reset"})

    def on_event(event: dict[str, Any]) -> None:
        live.emit({**event, "kind": event.get("type"), "type": "progress"})

    def on_thinking(chunk: str) -> None:
        thinking_buf.append(chunk)
        live.emit({"type": "thinking", "content": chunk})

    start_time = time.time()
    # "[web] <title>": a quick title now, the AI's own (at most 28 characters) once it answers
    title_task = _start_naming(orch, session_id, "web", message)
    # This chat's folder, vault, graph, and Ponytail mode.
    stack = session_stack.enter(session_id)
    # What the AI changes in the folder during this turn, whatever writes it (brain/utils/file_history.py).
    # Only a help: when the folder cannot be read, the turn goes on without it.
    folder = getattr(stack, "workspace", None)
    history = file_history.FileHistory(folder) if folder else None
    history_started = 0.0
    if history is not None:
        try:
            history_started = await asyncio.to_thread(history.begin)
        except OSError as exc:
            logger.warning(f"[ws] File history for {session_id} is off this turn: {exc}")
            history = None
    recorded = False

    async def record_files() -> None:
        nonlocal recorded
        if recorded or history is None:
            return
        recorded = True
        try:
            turn = await asyncio.to_thread(history.end, history_started, message, session_id)
        except OSError as exc:
            logger.warning(f"[ws] File history for {session_id} not recorded: {exc}")
            return
        if turn is not None:
            live.emit({"type": "files", "turn": turn.public()})

    try:
        response = await orch.process(
            user_input=message,
            session_id=session_id,
            override_model=override,
            model_locked=locked,
            stream=True,
            images=images,
            on_content_chunk=on_content,
            on_thinking_chunk=on_thinking,
            classification=classification,
            difficulty=difficulty,
            on_reset=on_reset,
            on_event=on_event,
        )
        # Send fallback buffered items if streaming didn't output chunks
        if not thinking_buf and response.thinking:
            live.emit({"type": "thinking", "content": response.thinking})
        if not content_buf and response.content:
            live.emit({"type": "content", "content": response.content})
        latency = (time.time() - start_time) * 1000
        await record_files()
        naming = _name_later(orch, session_id, "web", title_task)
        live.emit({
            "type": "done",
            "naming": naming,
            "model_used": response.model_used,
            "task_type": response.task_type,
            "difficulty": response.difficulty,
            "confidence": response.confidence,
            "prompt_tokens": response.prompt_tokens,
            "completion_tokens": response.completion_tokens,
            "total_tokens": response.total_tokens,
            "latency_ms": round(latency, 0),
            "iterations": response.iterations,
            "status": response.status.value if hasattr(response.status, "value") else str(response.status),
            "fallback_used": response.fallback_used,
            "harness": response.harness,
        })
    except asyncio.CancelledError:
        live.emit({"type": "stopped"})   # the stop button, the only thing that cancels a turn
    except Exception as proc_err:  # noqa: BLE001 - the page must hear about any failure
        logger.error(f"[ws] Orchestrator processing error: {proc_err}")
        live.emit({"type": "error", "content": str(proc_err)})
    finally:
        # A stopped or failed turn may still have written files: they are the AI's too.
        with contextlib.suppress(Exception):
            await asyncio.shield(record_files())
        live.finish()


async def _run_quick_turn(live: live_turns.LiveTurn, session_id: str, request: dict[str, str]) -> None:
    """A Menu cepat download as a chat turn: no model, the same history, the file shown under the answer."""
    orch = get_orchestrator()
    store = orch.conversation_store
    asked = quick_actions.label("video", request)
    started = time.time()
    title_task = None
    try:
        await live_turns.wait_turn(live)
        title_task = _start_naming(orch, session_id, "web", asked)
        workspace = Path(session_stack.enter(session_id).workspace)
        store.add_message(session_id, "user", asked)
        live.emit({"type": "progress", "kind": "status", "text": "Membaca info video"})
        info = await quick_actions.video_info(request["url"])
        title = str(info.get("title") or "video")
        what = {"mp3": "audionya (MP3)", "srt": "subtitlenya"}.get(request["choice"], f"video {request['choice']}p")
        live.emit({"type": "progress", "kind": "status", "text": f"Mengunduh {what}: {title[:80]}"})
        result = await quick_actions.download(request["url"], request["choice"], workspace)
        for relative in result["files"]:
            shared_files.add(workspace, relative)
        minutes = f"{int(info['duration_s']) // 60}:{int(info['duration_s']) % 60:02d}" if info.get("duration_s") else ""
        details = " · ".join(x for x in (str(info.get("channel") or ""), minutes, f"{result['size_mb']} MB" if result.get("size_mb") else "") if x)
        shown = "\n\n".join(shared_files.markdown(session_id, f, Path(f).name if f != result["file"] else title) for f in result["files"])
        answer = f"**{title}**" + (f"\n{details}" if details else "") + f"\n\n{shown}\n\nTersimpan di `{result['file']}`."
        live.emit({"type": "content", "content": answer})
        store.add_message(session_id, "assistant", answer, model_used="menu-cepat")
        naming = _name_later(orch, session_id, "web", title_task)
        live.emit({"type": "done", "naming": naming, "model_used": "menu-cepat", "total_tokens": 0,
                   "latency_ms": round((time.time() - started) * 1000), "status": "success"})
    except quick_actions.QuickActionError as exc:
        reason = f"Download tidak jadi: {exc}"
        store.add_message(session_id, "assistant", reason, model_used="menu-cepat", failed=True)
        live.emit({"type": "error", "content": reason})
    except asyncio.CancelledError:
        live.emit({"type": "stopped"})
    except Exception as exc:  # noqa: BLE001 - the page must hear about any failure
        logger.error(f"[ws] Menu cepat failed: {exc}")
        live.emit({"type": "error", "content": f"Download gagal: {exc}"})
    finally:
        live.finish()


async def _follow_live_turn(websocket: WebSocket, live: live_turns.LiveTurn) -> None:
    """Stream a live turn to this connection (from its start), listening for stop.

    Raises:
        WebSocketDisconnect: The browser went away. The turn keeps running.
    """
    q = live.subscribe()

    async def sender() -> None:
        try:
            while (item := await q.get()) is not None:
                await websocket.send_json(item)
        except Exception as ex:  # noqa: BLE001 - a closed socket ends this follower only
            logger.debug(f"[ws] Sender error: {ex}")

    sender_task = asyncio.create_task(sender())
    try:
        if live.task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await _await_turn(websocket, live.task)
        await sender_task
    finally:
        live.unsubscribe(q)
        if not sender_task.done():
            sender_task.cancel()


@app.websocket("/ws/chat")
async def websocket_chat(websocket: WebSocket) -> None:
    """WebSocket endpoint for real-time streaming chat.

    Client sends: {"message": "...", "session_id": "..."}
    Server sends:
        {"type": "meta", ...}
        {"type": "thinking", "content": "..."}
        {"type": "content", "content": "..."}
        {"type": "done", ...}
        {"type": "error", "content": "..."}
    """
    await websocket.accept()
    logger.info("[ws] Client connected")

    try:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                data = None
            # A stop that arrives after the turn already finished has nothing to stop.
            if isinstance(data, dict) and data.get("type") == "stop":
                continue
            # A page (re)opening a chat: follow the answer still being written there, from its start.
            if isinstance(data, dict) and data.get("type") == "attach":
                attach_id = str(data.get("session_id") or "")
                live = live_turns.get(attach_id) if is_valid_session_id(attach_id) else None
                if live is None or (live.finished and not data.get("include_finished")):
                    await websocket.send_json({"type": "attach", "running": False, "session_id": attach_id})
                    continue
                await websocket.send_json({"type": "attach", "running": True, "session_id": attach_id,
                                           "message": live.message, "started": live.started})
                await _follow_live_turn(websocket, live)
                continue
            # Menu cepat: a direct action (a video download) runs here without a model, as a turn of its own.
            if isinstance(data, dict) and data.get("type") == "quick":
                quick_session = str(data.get("session_id") or "") or generate_session_id()
                if not is_valid_session_id(quick_session):
                    await websocket.send_json({"type": "error", "content": "Invalid session id"})
                    continue
                raw_inputs = data.get("inputs")
                inputs: dict[str, Any] = raw_inputs if isinstance(raw_inputs, dict) else {}
                request = {"url": str(inputs.get("url") or "")[:2000].strip(), "choice": str(inputs.get("choice") or "720")[:10]}
                live = live_turns.start(quick_session, quick_actions.label("video", request))
                live.task = asyncio.create_task(_run_quick_turn(live, quick_session, request))
                await _follow_live_turn(websocket, live)
                continue
            if not isinstance(data, dict) or not isinstance(data.get("message"), str):
                await websocket.send_json({"type": "error", "content": "Malformed request"})
                continue

            message = data["message"].strip()
            session_id = data.get("session_id") or generate_session_id()

            if not message:
                await websocket.send_json({"type": "error", "content": "Empty message"})
                continue
            # The id becomes a file name on disk; never trust the client's value.
            if not is_valid_session_id(session_id):
                await websocket.send_json({"type": "error", "content": "Invalid session id"})
                continue

            orch = get_orchestrator()
            selected = _override_models.get(session_id) or default_model_id()
            # None lets the orchestrator route by task type and difficulty.
            override: str | None = None if selected == AUTO_MODEL else selected
            if override and not get_orchestrator().registry.get(override):
                override = default_model_id()

            # A bare "lanjutkan" carries no intent of its own: keep it on the
            # model that produced the previous answer so the thread of the
            # truncated work is not lost to a fresh routing decision.
            is_continue = rust_core.core().classifier.is_continuation(message)
            if is_continue and override in (None, default_model_id()):
                resume_model = orch.conversation_store.get_last_used_model(session_id)
                if resume_model and orch.registry.get(resume_model):
                    override = resume_model

            # The turn runs as its own task and records everything it sends (web/live_turns.py):
            # a phone that sleeps or switches apps loses this connection, not the answer.
            live = live_turns.start(session_id, message)
            images = [
                u for u in (data.get("images") or [])
                if isinstance(u, str) and u.startswith("data:image/")
            ][:MAX_CHAT_IMAGES]
            # From the Studio's chat panel: this turn edits one video, with the editor's context.
            studio_token = studio_context.set_current(studio_context.clean(data.get("studio"))) if studio_context else None
            try:
                live.task = asyncio.create_task(_prepare_live_turn(
                    orch, live, session_id, message, override,
                    # A model picked in the selector stays the model: its errors are shown, never routed around.
                    locked=selected != AUTO_MODEL, images=images, continuation=is_continue,
                ))
            finally:
                if studio_context:
                    studio_context.reset(studio_token)   # the turn task keeps its own copy
            await _follow_live_turn(websocket, live)

    except WebSocketDisconnect:
        logger.info("[ws] Client disconnected")
    except Exception as e:
        logger.error(f"[ws] Error: {e}")
        with contextlib.suppress(Exception):
            await websocket.send_json({"type": "error", "content": str(e)})


# ─── Run ─────────────────────────────────────────────────────────────

def run_server(
    host: str = "127.0.0.1",
    port: int = 8080,
    enable_tunnel: bool = False,
) -> None:
    """Run a local web server; public tunneling is explicitly opt-in."""
    import uvicorn

    from brain.utils.tunnel import CloudflareTunnel, get_current_tunnel

    if enable_tunnel or not is_loopback_host(host):
        open_to_public()

    tunnel_instance = None
    if enable_tunnel and get_current_tunnel() is None:
        tunnel = CloudflareTunnel(port=port)
        public_url = tunnel.start()
        if public_url:
            logger.info(f"[web] Cloudflare Tunnel active: {public_url}")
            send_access_link(public_url)
        tunnel_instance = tunnel

    try:
        uvicorn.run(app, host=host, port=port)
    finally:
        if tunnel_instance:
            tunnel_instance.stop()


if __name__ == "__main__":
    run_server()
