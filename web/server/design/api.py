"""Routes for designs: ``/api/design`` for the web UI, ``/internal/...`` for the agent's tools."""

from __future__ import annotations

import asyncio
from collections.abc import Callable

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from web.server import protocol
from web.server.api import bind_internal_session, state
from web.server.ownership import session_owned

from . import service
from .database import StaleVersionError


def _owned_session(session_id: str) -> None:
    if not session_owned(session_id):
        raise HTTPException(status_code=404, detail="not found")


router = APIRouter(prefix="/api/design", tags=["design"], dependencies=[Depends(_owned_session)])
internal_router = APIRouter(
    prefix="/internal/sessions/{session_id}/design", dependencies=[Depends(bind_internal_session)]
)


class _RevertBody(BaseModel):
    version: int


class _AgentRevertBody(_RevertBody):
    base_version: int


class _SaveBody(BaseModel):
    title: str
    html: str
    summary: str
    base_version: int


class _Edit(BaseModel):
    old: str
    new: str
    file: str | None = None


class _EditBody(BaseModel):
    edits: list[_Edit]
    summary: str
    base_version: int


class _ComponentBody(BaseModel):
    name: str
    tsx: str
    css: str
    summary: str
    base_version: int | None = None
    sha: dict[str, str | None] | None = None
    test: str | None = None
    amend: bool = False


def _page(session_id: str, version: int) -> dict:
    page = service.database().get(session_id, version) if version >= 0 else None
    if page is None:
        raise HTTPException(status_code=404, detail="not found")
    return page


async def _change(session_id: str, change: Callable[[], dict]) -> dict | JSONResponse:
    try:
        page = await asyncio.to_thread(change)
    except StaleVersionError as exc:
        return JSONResponse({"detail": "stale version", "current_version": exc.current}, status_code=409)
    except service.PageRejectedError as exc:
        return JSONResponse({"detail": "rejected", "errors": exc.errors}, status_code=422)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail="not found") from exc
    ws = state.active_ws.get(session_id)
    if ws is not None:
        try:
            await ws.send_json(protocol.design_updated(page["version"], page["title"]))
        except Exception:
            state.active_ws.pop(session_id, None)
    return page


def _short(result: dict | JSONResponse) -> dict | JSONResponse:
    if isinstance(result, JSONResponse):
        return result
    return {"version": result["version"], "title": result["title"]}


@router.get("/{session_id}")
def get_design(session_id: str):
    db = service.database()
    return {"current": db.get(session_id), "versions": db.history(session_id)}


@router.get("/{session_id}/versions/{version}")
def get_design_version(session_id: str, version: int):
    return _page(session_id, version or -1)


@router.post("/{session_id}/revert")
async def revert_design(session_id: str, body: _RevertBody):
    return await _change(session_id, lambda: service.revert(session_id, version=body.version))


@internal_router.get("")
def read_page(session_id: str, version: int = 0):
    return _page(session_id, version)


@internal_router.get("/history")
def read_history(session_id: str):
    return {"versions": service.database().history(session_id)}


@internal_router.post("/save")
async def save_page(session_id: str, body: _SaveBody):
    return _short(await _change(session_id, lambda: service.save(session_id, **body.model_dump())))


@internal_router.post("/edit")
async def edit_page(session_id: str, body: _EditBody):
    edits = [(item.old, item.new, item.file) for item in body.edits]
    return _short(
        await _change(
            session_id,
            lambda: service.edit(session_id, edits=edits, summary=body.summary, base_version=body.base_version),
        )
    )


@internal_router.post("/component")
async def save_component(session_id: str, body: _ComponentBody):
    return _short(await _change(session_id, lambda: service.save_component(session_id, **body.model_dump())))


@internal_router.post("/revert")
async def revert_page(session_id: str, body: _AgentRevertBody):
    return _short(await _change(session_id, lambda: service.revert(session_id, **body.model_dump())))
