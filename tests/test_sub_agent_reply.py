"""The combined reply: one model call, posted once, never into a running turn."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

import web.server.api as api_module
from tests.sub_agent_world import build, finish, tasks
from web.server import state, ws_endpoint
from web.server.queue.models import JobStatus
from web.server.sub_agents import reply, service
from web.server.summarise import flatten_messages_for_summary


class Model:
    def __init__(self):
        self.calls, self.kwargs, self.text = [], [], "web-01 and db-01 are fine."

    async def achat(self, messages, **kwargs):
        self.calls.append(messages)
        self.kwargs.append(kwargs)
        await asyncio.sleep(0)
        if isinstance(self.text, Exception):
            raise self.text
        return SimpleNamespace(content=self.text)


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch)
    built.model = Model()
    monkeypatch.setattr(reply, "AIClient", lambda **kwargs: built.model)
    monkeypatch.setattr(reply, "job_store", built.jobs)
    monkeypatch.setattr(reply, "IDLE_SECONDS", 0.1)
    monkeypatch.setattr(reply, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(reply, "_tasks", {})
    state.inline_runs.clear()
    service.on_change.append(reply.on_change)
    yield built
    state.inline_runs.clear()
    built.chat.engine.dispose()


async def start(world, names=("web-01", "db-01"), *, parent_done=True):
    group = await service.start_group("s1", tasks(*names), "faster")
    if parent_done:
        end_parent_turn(world)
    return group


def end_parent_turn(world):
    world.jobs.update_status("job-s1", JobStatus.DONE)


def replies(world):
    return [msg for msg in world.chat.get_messages("s1") if msg.type == "sub_agents.result"]


async def settle(seconds=0.3):
    await asyncio.sleep(seconds)


def test_posts_once(world):
    async def run():
        group = await start(world)
        await asyncio.gather(*(finish(world, job) for job in list(world.enqueued)))
        await asyncio.gather(service.sweep(), service.sweep())
        await settle()
        await service.sweep()
        return group

    group = asyncio.run(run())
    assert len(world.model.calls) == 1
    assert [msg.content for msg in replies(world)] == ["web-01 and db-01 are fine."]
    sent = world.ws.of("sub_agents.result")
    assert [(msg["group_id"], msg["text"], msg["count"]) for msg in sent] == [
        (group["id"], "web-01 and db-01 are fine.", 2)
    ]
    assert world.db.group(group["id"])["status"] == "posted"


def test_merge_input(world):
    async def run():
        await start(world)
        await finish(world, world.enqueued[0], result="x" * 5000)
        await finish(world, world.enqueued[1], result=None, error="Host unreachable")
        await settle()

    asyncio.run(run())
    system, user = world.model.calls[0]
    assert "Check all servers" in user["content"]
    assert "x" * 5000 in user["content"]
    assert "db-01" in user["content"] and "failed" in user["content"] and "Host unreachable" in user["content"]
    assert "tools" not in world.model.kwargs[0]


def test_failed_runs_are_named(world):
    world.model.text = "web-01 is healthy."

    async def run():
        await start(world)
        await finish(world, world.enqueued[0])
        await finish(world, world.enqueued[1], result=None, error="Host unreachable")
        await settle()

    asyncio.run(run())
    assert replies(world)[0].content == "web-01 is healthy.\n\n- **db-01** failed: Host unreachable"


def test_short_name_inside_a_word_does_not_count(world):
    group = {"runs": [{"name": "db", "status": "timeout", "error": "No answer."}]}
    assert reply.name_the_failed("The feedback is good.", group).endswith("- **db** timed out: No answer.")
    assert reply.name_the_failed("db timed out.", group) == "db timed out."


@pytest.mark.parametrize("text", [RuntimeError("model gone"), ""])
def test_model_failure_gives_the_plain_list(world, text):
    world.model.text = text

    async def run():
        group = await start(world)
        await finish(world, world.enqueued[0], result="Disk 40%")
        await finish(world, world.enqueued[1], result="Load 0.2")
        await settle()
        return group

    group = asyncio.run(run())
    content = replies(world)[0].content
    assert "**web-01**" in content and "Disk 40%" in content and "**db-01**" in content and "Load 0.2" in content
    assert world.db.group(group["id"])["status"] == "posted"


def test_all_stopped_one_by_one(world):
    async def run():
        group = await start(world)
        for item in group["runs"]:
            await service.stop_run(item["id"])
        await settle()

    asyncio.run(run())
    assert world.model.calls == [] and replies(world) == []


def test_stop_all_while_waiting_to_post(world):
    async def run():
        group = await start(world, parent_done=False)
        for job in list(world.enqueued):
            await finish(world, job)
        await settle(0.05)
        await service.stop_group(group["id"])
        end_parent_turn(world)
        await settle()

    asyncio.run(run())
    assert replies(world) == []


def test_waits_for_a_worker_turn(world):
    async def run():
        await start(world, parent_done=False)
        for job in list(world.enqueued):
            await finish(world, job)
        await settle()
        assert replies(world) == []
        end_parent_turn(world)
        await settle(0.05)
        assert replies(world) == []
        await settle()

    asyncio.run(run())
    assert len(replies(world)) == 1


def test_waits_again_when_a_prompt_comes_first(world):
    async def run():
        await start(world)
        for job in list(world.enqueued):
            await finish(world, job)
        await settle(0.05)
        with state.busy("s1"):
            await settle()
            assert replies(world) == []
        await settle()

    asyncio.run(run())
    assert len(replies(world)) == 1


def test_busy_counts_overlapping_turns():
    state.inline_runs.clear()
    with state.busy("x"):
        with state.busy("x"):
            pass
        assert state.inline_runs["x"] == 1
    assert "x" not in state.inline_runs
    with state.busy(None):
        assert not state.inline_runs


def test_busy_until_a_cancelled_task_is_done():
    """A task cancelled before its first step never runs its own ``finally``."""
    state.inline_runs.clear()

    async def run():
        task = asyncio.create_task(asyncio.sleep(10))
        state.busy_until_done("x", task)
        assert state.inline_runs["x"] == 1
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0)

    asyncio.run(run())
    assert "x" not in state.inline_runs


def test_chat_closed(world):
    state.active_ws.clear()

    async def run():
        await start(world)
        for job in list(world.enqueued):
            await finish(world, job)
        await settle()

    asyncio.run(run())
    assert len(replies(world)) == 1


def test_restart_does_not_post_twice(world):
    group = world.db.create_group("s1", reason="r", prompt="p", overrides={}, user_id=None, tasks=tasks("a", "b"))
    for item in group["runs"]:
        world.db.move_run(item["id"], frm=("queued",), to="done", summary="ok")
    world.db.move_group(group["id"], frm=("running",), to="ready", reply="Done")
    world.chat.add_message(
        "s1", "assistant", "sub_agents.result", content="Done", metadata={"group_id": group["id"], "text": "Done"}
    )
    end_parent_turn(world)

    async def run():
        await service.sweep()
        await settle()

    asyncio.run(run())
    assert len(replies(world)) == 1
    assert world.db.group(group["id"])["status"] == "posted"


def test_restart_during_merge(world):
    group = world.db.create_group("s1", reason="r", prompt="p", overrides={}, user_id=None, tasks=tasks("a", "b"))
    for item in group["runs"]:
        world.db.move_run(item["id"], frm=("queued",), to="done", summary="ok")
    world.db.move_group(group["id"], frm=("running",), to="merging")
    end_parent_turn(world)

    async def run():
        await service.sweep()
        await settle()

    asyncio.run(run())
    assert len(replies(world)) == 1


def history_world(world):
    world.chat.add_message("s1", "assistant", "result", content="Started.")
    world.chat.add_message("s1", "assistant", "sub_agents.result", content="All fine.", metadata={"group_id": "g"})


def test_history_pair(world, monkeypatch):
    history_world(world)
    monkeypatch.setattr(ws_endpoint, "_get_instructions_for_context", lambda *a: [])
    monkeypatch.setattr(ws_endpoint, "_get_facts_for_context", lambda *a: [])
    turns = ws_endpoint._build_conversation_history(world.chat, "s1") or []
    assert [turn["role"] for turn in turns] == ["user", "assistant", "user", "assistant"]
    assert "[Automatic: the sub-agents finished]" in turns[2]["content"]
    assert "All fine." in turns[3]["content"]
    monkeypatch.setattr(api_module, "get_db", lambda: world.chat)
    raw = asyncio.run(api_module.get_session_history("s1"))["history"]
    assert [turn["role"] for turn in raw] == ["user", "assistant", "user", "assistant"]
    assert "Assistant: All fine." in flatten_messages_for_summary(world.chat.get_messages("s1"))


def test_status_lines(world, monkeypatch):
    assert reply.status_lines("s1") == ""

    async def run():
        await start(world)
        await finish(world, world.enqueued[0])

    monkeypatch.setattr(service, "on_change", [])
    asyncio.run(run())
    text = reply.status_lines("s1")
    assert "- web-01: done" in text and "- db-01: running" in text
    monkeypatch.setattr(ws_endpoint, "_get_facts_for_context", lambda *a: [])
    turns = ws_endpoint._build_conversation_history(world.chat, "s1") or []
    assert any(turn["role"] == "system" and "- db-01: running" in turn["content"] for turn in turns)
    assert not any(
        "- db-01" in str(turn) for turn in ws_endpoint._build_conversation_history(world.chat, "s1", True) or []
    )


def test_reply_carries_its_group(world):
    async def run():
        group = await start(world)
        for job in list(world.enqueued):
            await finish(world, job)
        await settle()
        return group

    group = asyncio.run(run())
    assert json.loads(replies(world)[0].metadata_json)["group_id"] == group["id"]
