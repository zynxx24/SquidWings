"""HTTP and Server-Sent Events API for collaborative AI teams."""

from __future__ import annotations

import asyncio
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import asdict
from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from brain.agent import telegram_widgets
from brain.agent.team_flow import normalize_node_config, render_template, to_flow
from brain.agent.team_orchestrator import MAX_TEAM_MEMBERS, team_templates
from brain.agent.team_outputs import OutputError, check_database, database_options, send_telegram
from brain.config import credentials
from brain.utils import rust_core
from web.router_api import admin

router = APIRouter(prefix="/api/teams", tags=["AI teams"])
# The pages Telegram buttons open, also on the web server itself for an own domain or the --tunnel address.
pages_router = APIRouter(tags=["AI teams"])


class MemberInput(BaseModel):
    id: str | None = Field(default=None, max_length=40)
    name: str = Field(min_length=1, max_length=60)
    role: str = Field(default="", max_length=120)
    model_id: str = Field(default="", max_length=160)
    instructions: str = Field(default="", max_length=4000)
    depends_on: list[str] = Field(default_factory=list, max_length=MAX_TEAM_MEMBERS)
    kind: str = Field(default="agent", max_length=20)
    branch: str = Field(default="", max_length=1)
    config: dict[str, Any] = Field(default_factory=dict)


class TeamInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    members: list[MemberInput] = Field(min_length=1, max_length=MAX_TEAM_MEMBERS)
    lead_id: str | None = None
    reviewer_id: str | None = None
    schedule: dict[str, Any] = Field(default_factory=dict)
    mode: str = Field(default="standard", max_length=20)
    style: str = Field(default="team", max_length=10)
    starts: list[str] = Field(default_factory=list, max_length=MAX_TEAM_MEMBERS)
    layout: dict[str, list[float]] = Field(default_factory=dict)
    active: bool = True
    folder: str = Field(default="team", max_length=300)
    loops: list[dict[str, Any]] = Field(default_factory=list, max_length=MAX_TEAM_MEMBERS)
    inputs: list[dict[str, Any]] = Field(default_factory=list, max_length=100)


def team_view(team: Any) -> dict[str, Any]:
    """A saved team for the page. An older lead-and-reviewer team also carries how it looks as a plain flow,
    so the editor can show every connection; it becomes a flow when saved."""
    data = asdict(team)
    if data.get("style") != "flow":
        members, starts = to_flow(data["members"], data.get("lead_id"), data.get("reviewer_id"))
        data["as_flow"] = {"members": members, "starts": starts}
    return data


def template_view(template: dict[str, Any]) -> dict[str, Any]:
    members, starts = to_flow(template["members"], template.get("lead_id"), template.get("reviewer_id"))
    return {**template, "members": members, "starts": starts, "lead_id": None, "reviewer_id": None, "style": "flow"}


class RunInput(BaseModel):
    # Empty is fine: a flow that starts with a table or a template needs no typed input.
    task: str = Field(default="", max_length=50_000)
    # The answers to the flow's questions, by key.
    inputs: dict[str, str] = Field(default_factory=dict)


def service(request: Request) -> Any:
    manager = getattr(request.app.state, "team_orchestrator", None)
    if manager is None:
        raise HTTPException(503, "Team service is not available")
    return manager


def member_data(member: MemberInput) -> dict[str, Any]:
    return member.model_dump()


@router.get("")
async def list_teams(request: Request) -> dict[str, Any]:
    manager = service(request)
    return {"teams": [team_view(team) for team in manager.store.list_teams()]}


@router.get("/templates")
async def list_templates(request: Request) -> dict[str, Any]:
    manager = service(request)
    models = [m.id for m in manager.orchestrator.registry.get_all() if m.supports_tools]
    if not models:
        # Just after a start the models are still being fetched: wait for that sync instead of answering with
        # an empty list (the page would show no templates until it is reloaded).
        from web.server import ensure_models

        await ensure_models()
        models = [m.id for m in manager.orchestrator.registry.get_all() if m.supports_tools]
    return {"templates": [template_view(t) for t in team_templates(models)]}


