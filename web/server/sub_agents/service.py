"""Start, end and stop sub-agents.

Runs in the web process, which owns the SQLite files. A run waits as ``queued`` in the
table until a slot is free, so waiting costs neither a worker slot nor timeout.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from uuid import uuid4

from agentforge.sub_agents import sub_agent_settings
from web.server import protocol, state
from web.server.confirm import unanswered_confirm_request
from web.server.database import ChatDatabase
from web.server.identity import current_user_id, reset_current_user, set_current_user
from web.server.queue.models import AgentJob, JobStatus
from web.server.queue.store import job_store
from web.server.session_event_buffer import get_session_event_buffer

from .database import ACTIVE_GROUP, ACTIVE_RUN, SubAgentDatabase, now_iso

logger = logging.getLogger(__name__)

SWEEP_SECONDS = 30
# The worker reports "done" right after it stored the answer. Later than this, the report got lost.
STATUS_GRACE_SECONDS = 60
_IN_PROGRESS = ("running", "waiting")
_GROUP_CARDS = ("sub_agents.started", "sub_agents.result")
# Belongs to the parent's turn, not to a sub-agent's.
_PARENT_ONLY = frozenset(
    {"_conversation_history", "_incognito_history", "_attachments", "_sub_agents", "_sub_agent_status"}
)

Enqueue = Callable[..., Awaitable[str]]
Listener = Callable[[dict, dict | None], Awaitable[None]]

_db: SubAgentDatabase | None = None
_chat: ChatDatabase | None = None
_enqueue: Enqueue | None = None
_lock = asyncio.Lock()

# Called with (group, run) after a status change. ``run`` is None when the group itself changed.
on_change: list[Listener] = []


class SpawnRefused(Exception):
    """The call cannot start. The text goes back to the model."""


def init(db: SubAgentDatabase, chat: ChatDatabase, enqueue: Enqueue) -> None:
    global _db, _chat, _enqueue, _lock
    _db, _chat, _enqueue, _lock = db, chat, enqueue, asyncio.Lock()


def database() -> SubAgentDatabase:
    assert _db is not None, "sub-agents are not initialised"
    return _db


def chat_database() -> ChatDatabase:
    assert _chat is not None, "sub-agents are not initialised"
    return _chat


@contextmanager
def as_owner(group: dict) -> Iterator[None]:
    """Act as the user who started the group. The sweep has no request of its own."""
    token = set_current_user(group["user_id"])
    try:
        yield
    finally:
        reset_current_user(token)


async def announce(group_id: str, run_id: str | None = None) -> None:
    group = database().group(group_id)
    if group is None:
        return
    run = next((item for item in group["runs"] if item["id"] == run_id), None)
    for listener in list(on_change):
        try:
            await listener(group, run)
        except Exception:
            logger.exception("sub-agent listener failed for group %s", group_id)


# -- Starting ----------------------------------------------------------------


def check(session_id: str, tasks: list) -> None:
    """Raise ``SpawnRefused`` when this chat cannot start these sub-agents."""
    settings = sub_agent_settings()
    if not settings.enabled or _db is None:
        raise SpawnRefused("Sub-agents are switched off.")
    if not 2 <= len(tasks) <= settings.max_per_group:
        raise SpawnRefused(f"Pass 2 to {settings.max_per_group} tasks.")
    if not all(isinstance(task, dict) and str(task.get("name") or "").strip() for task in tasks):
        raise SpawnRefused("Every task needs a name.")
    if not all(str(task.get("task") or "").strip() for task in tasks):
        raise SpawnRefused("Every task needs a task text.")
    if len({str(task["name"]).strip().lower() for task in tasks}) != len(tasks):
        raise SpawnRefused("Names have to be unique.")
    session = chat_database().get_session(session_id)
    if session is None:
        raise SpawnRefused("This chat does not exist.")
    if session.parent_session_id:
        raise SpawnRefused("A sub-agent cannot start sub-agents.")
    if (session.source or "web") != "web":
        raise SpawnRefused("Sub-agents are only available in the web UI.")
    job = job_store.get_active_job(session_id)
    if job is None or not (job.overrides or {}).get("_sub_agents"):
        raise SpawnRefused("Sub-agents are not available in this run.")
    active = database().active_group(session_id)
    if active:
        if active["status"] != "running":
            raise SpawnRefused(
                "The sub-agents of this chat are done and their combined reply posts after this turn. "
                "New ones can start after that."
            )
        names = ", ".join(run["name"] for run in active["runs"])
        raise SpawnRefused(f"Sub-agents are still running in this chat: {names}.")


async def start_group(session_id: str, tasks: list[dict], reason: str) -> dict:
    group = await open_group(session_id, tasks, reason)
    await pump()
    return database().group(group["id"]) or group


async def open_group(session_id: str, tasks: list[dict], reason: str) -> dict:
    """Store the group with every run queued. ``pump`` starts them."""
    check(session_id, tasks)
    job = job_store.get_active_job(session_id)
    assert job is not None
    overrides = {key: value for key, value in job.overrides.items() if key not in _PARENT_ONLY}
    overrides["_sub_agent_mode"] = job.mode
    group = database().create_group(
        session_id,
        reason=reason.strip(),
        prompt=job.query,
        overrides=overrides,
        user_id=current_user_id(),
        tasks=[{"name": str(task["name"]).strip()[:60], "task": str(task["task"]).strip()} for task in tasks],
    )
    msg = protocol.sub_agents_started(group["id"], group["reason"], [run["name"] for run in group["runs"]])
    chat_database().add_message(session_id, "assistant", msg["type"], content=group["reason"], metadata=msg)
    await send(session_id, msg)
    return group


async def send(session_id: str, msg: dict) -> None:
    ws = state.active_ws.get(session_id)
    if ws is None:
        return
    try:
        await ws.send_json(msg)
    except Exception:
        state.active_ws.pop(session_id, None)


async def pump() -> None:
    """Fill the free slots."""
    if _db is None:
        return
    async with _lock:
        while database().count_running() < sub_agent_settings().max_running:
            run = database().next_queued()
            if run is None:
                return
            # Taken before the job exists, so nothing can start it twice.
            if not database().move_run(run["id"], frm=("queued",), to="running", started_at=now_iso()):
                continue
            group = database().group(run["group_id"])
            assert group is not None
            try:
                with as_owner(group):
                    await _launch(group, run)
            except Exception as exc:
                logger.warning("sub-agent %s did not start", run["id"], exc_info=True)
                await _end(run, "error", error=f"Could not start: {exc}")
                # The job row is written before the queue is asked.
                _cancel_job(database().run(run["id"]) or run)
                continue
            await announce(group["id"], run["id"])


async def _launch(group: dict, run: dict) -> None:
    parent = chat_database().get_session(group["session_id"])
    if parent is None:
        raise LookupError("the chat is gone")
    child_id = str(uuid4())
    chat_database().create_session(
        child_id,
        title=run["name"],
        provider_override=parent.provider_override,
        source=parent.source or "web",
        parent_session_id=parent.id,
        workdir=parent.workdir,
        workdir_host=parent.workdir_host,
        effort=parent.effort,
    )
    if not database().move_run(run["id"], frm=("running",), to="running", child_session_id=child_id):
        return
    assert _enqueue is not None
    overrides = {**group["overrides"], "_sub_agent": run["id"]}
    # Groups stored before @search had sub-agents carry no mode.
    mode = overrides.pop("_sub_agent_mode", "agent")
    job_id = await _enqueue(child_id, run["task"], mode, overrides)
    if not database().move_run(run["id"], frm=_IN_PROGRESS, to="running", job_id=job_id):
        # Stopped while the job was on its way.
        job_store.cancel_active_jobs(child_id)


# -- Ending ------------------------------------------------------------------


async def _end(run: dict, status: str, **fields) -> bool:
    if not database().move_run(run["id"], frm=ACTIVE_RUN, to=status, finished_at=now_iso(), current=None, **fields):
        return False
    await announce(run["group_id"], run["id"])
    await _close(run["group_id"])
    return True


async def _close(group_id: str) -> None:
    """Move the group on once none of its runs is active."""
    group = database().group(group_id)
    if group is None or any(run["status"] in ACTIVE_RUN for run in group["runs"]):
        return
    everything_stopped = all(run["status"] == "stopped" for run in group["runs"])
    if database().move_group(group_id, frm=("running",), to="stopped" if everything_stopped else "merging"):
        await announce(group_id)


async def _sync(group: dict, run: dict, job: AgentJob | None) -> None:
    if job is None or job.status in (JobStatus.PENDING, JobStatus.RUNNING):
        return
    if job.status == JobStatus.CANCELLED:
        await _end(run, "stopped")
        return
    with as_owner(group):
        messages = chat_database().get_messages(run["child_session_id"])
    last = {msg.type: msg.content for msg in messages if msg.content}
    failed = next((msg.to_dict()["metadata"] or {} for msg in reversed(messages) if msg.type == "result"), {}).get(
        "failed"
    )
    # A run that failed still reports "done": with an ``error`` card, or with a ``result`` marked as failed.
    if job.status == JobStatus.DONE and failed:
        await _end(run, "error", summary=last.get("result"), error=str(failed)[:300])
    elif job.status == JobStatus.DONE and last.get("result"):
        await _end(run, "done", summary=last["result"])
    else:
        await _end(run, "error", error=job.error or last.get("error") or "The sub-agent ended without an answer.")


async def sync_child(child_session_id: str, job: AgentJob | None = None) -> None:
    """End the run of this session if its job is over. Does nothing for a normal chat."""
    run = _db.run_by_child(child_session_id) if _db else None
    if run is None or run["status"] not in ACTIVE_RUN:
        return
    group = database().group(run["group_id"])
    if group is None:
        return
    if job is None and run["job_id"]:
        job = job_store.get_job(run["job_id"])
    await _sync(group, run, job)
    await pump()


def active_group(session_id: str) -> dict | None:
    return _db.active_group(session_id) if _db else None


def is_sub_agent(session_id: str) -> bool:
    return _db is not None and _db.run_by_child(session_id) is not None


def elapsed(run: dict) -> float:
    if not run["started_at"]:
        return 0.0
    end = datetime.fromisoformat(run["finished_at"]) if run["finished_at"] else datetime.now(timezone.utc)
    return round((end - datetime.fromisoformat(run["started_at"])).total_seconds(), 1)


def _reconcile(group: dict, run: dict, job: AgentJob | None) -> AgentJob | None:
    """Finish a job whose answer is stored but whose final status never arrived."""
    if job is None or job.status not in (JobStatus.PENDING, JobStatus.RUNNING):
        return job
    with as_owner(group):
        messages = chat_database().get_messages(run["child_session_id"])
    stored_at = next((msg.created_at for msg in reversed(messages) if msg.type == "result"), None)
    if stored_at is None:
        return job
    # Message times are naive local ones.
    if (datetime.now() - stored_at).total_seconds() < STATUS_GRACE_SECONDS:
        return job
    logger.warning("sub-agent %s has an answer but its job never ended, closing it", run["id"])
    job_store.update_status(job.job_id, JobStatus.DONE)
    return job_store.get_job(job.job_id)


async def sweep() -> None:
    """Catch what no worker reported: lost jobs, runs past their time, a restart."""
    limit = sub_agent_settings().timeout_seconds
    for group in database().open_groups():
        for run in group["runs"]:
            if run["status"] not in _IN_PROGRESS:
                continue
            job = job_store.get_job(run["job_id"]) if run["job_id"] else None
            await _sync(group, run, _reconcile(group, run, job))
            if elapsed(run) > limit and await _end(run, "timeout", error=f"No answer within {limit} seconds."):
                _cancel_job(run)
        await _close(group["id"])
        if group["status"] in ("merging", "ready"):
            await announce(group["id"])
    await pump()


async def sweep_forever() -> None:
    while True:
        try:
            await sweep()
        except Exception:
            logger.exception("sub-agent sweep failed")
        await asyncio.sleep(SWEEP_SECONDS)


# -- Stopping ----------------------------------------------------------------


def _cancel_job(run: dict) -> None:
    if run["child_session_id"]:
        job_store.cancel_active_jobs(run["child_session_id"])


def _halt(group: dict) -> None:
    # The group goes first, so the last stopped run cannot start a merge.
    database().move_group(group["id"], frm=ACTIVE_GROUP, to="stopped")
    for run in group["runs"]:
        if database().move_run(run["id"], frm=ACTIVE_RUN, to="stopped", finished_at=now_iso(), current=None):
            _cancel_job(database().run(run["id"]) or run)


async def stop_run(run_id: str) -> None:
    run = database().run(run_id)
    if run and await _end(run, "stopped"):
        _cancel_job(database().run(run_id) or run)
        await pump()


async def stop_group(group_id: str) -> None:
    group = database().group(group_id)
    if group is None or group["status"] not in ACTIVE_GROUP:
        return
    _halt(group)
    for run in group["runs"]:
        await announce(group_id, run["id"])
    await pump()


async def stop_started_since(session_id: str, sequence: int) -> None:
    """Stop the chat's group if it was started by the prompt at ``sequence`` or a later one."""
    group = _db.active_group(session_id) if _db else None
    if group is None:
        return
    for msg in chat_database().get_messages_after(session_id, sequence - 1):
        if msg.type == "sub_agents.started" and group["id"] in (msg.metadata_json or ""):
            await stop_group(group["id"])
            return


