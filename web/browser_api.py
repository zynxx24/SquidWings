"""The digital assistant's login form: the user types a site's email and password here, never in the chat.

``/browser/login`` is a small page of this app (behind the same access PIN as the rest when opened remotely).
The values go straight to ``brain.browser.logins``, encrypted, and the page only ever gets masked emails back.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

from brain.browser import logins

router = APIRouter(tags=["Asisten digital"])
PAGE = Path(__file__).resolve().parent / "static" / "browser" / "login.html"


def _same_origin(request: Request) -> None:
    """A JSON body from this app's own page only: another site cannot post a login into the store."""
    if "application/json" not in request.headers.get("content-type", ""):
        raise HTTPException(status_code=415, detail="Kirim sebagai JSON dari halaman login aplikasi ini.")
    origin = request.headers.get("origin", "")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="Permintaan dari situs lain ditolak.")


@router.get("/browser/login", response_class=HTMLResponse)
async def login_page() -> HTMLResponse:
    return HTMLResponse(PAGE.read_text(encoding="utf-8"), headers={"Cache-Control": "no-store"})


@router.get("/api/browser/logins")
async def login_list() -> dict[str, Any]:
    return {"logins": await asyncio.to_thread(logins.entries)}


@router.post("/api/browser/logins")
async def login_save(request: Request) -> dict[str, Any]:
    _same_origin(request)
    payload = await request.json()
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Isi situs, email, dan password.")
    try:
        saved = await asyncio.to_thread(logins.save, str(payload.get("site") or ""), str(payload.get("email") or ""),
                                        str(payload.get("password") or ""))
    except logins.LoginError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"saved": saved}


@router.delete("/api/browser/logins/{entry_id}")
async def login_delete(entry_id: str, request: Request) -> dict[str, Any]:
    origin = request.headers.get("origin", "")
    if origin and origin.split("://", 1)[-1] != request.headers.get("host", ""):
        raise HTTPException(status_code=403, detail="Permintaan dari situs lain ditolak.")
    if not await asyncio.to_thread(logins.delete, entry_id):
        raise HTTPException(status_code=404, detail="Login itu tidak ada.")
    return {"deleted": entry_id}