@router.get("/folders")
async def folders(request: Request) -> dict[str, Any]:
    """The chat folders a flow can work in, newest first, so Telegram and a web chat can share one workspace."""
    service(request)
    from brain.utils import workspace_context

    root = workspace_context.SESSIONS_ROOT
    found = []
    if root.is_dir():
        for folder in root.iterdir():
            if folder.is_dir() and not folder.name.startswith("."):
                with contextlib.suppress(OSError):
                    found.append({"id": f"s:{folder.name}", "name": folder.name, "modified": folder.stat().st_mtime})
    return {"folders": sorted(found, key=lambda f: f["modified"], reverse=True)}


@router.get("/integrations")
async def integrations(request: Request) -> dict[str, Any]:
    """What a flow can deliver to. Says what is set up, never the secrets themselves."""
    service(request)
    return {
        "telegram": {"ready": bool(credentials.get("telegram_bot_token")), "default_chat": bool(credentials.get("telegram_chat_id")),
                     "pages": service(request).pages.status()},
        "search": {"brave": bool(credentials.get("brave_search_api_key")), "searxng": bool(credentials.get("searxng_url"))},
        "databases": database_options(),
    }


# ---------------------------------------------------------------- credentials (Kredensial tab)


@router.get("/credentials")
async def list_credentials() -> dict[str, Any]:
    """Every key and ID a flow can use: set or not, from the page or .env. Secrets come back masked."""
    return credentials.public()


class CredentialsInput(BaseModel):
    values: dict[str, str] = Field(default_factory=dict)


@router.put("/credentials", dependencies=[Depends(admin)])
async def save_credentials(payload: CredentialsInput) -> dict[str, Any]:
    """Save keys typed on the page. An empty value removes the page's copy, so .env applies again."""
    try:
        credentials.get_store().update(payload.values)
    except credentials.CredentialError as exc:
        raise HTTPException(422, str(exc)) from exc
    return credentials.public()


class CredentialTest(BaseModel):
    group: str = Field(pattern=r"^(telegram|search|database|voice|google)$")
    database: str = Field(default="", max_length=20)


async def _test_search() -> list[str]:
    done = []
    async with httpx.AsyncClient(timeout=12) as client:
        key = credentials.get("brave_search_api_key")
        if key:
            try:
                response = await client.get("https://api.search.brave.com/res/v1/web/search", params={"q": "test", "count": "1"},
                                            headers={"Accept": "application/json", "X-Subscription-Token": key})
            except httpx.HTTPError as exc:
                raise OutputError(f"Tidak bisa menghubungi Brave ({type(exc).__name__}).") from None
            if response.status_code != 200:
                raise OutputError(f"Brave menolak key ini ({response.status_code}).")
            done.append("Brave")
        url = credentials.get("searxng_url").rstrip("/")
        if url:
            try:
                response = await client.get(f"{url}/search", params={"q": "test", "format": "json"})
                response.raise_for_status()
                response.json()
            except (httpx.HTTPError, ValueError) as exc:
                raise OutputError(f"SearXNG tidak menjawab JSON: {type(exc).__name__}. Aktifkan format json di settings.yml.") from None
            done.append("SearXNG")
    if not done:
        raise OutputError("Belum ada key Brave atau URL SearXNG. Tool web search tetap jalan dengan pencarian bawaan.")
    return done


async def _test_voice() -> str:
    """List the account's voices: proves the key works without spending a character."""
    from tools.toolbox import voice_tools

    out = await voice_tools.voice_list(engine="elevenlabs")
    if not out.get("ok"):
        raise OutputError(out.get("error") or voice_tools.SETUP)
    quota = out.get("quota") or {}
    left = ""
    if isinstance(quota.get("characters_left"), int):
        number = f"{quota['characters_left']:,}".replace(",", ".")  # Indonesian thousands: 8.800
        left = f", sisa {number} karakter"
    return f"ElevenLabs tersambung: {out['count']} suara{left}."


def _test_google() -> str:
    """Ask Google for a token with the saved key: proves the key is real, without touching any spreadsheet."""
    from brain.utils.datastore import DataError
    from brain.utils.datastore.sheets import SheetsBackend, parse_service_account

    try:
        email = SheetsBackend("", parse_service_account(credentials.get("google_service_account"))).verify_account()
    except DataError as exc:
        raise OutputError(str(exc)) from None
    return f"Google menerima kuncinya. Bagikan spreadsheet ke {email} sebagai Editor supaya bisa dipakai."