def replies_since(session_id: str, sequence: int) -> list[str]:
    """Groups whose combined reply is at ``sequence`` or later but that an earlier prompt started."""
    if _db is None:
        return []
    messages = chat_database().get_messages_after(session_id, sequence - 1)
    found = {kind: "".join(msg.metadata_json or "" for msg in messages if msg.type == kind) for kind in _GROUP_CARDS}
    return [
        group["id"]
        for group in _db.groups(session_id)
        if group["id"] in found["sub_agents.result"] and group["id"] not in found["sub_agents.started"]
    ]


async def post_again(group_ids: list[str]) -> None:
    """A retry cut these replies out of the chat. They post again after the retried turn."""
    for group_id in group_ids:
        if database().move_group(group_id, frm=("posted",), to="ready", posted_at=None):
            await announce(group_id)


async def stop_session(session_id: str) -> None:
    """Before a chat is deleted. For a sub-agent's own chat, only that run ends. ``pump`` refills the slots."""
    if _db is None:
        return
    group = _db.active_group(session_id)
    if group:
        _halt(group)
    run = _db.run_by_child(session_id)
    if run and await _end(run, "stopped"):
        _cancel_job(run)


def stop_user(user_id: str | None) -> None:
    """Before a user's chats are deleted. None is everyone (login is off)."""
    if _db is None:
        return
    for group in _db.open_groups():
        if user_id is None or group["user_id"] == user_id:
            _halt(group)


