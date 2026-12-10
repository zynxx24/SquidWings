"""HTTP and Server-Sent Events API of Grup AI (brain/agent/group_chat.py)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from brain.agent import group_presets
from brain.agent.group_chat import (
    MAX_FILES,
    MAX_MEMBERS,
    MAX_ROUNDS,
    MAX_TEXT,
    PAGE,
    Group,
    GroupChat,
)
from web import pending_uploads

router = APIRouter(prefix="/api/groups", tags=["AI groups"])
MessageId = Annotated[int | None, Query(ge=0, le=2**62)]   # SQLite holds 63-bit integers


class MemberInput(BaseModel):
    id: str = Field(default="", max_length=20)
    name: str = Field(default="", max_length=80)
    job: str = Field(default="", max_length=120)
    model_id: str = Field(default="auto", max_length=160)
    instructions: str = Field(default="", max_length=4000)
    admin: bool = False
    color: int | None = Field(default=None, ge=0, le=100)


class GroupInput(BaseModel):
    name: str = Field(default="", max_length=100)
    topic: str = Field(default="", max_length=1000)
    members: list[MemberInput] = Field(default_factory=list, max_length=MAX_MEMBERS + 10)
    reply_mode: str = Field(default="admin", max_length=10)
    power: str = Field(default="normal", max_length=10)
    max_rounds: int = Field(default=4, ge=1, le=MAX_ROUNDS)
    admin_adds: bool = True


class SendInput(BaseModel):
    text: str = Field(default="", max_length=MAX_TEXT)
    reply_to: int | None = Field(default=None, ge=1)
    # Tokens from POST /api/upload.
    files: list[str] = Field(default_factory=list, max_length=MAX_FILES)


def service(request: Request) -> GroupChat:
    chat: GroupChat | None = getattr(request.app.state, "group_chat", None)
    if chat is None:
        raise HTTPException(503, "Grup AI belum siap. Coba lagi sebentar.")
    return chat


def found(chat: GroupChat, group_id: str) -> Group:
    group = chat.store.get(group_id)
    if group is None:
        raise HTTPException(404, "Grup tidak ditemukan")
    return group


@router.get("")
async def list_groups(request: Request) -> dict[str, Any]:
    chat = service(request)
    return {"groups": [chat.view(group) for group in chat.store.groups()]}


@router.get("/presets")
async def presets(request: Request) -> dict[str, Any]:
    """The jobs to pick a member from, and the example groups."""
    service(request)
    return {"jobs": group_presets.jobs(), "examples": group_presets.examples()}


@router.get("/events")
async def events(request: Request) -> StreamingResponse:
    chat = service(request)

    async def generate() -> AsyncIterator[str]:
        yield ": ok\n\n"
        async for event in chat.stream():
            if await request.is_disconnected():
                break
            yield ": ping\n\n" if event.get("type") == "ping" else f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no",
    })


@router.post("")
async def create_group(payload: GroupInput, request: Request) -> dict[str, Any]:
    chat = service(request)
    await _models_ready(chat, payload)
    try:
        return chat.view(chat.create(payload.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.put("/{group_id}")
async def update_group(group_id: str, payload: GroupInput, request: Request) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    await _models_ready(chat, payload)
    try:
        return chat.view(chat.update(group_id, payload.model_dump()))
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _models_ready(chat: GroupChat, payload: GroupInput) -> None:
    """Just after a start the models are still being fetched; a picked one must not be called unknown for that."""
    if any(m.model_id not in {"", "auto"} and chat.orchestrator.registry.get(m.model_id) is None for m in payload.members):
        from web.server import ensure_models

        await ensure_models()


@router.delete("/{group_id}")
async def delete_group(group_id: str, request: Request) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    await chat.delete(group_id)
    return {"ok": True}


@router.get("/{group_id}/messages")
async def messages(group_id: str, request: Request, before: MessageId = None,
                   after: MessageId = None) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    items = chat.store.messages(group_id, before=before, after=after, limit=PAGE)
    return {"messages": items, "more": len(items) == PAGE}


@router.post("/{group_id}/messages")
async def send(group_id: str, payload: SendInput, request: Request) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    files = []
    for token in payload.files:
        kept = await asyncio.to_thread(pending_uploads.take, token)
        if kept is None:
            raise HTTPException(410, "File lampiran sudah tidak ada di server. Lampirkan lagi.")
        files.append(kept)
    try:
        return {"message": chat.send(group_id, payload.text, payload.reply_to, files)}
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/{group_id}/read")
async def read(group_id: str, request: Request) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    chat.mark_read(group_id)
    return {"ok": True}


@router.post("/{group_id}/stop")
async def stop(group_id: str, request: Request) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    await chat.stop(group_id)
    return {"ok": True}


@router.post("/{group_id}/clear")
async def clear(group_id: str, request: Request) -> dict[str, Any]:
    chat = service(request)
    found(chat, group_id)
    return chat.view(await chat.clear(group_id))