@router.post("/credentials/test", dependencies=[Depends(admin)])
async def test_credentials(payload: CredentialTest) -> dict[str, Any]:
    """Try the saved keys for real: a Telegram message, a one-result search, the ElevenLabs voices, or a database."""
    try:
        if payload.group == "telegram":
            await send_telegram("Tes dari SquidWings: Telegram sudah tersambung.")
            return {"ok": True, "message": "Pesan tes terkirim ke chat Telegram."}
        if payload.group == "search":
            done = await _test_search()
            return {"ok": True, "message": f"{' dan '.join(done)} menjawab."}
        if payload.group == "voice":
            return {"ok": True, "message": await _test_voice()}
        if payload.group == "google":
            return {"ok": True, "message": await asyncio.to_thread(_test_google)}
        await check_database(payload.database or "sqlite")
        return {"ok": True, "message": "Database tersambung."}
    except OutputError as exc:
        raise HTTPException(422, str(exc)) from exc


class TelegramTest(BaseModel):
    chat_id: str = Field(default="", max_length=70)


@router.post("/telegram/test")
async def test_telegram(payload: TelegramTest, request: Request) -> dict[str, bool]:
    service(request)
    try:
        await send_telegram("Tes dari SquidWings: Telegram sudah tersambung.", payload.chat_id.strip())
    except OutputError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"sent": True}


class TelegramPreview(BaseModel):
    config: dict[str, Any] = Field(default_factory=dict)
    input: str = Field(default="", max_length=1_000_000)
    team_name: str = Field(default="", max_length=100)


@router.post("/telegram/preview")
async def telegram_preview(payload: TelegramPreview) -> dict[str, Any]:
    """How a Telegram node's message will look, without sending it: the formatted parts and the buttons."""
    try:
        config = normalize_node_config("telegram", payload.config, ())
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    from datetime import datetime

    from brain.agent.team_flow import clock_values, json_values

    # The same names a run fills, so the preview shows the date and the fields as they will be.
    values = {**json_values(payload.input), "input": payload.input, "task": payload.input, "team": payload.team_name,
              **clock_values(datetime.now())}
    message = render_template(str(config.get("text") or ""), values) if config.get("text") else payload.input
    style = str(config.get("style") or "auto")
    composed = rust_core.core().telegram.compose(message, style, summarize=style == "auto" and not config.get("no_summary"))
    buttons = [{"label": render_template(b["label"], values), "kind": b["kind"]} for b in config.get("buttons") or []]
    if composed.cut and not any(b["kind"] == "web" for b in buttons):
        buttons.insert(0, {"label": "Buka lengkap", "kind": "web"})
    return {"parts": composed.parts, "html": composed.html, "cut": composed.cut, "buttons": buttons}


class WidgetsInput(BaseModel):
    widgets: list[dict[str, Any]] = Field(default_factory=list, max_length=telegram_widgets.MAX_WIDGETS)
    push: bool = True


def widgets_view(widgets: list[telegram_widgets.Widget], pushed: str = "") -> dict[str, Any]:
    return {"widgets": [w.as_dict() for w in widgets], "kinds": telegram_widgets.KINDS,
            "max": telegram_widgets.MAX_WIDGETS, "max_label": telegram_widgets.MAX_LABEL, "pushed": pushed}


@router.get("/telegram/widgets")
async def get_telegram_widgets() -> dict[str, Any]:
    """The owner's buttons under Telegram's message box."""
    return widgets_view(telegram_widgets.store().load())


@router.put("/telegram/widgets", dependencies=[Depends(admin)])
async def save_telegram_widgets(payload: WidgetsInput) -> dict[str, Any]:
    """Save the buttons. With ``push`` the owner's chat gets them at once (Telegram shows a new keyboard only
    with a message)."""
    try:
        widgets = telegram_widgets.store().save(payload.widgets)
    except telegram_widgets.WidgetError as exc:
        raise HTTPException(422, str(exc)) from exc
    pushed = ""
    owner = credentials.get("telegram_chat_id")
    if payload.push and owner and credentials.get("telegram_bot_token"):
        await telegram_widgets.send_card(owner, "⌨️ Tombol diperbarui dari web.", widgets)
        pushed = "terkirim ke Telegram"
    return widgets_view(widgets, pushed)


@router.delete("/telegram/widgets", dependencies=[Depends(admin)])
async def reset_telegram_widgets() -> dict[str, Any]:
    return widgets_view(telegram_widgets.store().reset())