# -- Reading -----------------------------------------------------------------


async def _tool_calls(run: dict) -> list[dict]:
    child = run["child_session_id"]
    if not child:
        return []
    if run["status"] in ACTIVE_RUN:
        events = await get_session_event_buffer().replay(child)
        live = [
            {key: event[key] for key in ("name", "args", "guard") if key in event}
            for event in events
            if event.get("type") == "tool.call"
        ]
        if live:
            return live
    calls: list[dict] = []
    for msg in chat_database().get_messages(child):
        if msg.type == "tool_calls":
            row = msg.to_dict()
            calls += (row["metadata"] or {}).get("calls") or row["tool_calls"] or []
    return calls


def _question(run: dict) -> dict | None:
    if run["status"] != "waiting" or not run["child_session_id"]:
        return None
    pending = unanswered_confirm_request(
        [msg.to_dict() for msg in chat_database().get_messages(run["child_session_id"])]
    )
    return {key: pending.get(key) for key in ("request_id", "prompt", "kind")} if pending else None


async def _run_view(run: dict) -> dict:
    return {
        "id": run["id"],
        "name": run["name"],
        "task": run["task"],
        "session_id": run["child_session_id"],
        "status": run["status"],
        "summary": run["summary"],
        "error": run["error"],
        "calls": run["tool_calls"],
        "elapsed": elapsed(run),
        "current": run["current"],
        "tool_calls": await _tool_calls(run),
        "question": _question(run),
    }


async def snapshot(session_id: str) -> dict:
    """What the web UI shows for a chat. ``parent`` is set when the chat is a sub-agent's."""
    if _db is None:
        return {"groups": [], "parent": None}
    groups = [
        {
            "id": group["id"],
            "reason": group["reason"],
            "status": group["status"],
            "runs": [await _run_view(run) for run in group["runs"]],
        }
        for group in _db.groups(session_id)
    ]
    run = _db.run_by_child(session_id)
    owner = _db.group(run["group_id"]) if run else None
    parent = (
        {"session_id": owner["session_id"], "name": run["name"], "status": run["status"]} if run and owner else None
    )
    return {"groups": groups, "parent": parent}
