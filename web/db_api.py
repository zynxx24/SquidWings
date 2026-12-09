"""HTTP API of the harness database (brain/utils/harness_db.py, rust/core/src/db/) for the Database page.

Reading is open to whoever passed the access PIN; every change (and SQL, which can change anything) also needs the
router PIN from outside this computer, like the Data tab and the router page (web/router_api.py ``can_edit``).
Exports are written by Rust to a temporary file and sent as a download, so big tables never pass through JSON.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from starlette.background import BackgroundTask

from brain.utils import harness_db
from web import pending_uploads
from web.router_api import can_edit

router = APIRouter(prefix="/api/db", tags=["harness database"])

READ = {"databases", "tables", "schema", "relations", "rows", "stats", "check", "layout_get"}
WRITE = {"create_db", "drop_db", "rename_db", "copy_db", "vacuum", "layout_set", "create_table", "drop_table",
         "rename_table", "copy_table", "empty_table", "add_column", "rename_column", "drop_column", "alter_table",
         "create_index", "drop_index", "add_relation", "drop_relation", "insert", "update", "delete", "query"}
FORMATS = {"csv": "text/csv", "json": "application/json", "sql": "application/sql"}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]+")


class CallInput(BaseModel):
    action: str = Field(max_length=40)
    model_config = {"extra": "allow"}


class ImportInput(BaseModel):
    db: str = Field(max_length=64)
    table: str = Field(default="", max_length=64)
    format: str = Field(max_length=8)
    file: str = Field(max_length=200)     # token from POST /api/upload


async def _run(action: str, **request: Any) -> dict[str, Any]:
    try:
        return await asyncio.to_thread(harness_db.call, action, **request)
    except harness_db.DbError as exc:
        raise HTTPException(422, str(exc)) from exc


def _guard(request: Request, pin: str | None) -> None:
    if not can_edit(request, pin):
        raise HTTPException(403, "Mengubah database dari luar komputer ini butuh PIN router. Isi PIN di halaman Router.")


@router.post("/call")
async def call(payload: CallInput, request: Request, x_router_pin: str | None = Header(default=None)) -> dict[str, Any]:
    """One action of the database: reads freely, changes with the router PIN from outside."""
    body = payload.model_dump()
    action = body.pop("action")
    if action not in READ | WRITE:
        raise HTTPException(400, f"Aksi tidak dikenal: {action}")
    if action in WRITE:
        _guard(request, x_router_pin)
    return await _run(action, **body)


def _remove(path: str) -> None:
    with contextlib.suppress(OSError):
        os.remove(path)


@router.get("/export")
async def export(db: str, kind: str = Query("csv", alias="format"), table: str = "") -> FileResponse:
    if kind not in FORMATS:
        raise HTTPException(400, "Format ekspor: csv, json, atau sql.")
    handle, path = tempfile.mkstemp(prefix="sqdb-", suffix=f".{kind}")
    os.close(handle)
    try:
        await _run("export", db=db, table=table, format=kind, path=path)
    except HTTPException:
        _remove(path)
        raise
    name = _SAFE_NAME.sub("_", f"{db}-{table}" if table else db).strip("_") or "database"
    return FileResponse(path, media_type=FORMATS[kind], filename=f"{name}.{kind}", background=BackgroundTask(_remove, path))


@router.post("/import")
async def import_file(payload: ImportInput, request: Request, x_router_pin: str | None = Header(default=None)) -> dict[str, Any]:
    _guard(request, x_router_pin)
    if payload.format not in FORMATS:
        raise HTTPException(400, "Format impor: csv, json, atau sql.")
    kept = await asyncio.to_thread(pending_uploads.take, payload.file)
    if kept is None:
        raise HTTPException(410, "File yang diunggah sudah tidak ada di server. Pilih filenya lagi.")
    _, data = kept
    handle, path = tempfile.mkstemp(prefix="sqdb-in-", suffix=f".{payload.format}")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        return await _run("import", db=payload.db, table=payload.table, format=payload.format, path=path)
    finally:
        _remove(path)


def page_path() -> Path:
    return Path(__file__).parent / "static" / "database" / "index.html"
