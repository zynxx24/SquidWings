"""Menu cepat for the web chat: the action list, the auto menu for a message, the instruction an agent action
sends, a video link's qualities, and the clients' own buttons (brain/utils/client_menu.py). The direct download itself runs as a chat turn over the chat WebSocket
(``{"type": "quick"}`` in ``web/server.py``), so it streams and stays in the chat's history."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from brain.utils import client_menu
from brain.utils import quick_actions as qa

router = APIRouter(prefix="/api/quick", tags=["Menu cepat"])
MAX_PHOTO_BYTES = 25 * 1024 * 1024


class SuggestInput(BaseModel):
    text: str = Field(default="", max_length=20_000)
    files: list[str] = Field(default_factory=list, max_length=20)


class PromptInput(BaseModel):
    action: str = Field(min_length=1, max_length=40)
    inputs: dict[str, str] = Field(default_factory=dict)


class RowsInput(BaseModel):
    rows: list[dict[str, str | int]] = Field(min_length=1, max_length=60)
    accept: bool = False


class InfoInput(BaseModel):
    url: str = Field(min_length=8, max_length=2000)


@router.get("/actions")
async def actions() -> dict[str, Any]:
    return {"actions": qa.catalog()}


@router.post("/suggest")
async def suggest(payload: SuggestInput) -> dict[str, Any]:
    return {"suggestions": [vars(s) for s in qa.suggest(payload.text, payload.files)]}


@router.post("/prompt")
async def prompt(payload: PromptInput) -> dict[str, Any]:
    if payload.action not in qa.BY_ID:
        raise HTTPException(404, "Aksi tidak ada.")
    inputs = {k: v[:2000] for k, v in payload.inputs.items() if k in {"file", "url", "note", "choice", "folder"}}
    try:
        return {"message": qa.prompt(payload.action, inputs), "label": qa.label(payload.action, inputs)}
    except qa.QuickActionError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/video-info")
async def video_info(payload: InfoInput) -> dict[str, Any]:
    try:
        info = await qa.video_info(payload.url.strip())
    except qa.QuickActionError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"title": info.get("title") or "", "channel": info.get("channel") or "", "duration_s": info.get("duration_s"),
            "site": info.get("site") or "", "choices": [vars(c) for c in qa.video_choices(info)]}


def _client(menu_id: str) -> client_menu.Menu:
    try:
        return client_menu.get(menu_id)
    except client_menu.MenuError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.get("/clients")
def clients() -> dict[str, Any]:
    return {"clients": [menu.public() for menu in client_menu.menus()]}


@router.post("/clients/{menu_id}/read")
async def client_read(menu_id: str, request: Request) -> dict[str, Any]:
    """One photo (the raw body) read into the fields of a bill. Nothing is saved."""
    _client(menu_id)
    photo = bytearray()
    async for chunk in request.stream():
        photo.extend(chunk)
        if len(photo) > MAX_PHOTO_BYTES:
            raise HTTPException(413, "Foto lebih dari 25 MB. Kecilkan dulu.")
    if not photo:
        raise HTTPException(400, "Fotonya kosong.")
    try:
        return await asyncio.to_thread(client_menu.read_photo, bytes(photo))
    except client_menu.MenuError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.post("/clients/{menu_id}/rows")
def client_add(menu_id: str, payload: RowsInput) -> dict[str, Any]:
    menu = _client(menu_id)
    try:
        return client_menu.add(menu, payload.rows, payload.accept)
    except client_menu.MenuError as exc:
        raise HTTPException(422, str(exc)) from exc


@router.get("/clients/{menu_id}/csv")
def client_csv(menu_id: str) -> FileResponse:
    menu = _client(menu_id)
    if not menu.csv.is_file():
        raise HTTPException(404, "CSV-nya belum ada. Tambahkan data dulu.")
    return FileResponse(menu.csv, media_type="text/csv", filename=menu.csv.name)
