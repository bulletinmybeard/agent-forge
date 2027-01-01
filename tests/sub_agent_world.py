"""A chat database, job store and fake queue for the sub-agent tests."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from agentforge.sub_agents import SubAgentSettings
from web.server import state
from web.server.database import ChatDatabase
from web.server.identity import current_user_id
from web.server.queue.models import JobStatus
from web.server.queue.store import JobStore
from web.server.sub_agents import service
from web.server.sub_agents.database import SubAgentDatabase


class FakeWS:
    def __init__(self):
        self.sent = []

    async def send_json(self, msg):
        self.sent.append(msg)

    def of(self, kind):
        return [msg for msg in self.sent if msg["type"] == kind]


class FakeBuffer:
    def __init__(self):
        self.events = {}

    async def record(self, session_id, event):
        self.events.setdefault(session_id, []).append(event)

    async def replay(self, session_id):
        return list(self.events.get(session_id, []))


def tasks(*names):
    return [{"name": name, "task": f"Check {name}"} for name in names]


def build(tmp_path, monkeypatch, **settings):
    """The service on a temporary database, with a parent chat ``s1`` that has a running job."""
    chat = ChatDatabase(tmp_path / "chat.db")
    chat.create_tables()
    jobs = JobStore(tmp_path / "jobs.db")
    buffer = FakeBuffer()
    config: dict[str, Any] = {
        "enabled": True,
        "start": "auto",
        "max_running": 3,
        "max_per_group": 6,
        "timeout_seconds": 600,
    }
    config.update(settings)
    enqueued = []
    world = SimpleNamespace(chat=chat, jobs=jobs, buffer=buffer, enqueued=enqueued, fail=set(), ws=FakeWS())

    async def enqueue(session_id, query, mode, overrides=None):
        if query in world.fail:
            raise ConnectionError("no queue")
        job_id = uuid4().hex
        jobs.create_job(job_id=job_id, session_id=session_id, query=query, mode=mode, overrides=overrides)
        enqueued.append(
            SimpleNamespace(
                job_id=job_id,
                session_id=session_id,
                query=query,
                mode=mode,
                overrides=overrides,
                user_id=current_user_id(),
            )
        )
        return job_id

    monkeypatch.setattr(service, "job_store", jobs)
    monkeypatch.setattr(service, "sub_agent_settings", lambda: SubAgentSettings(**config))
    monkeypatch.setattr(service, "get_session_event_buffer", lambda: buffer)
    monkeypatch.setattr(service, "on_change", [])
    monkeypatch.setattr(state, "active_ws", {"s1": world.ws})
    world.db = SubAgentDatabase(tmp_path / "chat.db")
    service.init(world.db, chat, enqueue)
    parent(world, "s1")
    return world


def parent(world, session_id, *, mode="agent", overrides=None, **session):
    world.chat.create_session(session_id, title=session_id, **session)
    world.chat.add_message(session_id, "user", "query", content="Check all servers")
    world.jobs.create_job(
        job_id=f"job-{session_id}",
        session_id=session_id,
        query="Check all servers",
        mode=mode,
        overrides={"_sub_agents": True, **(overrides or {})},
    )


async def finish(world, job, *, result="All fine", error=None):
    """What a worker does at the end of a run: store the answer, then report ``done``."""
    if result:
        world.chat.add_message(job.session_id, "assistant", "result", content=result)
    if error:
        world.chat.add_message(job.session_id, "assistant", "error", content=error)
    world.jobs.update_status(job.job_id, JobStatus.DONE)
    await service.sync_child(job.session_id)