@router.get("/{team_id}/events")
async def team_events(team_id: str, request: Request) -> StreamingResponse:
    """Every run of one flow as it happens, whatever started it: the web, Telegram, or a schedule."""
    manager = service(request)
    if manager.store.get_team(team_id) is None:
        raise HTTPException(404, "Team not found")

    async def generate() -> AsyncIterator[str]:
        yield ": ok\n\n"
        async for event in manager.stream_team(team_id):
            if await request.is_disconnected():
                break
            if event.get("type") == "ping":
                yield ": ping\n\n"
                continue
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@pages_router.get("/v/{token}", response_class=HTMLResponse)
async def telegram_page(token: str, request: Request) -> HTMLResponse:
    body = service(request).pages.store.render(token)
    if body is None:
        return HTMLResponse("<!doctype html><meta charset=utf-8><p>Halaman ini tidak ada atau sudah kedaluwarsa.</p>", status_code=404)
    return HTMLResponse(body, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex", "Referrer-Policy": "no-referrer"})


class NodeTest(BaseModel):
    member: MemberInput
    input: str = Field(default="", max_length=1_000_000)
    task: str = Field(default="", max_length=50_000)
    team_name: str = Field(default="", max_length=100)


@router.post("/node-test")
async def test_node(payload: NodeTest, request: Request) -> dict[str, Any]:
    """Run one node on a sample input and show what it would send on, without running the flow."""
    member = {**payload.member.model_dump(), "depends_on": [], "branch": ""}
    try:
        result: dict[str, Any] = await service(request).test_node(member, payload.input, payload.task, payload.team_name)
        return result
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("", status_code=201)
async def create_team(payload: TeamInput, request: Request) -> dict[str, Any]:
    try:
        team = service(request).create_team(
            payload.name, payload.description, [member_data(m) for m in payload.members], payload.lead_id,
            payload.reviewer_id, payload.schedule, payload.mode, payload.style, payload.starts, payload.layout,
            payload.active, payload.folder, payload.loops, payload.inputs,
        )
        return team_view(team)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/{team_id}")
async def update_team(team_id: str, payload: TeamInput, request: Request) -> dict[str, Any]:
    try:
        team = await service(request).update_team(
            team_id, payload.name, payload.description, [member_data(m) for m in payload.members], payload.lead_id,
            payload.reviewer_id, payload.schedule, payload.mode, payload.style, payload.starts, payload.layout,
            payload.active, payload.folder, payload.loops, payload.inputs,
        )
        return team_view(team)
    except KeyError as exc:
        raise HTTPException(404, "Team not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


class ActiveInput(BaseModel):
    active: bool


@router.put("/{team_id}/active")
async def set_active(team_id: str, payload: ActiveInput, request: Request) -> dict[str, Any]:
    try:
        return team_view(service(request).set_active(team_id, payload.active))
    except KeyError as exc:
        raise HTTPException(404, "Team not found") from exc


@router.delete("/{team_id}")
async def delete_team(team_id: str, request: Request) -> dict[str, bool]:
    if not await service(request).delete_team(team_id):
        raise HTTPException(404, "Team not found")
    return {"deleted": True}


@router.get("/{team_id}/runs")
async def list_runs(team_id: str, request: Request) -> dict[str, Any]:
    manager = service(request)
    if manager.store.get_team(team_id) is None:
        raise HTTPException(404, "Team not found")
    return {"runs": [asdict(run) for run in manager.store.list_runs(team_id)]}


@router.post("/{team_id}/runs", status_code=202)
async def start_run(team_id: str, payload: RunInput, request: Request) -> dict[str, Any]:
    try:
        manager = service(request)
        team = manager.store.get_team(team_id)
        title = "" if payload.task.strip() or payload.inputs or team is None else team.name[:28]
        run = await manager.start_run(team_id, payload.task, title=title, inputs=payload.inputs)
        return asdict(run)
    except KeyError as exc:
        raise HTTPException(404, "Team not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> dict[str, Any]:
    run = service(request).store.get_run(run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    return asdict(run)


@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, request: Request) -> dict[str, Any]:
    try:
        return asdict(await service(request).cancel_run(run_id))
    except KeyError as exc:
        raise HTTPException(404, "Run not found") from exc


@router.get("/runs/{run_id}/events")
async def run_events(run_id: str, request: Request) -> StreamingResponse:
    manager = service(request)
    if manager.store.get_run(run_id) is None:
        raise HTTPException(404, "Run not found")

    async def generate() -> AsyncIterator[str]:
        async for event in manager.stream_events(run_id):
            if await request.is_disconnected():
                break
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })
