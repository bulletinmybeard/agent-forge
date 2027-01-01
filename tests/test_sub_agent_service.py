"""Starting, ending and stopping sub-agents."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from tests.sub_agent_world import build, finish, parent, tasks
from web.server.identity import current_user_id
from web.server.queue.models import JobStatus
from web.server.sub_agents import service
from web.server.sub_agents.service import SpawnRefused


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch)
    yield built
    built.chat.engine.dispose()


def start(session_id="s1", names=("a", "b")):
    return asyncio.run(service.start_group(session_id, tasks(*names), "faster"))


def statuses(world, session_id="s1"):
    return [run["status"] for run in world.db.groups(session_id)[-1]["runs"]]


def started_ago(world, seconds):
    when = (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat()
    with world.db.SessionLocal() as session:
        session.execute(text("UPDATE sub_agent_runs SET started_at = :when WHERE status = 'running'"), {"when": when})
        session.commit()


def test_starts_no_more_than_max_running(world):
    start(names="abcde")
    assert len(world.enqueued) == 3
    assert statuses(world) == ["running"] * 3 + ["queued"] * 2


def test_limit_counts_all_chats(world):
    parent(world, "s2")
    start()
    start("s2")
    assert len(world.enqueued) == 3


def test_next_run_starts_when_one_ends(world):
    start(names="abcd")
    asyncio.run(finish(world, world.enqueued[0]))
    assert world.enqueued[3].query == "Check d"
    assert statuses(world) == ["done", "running", "running", "running"]


def test_child_session(world):
    parent(
        world,
        "s2",
        provider_override="ollama",
        effort="high",
        workdir="/srv",
        overrides={"read_only": True, "_provider_override": "ollama"},
    )
    group = start("s2")
    job = world.enqueued[0]
    child = world.chat.get_session(job.session_id)
    assert (child.title, child.parent_session_id, child.source) == ("a", "s2", "web")
    assert (child.provider_override, child.effort, child.workdir) == ("ollama", "high", "/srv")
    assert job.mode == "agent"
    assert job.overrides == {
        "read_only": True,
        "_provider_override": "ollama",
        "_sub_agent": group["runs"][0]["id"],
    }


def test_child_does_not_get_parent_context(world):
    private = {
        "_conversation_history": [{"role": "user", "content": "x"}],
        "_incognito_history": True,
        "_attachments": [{"path": "/x"}],
        "_sub_agents": True,
        "_sub_agent_status": "x",
    }
    parent(world, "s2", overrides=private)
    start("s2")
    assert private.keys().isdisjoint(world.enqueued[0].overrides)


def test_done_takes_the_last_result(world):
    start()
    job = world.enqueued[0]
    world.chat.add_message(job.session_id, "assistant", "result", content="First")
    asyncio.run(finish(world, job, result="Second"))
    assert world.db.run_by_child(job.session_id)["summary"] == "Second"


@pytest.mark.parametrize(
    ("error", "shown"), [("Model gone", "Model gone"), (None, "The sub-agent ended without an answer.")]
)
def test_done_without_a_result_is_an_error(world, error, shown):
    start()
    job = world.enqueued[0]
    asyncio.run(finish(world, job, result=None, error=error))
    run = world.db.run_by_child(job.session_id)
    assert (run["status"], run["error"]) == ("error", shown)


def test_failed_job(world):
    start()
    job = world.enqueued[0]
    world.jobs.update_status(job.job_id, JobStatus.ERROR, error="boom")
    asyncio.run(service.sync_child(job.session_id))
    run = world.db.run_by_child(job.session_id)
    assert (run["status"], run["error"]) == ("error", "boom")


def test_cancelled_in_the_child_chat_counts_as_stopped(world):
    start(names="abcd")
    child = world.enqueued[0].session_id
    world.jobs.cancel_active_jobs(child)
    asyncio.run(service.sync_child(child))
    assert statuses(world) == ["stopped", "running", "running", "running"]


def test_sync_ignores_a_normal_chat(world):
    asyncio.run(service.sync_child("s1"))
    assert world.db.open_groups() == []


def test_enqueue_failure_marks_the_run(world):
    world.fail.add("Check a")
    start(names="abc")
    assert statuses(world) == ["error", "running", "running"]
    assert "no queue" in world.db.groups("s1")[0]["runs"][0]["error"]


def test_group_moves_on_after_the_last_run(world):
    start()
    for job in list(world.enqueued):
        asyncio.run(finish(world, job))
    assert world.db.groups("s1")[0]["status"] == "merging"


def test_sweep_times_out(world):
    start()
    started_ago(world, 601)
    asyncio.run(service.sweep())
    assert statuses(world) == ["timeout", "timeout"]
    assert world.jobs.get_job(world.enqueued[0].job_id).status == JobStatus.CANCELLED


def test_sweep_recovers_after_restart(world):
    start(names="abcd")
    job = world.enqueued[0]
    world.chat.add_message(job.session_id, "assistant", "result", content="Fine")
    world.jobs.update_status(job.job_id, JobStatus.DONE)
    asyncio.run(service.sweep())
    assert statuses(world) == ["done", "running", "running", "running"]


def test_sweep_runs_as_the_group_owner(world):
    owner = world.chat.create_user("tester", "x").id
    world.db.create_group("s1", reason="r", prompt="p", overrides={}, user_id=owner, tasks=tasks("a", "b"))
    with world.chat.SessionLocal() as session:
        session.execute(text("UPDATE chat_sessions SET user_id = :owner WHERE id = 's1'"), {"owner": owner})
        session.commit()
    asyncio.run(service.sweep())
    assert [job.user_id for job in world.enqueued] == [owner, owner]
    assert current_user_id() is None


def test_stop_run(world):
    group = start(names="abcd")
    asyncio.run(service.stop_run(group["runs"][0]["id"]))
    assert statuses(world) == ["stopped", "running", "running", "running"]
    assert world.jobs.get_job(world.enqueued[0].job_id).status == JobStatus.CANCELLED
    assert world.db.group(group["id"])["status"] == "running"


def test_stop_group(world):
    group = start(names="abcd")
    asyncio.run(finish(world, world.enqueued[0], result="Fine"))
    asyncio.run(service.stop_group(group["id"]))
    stopped = world.db.group(group["id"])
    assert stopped["status"] == "stopped"
    assert statuses(world) == ["done", "stopped", "stopped", "stopped"]
    assert stopped["runs"][0]["summary"] == "Fine"
    assert world.jobs.get_active_job("s1") is not None


def test_all_stopped_one_by_one(world):
    group = start()
    for run in group["runs"]:
        asyncio.run(service.stop_run(run["id"]))
    assert world.db.group(group["id"])["status"] == "stopped"


def test_stop_during_start(world, monkeypatch):
    """Stop arrives while the job is being enqueued: the job must not survive it."""
    enqueue = service._enqueue
    assert enqueue

    async def slow(*args, **kwargs):
        job_id = await enqueue(*args, **kwargs)
        await service.stop_session("s1")
        return job_id

    monkeypatch.setattr(service, "_enqueue", slow)
    start()
    assert all(world.jobs.get_job(job.job_id).status == JobStatus.CANCELLED for job in world.enqueued)
    assert statuses(world) == ["stopped", "stopped"]


def test_check_refuses(world):
    def reason(session_id, items):
        with pytest.raises(SpawnRefused) as caught:
            service.check(session_id, items)
        return str(caught.value)

    assert "2 to 6" in reason("s1", tasks("a"))
    assert "2 to 6" in reason("s1", tasks(*"abcdefg"))
    assert "name" in reason("s1", [{"name": " ", "task": "x"}, {"name": "b", "task": "x"}])
    assert "task" in reason("s1", [{"name": "a", "task": ""}, {"name": "b", "task": "x"}])
    assert "name" in reason("s1", ["a", "b"])
    assert "unique" in reason("s1", tasks("web", "Web"))
    parent(world, "cli", source="cli")
    assert "web" in reason("cli", tasks("a", "b"))
    parent(world, "other", overrides={"_sub_agents": False})
    assert "this run" in reason("other", tasks("a", "b"))
    start(names=("one", "two"))
    assert "one, two" in reason("s1", tasks("a", "b"))
    assert "sub-agent" in reason(world.enqueued[0].session_id, tasks("a", "b"))


def test_check_refuses_when_off(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch, enabled=False)
    with pytest.raises(SpawnRefused, match="off"):
        service.check("s1", tasks("a", "b"))
    built.chat.engine.dispose()


def test_retry_stops_only_a_group_of_that_prompt(world):
    first = world.chat.get_last_user_query("s1").sequence
    group = start()
    world.chat.add_message("s1", "user", "query", content="Other question")
    asyncio.run(service.stop_started_since("s1", world.chat.get_last_user_query("s1").sequence))
    assert world.db.group(group["id"])["status"] == "running"
    asyncio.run(service.stop_started_since("s1", first))
    assert world.db.group(group["id"])["status"] == "stopped"
