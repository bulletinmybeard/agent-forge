"""Routes for browser tests: ``/api/browser`` for the web UI, ``/internal/...`` for the tools and the workers."""

from __future__ import annotations

import hmac
import os
from typing import Literal

from fastapi import APIRouter, Body, Depends, HTTPException, WebSocket
from fastapi.responses import FileResponse
from pydantic import BaseModel

from agentforge.browser import browser_settings
from app.security import negotiate_ws
from web.server.api import bind_internal_session
from web.server.ownership import session_owned

from . import service
from .export import export
from .hub import Hub


def _owned_session(session_id: str) -> None:
    if not session_owned(session_id) or service.running() is None:
        raise HTTPException(status_code=404, detail="not found")


class ExportBody(BaseModel):
    steps: list[str]
    language: Literal["python", "javascript", "typescript"]


class ReplayBody(BaseModel):
    steps: list[str]
    passwords: dict[str, str] = {}
    allowed: list[str] = []
    go: bool = False


hub = Hub()
host_router = APIRouter()
router = APIRouter(prefix="/api/browser", tags=["browser"])
internal_router = APIRouter(
    prefix="/internal/sessions/{session_id}/browser", dependencies=[Depends(bind_internal_session)]
)
_OWNED = [Depends(_owned_session)]


@host_router.websocket("/internal/browser/host")
async def browser_host(ws: WebSocket):
    """A worker that can run Chrome.

    ``install_internal_auth`` covers HTTP only, so the token is checked here. Without a
    configured token nobody gets in: this connection controls a browser inside the network.
    """
    token = os.environ.get("AGENTFORGE_INTERNAL_TOKEN", "").strip()
    sent = ws.headers.get("x-internal-token", "")
    if not token or not hmac.compare_digest(sent.encode(), token.encode()) or not browser_settings().enabled:
        await ws.close(code=1008)
        return
    await ws.accept()
    await hub.serve(ws)


@host_router.websocket("/ws/browser/{session_id}")
async def watch_browser(ws: WebSocket, session_id: str):
    """The live picture, for the panel and the full page."""
    signed_in, subprotocol = negotiate_ws(ws)
    running = service.running()
    if not signed_in or running is None or not session_owned(session_id):
        await ws.close(code=1008)
        return
    await ws.accept(subprotocol=subprotocol)
    await running.live.serve(session_id, ws)


@router.get("/hosts")
async def get_hosts():
    running = service.running()
    return {"enabled": browser_settings().enabled, "machines": running.machines() if running else []}


@router.get("/{session_id}", dependencies=_OWNED)
async def get_browser(session_id: str):
    return service.service().snapshot(session_id)


@router.get("/{session_id}/pictures/{step_id}", dependencies=_OWNED)
async def get_picture(session_id: str, step_id: str):
    path = service.service().picture_path(session_id, step_id)
    if path is None:
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/{session_id}/log/{what}", dependencies=_OWNED)
async def get_log(session_id: str, what: Literal["network", "console"]):
    return {"text": await service.service().log(session_id, what)}


@router.post("/{session_id}/runs/{run_id}/export", dependencies=_OWNED)
async def export_run(session_id: str, run_id: str, body: ExportBody):
    try:
        return export(service.service().done_run(session_id, run_id), body.steps, body.language)
    except service.Refused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{session_id}/runs/{run_id}/replay", dependencies=_OWNED)
async def replay_run(session_id: str, run_id: str, body: ReplayBody):
    try:
        return await service.service().replay(session_id, run_id, body.steps, body.passwords, body.allowed, go=body.go)
    except service.Refused as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{session_id}/stop", dependencies=_OWNED)
async def stop_run(session_id: str):
    await service.service().stop(session_id)
    return {"ok": True}


@router.post("/{session_id}/close", dependencies=_OWNED)
async def close_browser(session_id: str):
    await service.service().close(session_id)
    return {"ok": True}


@internal_router.post("/{command}")
async def run_command(session_id: str, command: str, args: dict = Body(default={}), dry_run: bool = False):
    try:
        return await service.service().command(session_id, command, args, dry_run=dry_run)
    except service.Refused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
