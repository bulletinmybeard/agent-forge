"""Cases the review of the first build turned up."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import web.server.api as api_module
from agentforge.agent import AgentLoop
from agentforge.context import PipelineContext
from agentforge.tools import sub_agent_tools
from agentforge.tools.registry import ToolRegistry
from agentforge.tools.sub_agent_tools import SPAWN_RULES, spawn_agents
from tests.sub_agent_world import build, finish, parent, tasks
from web.server import state, ws_endpoint
from web.server.confirm import unanswered_confirm_request
from web.server.database.models import ChatMessage
from web.server.queue.models import JobStatus
from web.server.sub_agents import events, reply, service
from web.server.ws_endpoint import _handle_retry_query


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch)
    monkeypatch.setattr(events, "_open", {})
    monkeypatch.setattr(state, "confirm_responses", {})
    yield built
    built.chat.engine.dispose()


def start(world):
    asyncio.run(service.start_group("s1", tasks("a", "b"), "r"))
    return world.enqueued[0]


class Model:
    display_label = model = "fake"
    profile = SimpleNamespace(name="agent", provider="fake", model="fake")

    def __init__(self, error):
        self.error = error

    def chat(self, *args, **kwargs):
        raise self.error


def loop_result(error):
    loop = AgentLoop(Model(error), ToolRegistry(), system_prompt="x", tools=[], max_iterations=2)  # ty: ignore[invalid-argument-type]
    ctx = PipelineContext(query="q")
    ctx.messages = [{"role": "user", "content": "q"}]
    return loop.run(ctx=ctx)


def test_model_failure_is_flagged():
    ctx = loop_result(RuntimeError("401 Unauthorized"))
    assert ctx.metadata["agent_failed"] is True
    assert "401" in ctx.metadata["failure_reason"]


def test_flagged_result_ends_the_run_as_error(world):
    job = start(world)
    world.chat.add_message(
        job.session_id,
        "assistant",
        "result",
        content="The AI model encountered an error.",
        metadata={"type": "agent.result", "failed": "Model unavailable"},
    )
    asyncio.run(finish(world, job, result=None))
    run = world.db.run_by_child(job.session_id)
    assert (run["status"], run["error"]) == ("error", "Model unavailable")
    assert run["summary"] == "The AI model encountered an error."


def test_rules_reach_the_model():
    """Most backends send only the first docstring line of a tool."""
    for rule in ("at least two parts", "does not see this chat", "one command", '"name"', '"task"'):
        assert rule in SPAWN_RULES


def question(rid, prompt, **extra):
    return {"type": "confirm.request", "request_id": rid, "prompt": prompt, **extra}


def ask(world, child, msg):
    world.chat.add_message(child, "assistant", "confirm_prompt", content=msg["prompt"], metadata=msg)
    asyncio.run(events.forward(child, msg))


def test_auto_accepted_prompt_is_not_open():
    asked = {"type": "confirm_prompt", "metadata": question("c", "rm two?", auto_accepted=True)}
    assert unanswered_confirm_request([asked]) is None


def test_second_question_comes_back_after_the_first_answer(world):
    child = start(world).session_id
    ask(world, child, question("one", "rm one?"))
    ask(world, child, question("two", "rm two?"))
    asyncio.run(events.answer_confirm("s1", {"request_id": "two", "confirmed": True, "session_id": child}))
    assert world.db.run_by_child(child)["status"] == "waiting"
    last = world.ws.of("confirm.request")[-1]
    assert last["request_id"] == "one" and last["sub_agent"]["session_id"] == child
    asyncio.run(events.answer_confirm("s1", {"request_id": "one", "confirmed": True, "session_id": child}))
    assert world.db.run_by_child(child)["status"] == "running"


def test_retry_of_a_later_prompt_posts_the_reply_again(world, monkeypatch):
    monkeypatch.setattr(reply, "job_store", world.jobs)
    monkeypatch.setattr(reply, "IDLE_SECONDS", 0.05)
    monkeypatch.setattr(reply, "POLL_SECONDS", 0.01)
    monkeypatch.setattr(reply, "_tasks", {})
    group = world.db.create_group("s1", reason="r", prompt="p", overrides={}, user_id=None, tasks=tasks("a", "b"))
    meta = {"group_id": group["id"]}
    world.chat.add_message("s1", "assistant", "sub_agents.started", metadata=meta)
    world.chat.add_message("s1", "user", "query", content="Other question")
    world.chat.add_message("s1", "assistant", "sub_agents.result", content="All fine", metadata=meta)
    for run in group["runs"]:
        world.db.move_run(run["id"], frm=("queued",), to="done")
    world.db.move_group(group["id"], frm=("running",), to="posted", reply="All fine")
    world.jobs.update_status("job-s1", JobStatus.DONE)
    service.on_change.append(reply.on_change)

    async def resubmit(text):
        world.chat.add_message("s1", "user", "query", content=text)

    async def run():
        await _handle_retry_query(
            ws=world.ws,
            db=world.chat,
            session_id="s1",
            prompt_text="Other question",
            edited_text=None,
            conv_memory=SimpleNamespace(delete_exchange=lambda *a: None),
            in_flight=False,
            resubmit=resubmit,
        )
        await asyncio.sleep(0.3)

    asyncio.run(run())
    types = [msg.type for msg in world.chat.get_messages("s1")]
    assert types == ["query", "sub_agents.started", "query", "sub_agents.result"]
    assert world.db.group(group["id"])["status"] == "posted"


@pytest.mark.parametrize("with_job_id", [True, False])
def test_events_of_a_deleted_chat_do_not_bring_it_back(world, monkeypatch, with_job_id):
    job = start(world)
    monkeypatch.setattr(api_module, "get_db", lambda: world.chat)
    monkeypatch.setattr(api_module, "job_store", world.jobs)
    asyncio.run(service.stop_session("s1"))
    world.chat.delete_session("s1")
    body = api_module._EventBody(
        msg={"type": "agent.cancelled"}, msg_type="cancelled", job_id=job.job_id if with_job_id else None
    )
    asyncio.run(api_module.push_worker_event(job.session_id, body))
    assert world.chat.get_session(job.session_id) is None


def test_slow_server_does_not_read_as_not_started(monkeypatch):
    def slow(session_id, body):
        raise httpx.ReadTimeout("timed out")

    monkeypatch.setattr(sub_agent_tools, "_post", slow)
    monkeypatch.setattr(sub_agent_tools, "get_request_session_id", lambda: "s1")
    text = spawn_agents(tasks("a", "b"), "r")
    assert not text.startswith("Not started")
    assert "may have started" in text and "Do not do their work" in text


def test_open_group_does_not_wait_for_the_queue(world):
    group = asyncio.run(service.open_group("s1", tasks("a", "b"), "r"))
    assert world.enqueued == []
    assert [run["status"] for run in group["runs"]] == ["queued", "queued"]


def test_failed_enqueue_leaves_no_job_behind(world, monkeypatch):
    enqueue = service._enqueue
    assert enqueue

    async def broken(*args, **kwargs):
        await enqueue(*args, **kwargs)
        raise ConnectionError("no queue")

    monkeypatch.setattr(service, "_enqueue", broken)
    asyncio.run(service.start_group("s1", tasks("a", "b"), "r"))
    assert [run["status"] for run in world.db.groups("s1")[0]["runs"]] == ["error", "error"]
    assert [world.jobs.get_active_job(job.session_id) for job in world.enqueued] == [None, None]


@pytest.mark.parametrize(("rerouted", "expected"), [("Check all servers", "stopped"), ("Other question", "running")])
def test_reroute_stops_only_what_the_prompt_started(world, rerouted, expected):
    start(world)
    world.chat.add_message("s1", "user", "query", content="Other question")
    asyncio.run(ws_endpoint._stop_replaced_sub_agents(world.chat, "s1", f"@agent {rerouted}"))
    assert world.db.groups("s1")[0]["status"] == expected


def test_deleting_the_last_active_child_chat_moves_the_group_on(world, monkeypatch):
    monkeypatch.setattr(api_module, "get_db", lambda: world.chat)
    first = start(world)
    service.on_change.append(events.notify)
    asyncio.run(finish(world, first))
    app = FastAPI()
    app.include_router(api_module.router)
    monkeypatch.setattr(api_module, "auth_enabled", lambda: False)
    assert TestClient(app).delete(f"/api/sessions/{world.enqueued[1].session_id}").status_code == 200
    group = world.db.groups("s1")[0]
    assert [run["status"] for run in group["runs"]] == ["done", "stopped"]
    assert group["status"] == "merging"
    assert world.ws.of("sub_agents.update")[-1]["group_status"] == "merging"


def test_deleting_a_child_chat_frees_its_slot(tmp_path, monkeypatch):
    world = build(tmp_path, monkeypatch, max_running=1)
    monkeypatch.setattr(api_module, "get_db", lambda: world.chat)
    monkeypatch.setattr(api_module, "auth_enabled", lambda: False)
    first = start(world)
    app = FastAPI()
    app.include_router(api_module.router)
    TestClient(app).delete(f"/api/sessions/{first.session_id}")
    assert [run["status"] for run in world.db.groups("s1")[0]["runs"]] == ["stopped", "running"]
    world.chat.engine.dispose()


def merge_input(*summaries):
    runs = [
        {"name": f"run-{i}", "status": "done", "error": None, "task": "Check", "summary": summary}
        for i, summary in enumerate(summaries)
    ]
    return reply._merge_input({"prompt": "Check all", "runs": runs})


def test_long_reports_reach_the_merge_in_full():
    text = merge_input("a" * 15_000 + "END-A", "short", "c" * 15_000 + "END-C")
    assert "END-A" in text and "END-C" in text
    assert "shortened" not in text


def test_a_cut_report_says_so():
    text = merge_input("a" * 200_000, "b" * 200_000)
    assert len(text) < reply._REPORTS_CHARS + 2_000
    assert text.count("[Report shortened") == 2
    assert "shortened" in reply._SYSTEM_PROMPT


def test_rules_keep_names_as_the_user_wrote_them():
    assert "exactly as the user wrote" in SPAWN_RULES
    assert "alias" in SPAWN_RULES


def test_parallel_planner_stays_out_of_sub_agents():
    """It runs everything through ``shell``, where ``ssh`` is blocked, and mutes the live calls of other runs."""
    assert ws_endpoint._parallel_blocked(True, "agent", {"_sub_agent": "run-1"}, sub_agents_offered=False)
    assert ws_endpoint._parallel_blocked(True, "agent", None, sub_agents_offered=False) is None


def test_stored_result_ends_the_run_when_the_status_got_lost(world, monkeypatch):
    job = start(world)
    world.chat.add_message(job.session_id, "assistant", "result", content="All fine", metadata={"type": "agent.result"})
    asyncio.run(service.sweep())
    assert world.db.run_by_child(job.session_id)["status"] == "running", "the worker may still be about to report"
    monkeypatch.setattr(service, "STATUS_GRACE_SECONDS", 0)
    asyncio.run(service.sweep())
    run = world.db.run_by_child(job.session_id)
    assert (run["status"], run["summary"]) == ("done", "All fine")
    assert world.jobs.get_active_job(job.session_id) is None


def test_password_nobody_fetches_is_dropped(world, monkeypatch):
    monkeypatch.setattr(state, "secret_responses", {})
    monkeypatch.setattr(state, "SECRET_KEEP_SECONDS", 0.05)
    child = start(world).session_id

    async def run():
        await events.answer_secret("s1", {"request_id": "late", "value": "fake", "session_id": child})
        assert len(state.secret_responses) == 1
        await asyncio.sleep(0.15)

    asyncio.run(run())
    assert state.secret_responses == {}


def test_refusal_names_the_pending_reply(world):
    start(world)
    group = world.db.groups("s1")[0]
    for run in group["runs"]:
        world.db.move_run(run["id"], frm=("running",), to="done")
    world.db.move_group(group["id"], frm=("running",), to="ready", reply="x")
    with pytest.raises(service.SpawnRefused) as refused:
        service.check("s1", tasks("c", "d"))
    assert "still running" not in str(refused.value)
    assert "combined reply" in str(refused.value)


@pytest.mark.parametrize(
    ("mode", "offered"), [("agent", True), ("web_search", True), ("chat", False), ("research", False)]
)
def test_offered_modes(monkeypatch, mode, offered):
    monkeypatch.setattr(ws_endpoint, "sub_agent_settings", lambda: SimpleNamespace(enabled=True))
    web = SimpleNamespace(source="web", parent_session_id=None)
    assert ws_endpoint._sub_agents_offered(mode, web, {}) is offered


@pytest.mark.parametrize("mode", ["agent", "web_search"])
def test_children_run_in_the_mode_of_the_parent(world, mode):
    """A child of @search keeps to the web tools."""
    parent(world, "s2", mode=mode)
    asyncio.run(service.start_group("s2", tasks("a", "b"), "r"))
    assert [job.mode for job in world.enqueued] == [mode, mode]
    assert all("_sub_agent_mode" not in job.overrides for job in world.enqueued)


class LoopSpy:
    """Stands in for ``AgentLoop`` and keeps what ``_run_web_search`` passes to it."""

    seen: dict = {}
    metadata: dict = {}

    def __init__(self, client, registry, **kwargs):
        LoopSpy.seen = kwargs

    def run(self, *, ctx):
        ctx.result = "answer"
        ctx.metadata.update(LoopSpy.metadata)
        return ctx


def run_search(world, monkeypatch, overrides, metadata=None):
    monkeypatch.setattr("agentforge.agent.AgentLoop", LoopSpy)
    monkeypatch.setattr("agentforge.client.AIClient", lambda **kwargs: Model(None))
    monkeypatch.setattr(Model.profile, "thinking_budget", None, raising=False)
    monkeypatch.setattr(ws_endpoint, "_inject_user_context", lambda prompt, rt: prompt)
    monkeypatch.setattr(ws_endpoint, "_store_last_exchange_from_db", lambda *a, **k: None)
    LoopSpy.metadata = metadata or {}
    registry = ToolRegistry()
    sub_agent_tools.register_sub_agent_tools(registry)
    broker: Any = SimpleNamespace(auto_accept=False)
    runtime: Any = SimpleNamespace(registry=registry)

    async def run():
        await ws_endpoint._run_web_search(
            world.ws,
            "q",
            "s1",
            runtime,
            world.chat,
            broker,
            asyncio.get_running_loop(),
            overrides,
        )

    asyncio.run(run())
    return LoopSpy.seen


def test_search_gets_the_tool_and_its_rules(world, monkeypatch):
    monkeypatch.setattr(sub_agent_tools, "sub_agent_settings", lambda: SimpleNamespace(enabled=True))
    seen = run_search(world, monkeypatch, {"_sub_agents": True, "_sub_agent_status": "two are running"})
    assert seen["tools"] == [*ws_endpoint._WEB_SEARCH_TOOLS, "spawn_agents"]
    assert SPAWN_RULES in seen["system_prompt"] and "two are running" in seen["system_prompt"]
    seen = run_search(world, monkeypatch, {"_sub_agent": "run-1"})
    assert seen["tools"] == list(ws_endpoint._WEB_SEARCH_TOOLS)
    assert SPAWN_RULES not in seen["system_prompt"]


def test_failed_search_is_marked(world, monkeypatch):
    run_search(world, monkeypatch, {}, {"agent_failed": True, "failure_reason": "Model unavailable"})
    result = [msg for msg in world.chat.get_messages("s1") if msg.type == "result"][-1]
    assert result.to_dict()["metadata"]["failed"] == "Model unavailable"


def test_reply_carries_the_time_since_the_prompt(world, monkeypatch):
    """Not since the sub-agents started, and not until a busy chat let the reply through."""
    monkeypatch.setattr(reply, "IDLE_SECONDS", 0.3)
    monkeypatch.setattr(reply, "POLL_SECONDS", 0.05)
    world.chat.add_message("s1", "user", "query", content="older")
    asked = world.chat.add_message("s1", "user", "query", content="compare")
    group = asyncio.run(service.start_group("s1", tasks("a", "b"), "r"))
    for run in group["runs"]:
        world.db.add_call(run["id"], "web_search")
        world.db.move_run(run["id"], frm=("running",), to="done", summary="fine")
    world.db.move_group(group["id"], frm=("running",), to="ready", reply="Both fine")
    world.jobs.cancel_active_jobs("s1")
    with world.chat.SessionLocal() as session:
        session.query(ChatMessage).filter(ChatMessage.id == asked.id).update(
            {"created_at": datetime.now() - timedelta(seconds=100)}
        )
        session.commit()
    asyncio.run(reply.post_when_idle(world.db.group(group["id"])))
    msg = world.ws.of("sub_agents.result")[0]
    assert 100 <= msg["elapsed"] < 100.3
    assert msg["tool_calls"] == 2
