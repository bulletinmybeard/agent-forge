"""Routes for sub-agents: ``/api/sub-agents`` for the web UI, ``/internal/...`` for ``spawn_agents``."""

from __future__ import annotations

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel

from web.server.api import bind_internal_session
from web.server.ownership import session_owned

from . import service

router = APIRouter(prefix="/api/sub-agents", tags=["sub-agents"])
internal_router = APIRouter(
    prefix="/internal/sessions/{session_id}/sub-agents", dependencies=[Depends(bind_internal_session)]
)


class _SpawnBody(BaseModel):
    tasks: list
    reason: str = ""
    dry_run: bool = False


def _require(group: dict | None) -> dict:
    if group is None or not session_owned(group["session_id"]):
        raise HTTPException(status_code=404, detail="not found")
    return group


@router.get("/{session_id}")
async def get_sub_agents(session_id: str):
    if not session_owned(session_id):
        raise HTTPException(status_code=404, detail="not found")
    return await service.snapshot(session_id)


@router.post("/runs/{run_id}/stop")
async def stop_run(run_id: str):
    run = service.database().run(run_id)
    _require(service.database().group(run["group_id"]) if run else None)
    await service.stop_run(run_id)
    return {"ok": True}


@router.post("/groups/{group_id}/stop")
async def stop_group(group_id: str):
    _require(service.database().group(group_id))
    await service.stop_group(group_id)
    return {"ok": True}


@internal_router.post("")
async def spawn(session_id: str, body: _SpawnBody, background: BackgroundTasks):
    try:
        if body.dry_run:
            service.check(session_id, body.tasks)
        else:
            await service.open_group(session_id, body.tasks, body.reason)
            # After the response: a slow queue must not read as "not started" in the worker.
            background.add_task(service.pump)
    except service.SpawnRefused as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    names = [str(task["name"]).strip() for task in body.tasks]
    return {"names": names, "start": service.sub_agent_settings().start}
