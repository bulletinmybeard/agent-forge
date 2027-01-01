"""What the parent chat hears from its sub-agents, and answers on the way back."""

from __future__ import annotations

import asyncio
import json

import pytest

from tests.sub_agent_world import build, finish, parent, tasks
from web.server import state
from web.server.sub_agents import events, service

ASK = {"type": "confirm.request", "request_id": "cr_1", "prompt": "Restart postgres?"}
SECRET = {"type": "secret.request", "request_id": "sr_1", "label": "sudo", "prompt": "Enter sudo password"}


def call(command):
    return {"type": "tool.call", "name": "shell", "args": {"command": command}}


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch)
    for name in ("confirm_responses", "secret_responses"):
        monkeypatch.setattr(state, name, {})
    monkeypatch.setattr(state, "session_auto_accept", set())
    monkeypatch.setattr(events, "_open", {})
    service.on_change.append(events.notify)
    asyncio.run(service.start_group("s1", tasks("web-01", "db-01"), "faster"))
    built.child = built.enqueued[0].session_id
    yield built
    built.chat.engine.dispose()


def status(world):
    return world.db.run_by_child(world.child)["status"]


def ask(world, msg=ASK):
    """The worker stores a question in the child chat, then it is forwarded."""
    if msg["type"] == "confirm.request":
        world.chat.add_message(world.child, "assistant", "confirm_prompt", content=msg["prompt"], metadata=msg)
    asyncio.run(events.forward(world.child, msg))


def test_started_is_stored_and_sent(world):
    stored = [msg for msg in world.chat.get_messages("s1") if msg.type == "sub_agents.started"]
    assert json.loads(stored[0].metadata_json)["names"] == ["web-01", "db-01"]
    assert world.ws.sent[0]["type"] == "sub_agents.started"


def test_normal_session_is_not_forwarded(world):
    before = list(world.ws.sent)
    asyncio.run(events.forward("s1", call("ls")))
    assert world.ws.sent == before


def test_tool_call_becomes_an_update(world):
    asyncio.run(events.forward(world.child, call("df -h")))
    asyncio.run(events.forward(world.child, {"type": "agent.tool_exec", "output": "SECRET OUTPUT"}))
    run = world.ws.of("sub_agents.update")[-1]["run"]
    assert (run["calls"], run["current"], run["status"]) == (1, "df -h", "running")
    assert "SECRET OUTPUT" not in json.dumps(world.ws.sent)


def test_short_call():
    assert events.short_call("shell", {"cwd": "/srv", "command": "df -h\nls"}) == "df -h"
    assert events.short_call("read_file", {"limit": 5, "path": "/etc/hosts"}) == "read_file: /etc/hosts"
    assert events.short_call("git_status", {}) == "git_status"
    assert len(events.short_call("shell", {"command": "x" * 300})) == 80


def test_final_status_reaches_the_parent(world):
    asyncio.run(finish(world, world.enqueued[0]))
    assert world.ws.of("sub_agents.update")[-1]["run"]["status"] == "done"
    asyncio.run(finish(world, world.enqueued[1]))
    last = world.ws.of("sub_agents.update")[-1]
    assert (last["group_status"], last["run"]) == ("merging", None)


def test_confirm_reaches_the_parent(world):
    ask(world)
    run = world.db.run_by_child(world.child)
    assert world.ws.of("confirm.request") == [
        {**ASK, "sub_agent": {"run_id": run["id"], "session_id": world.child, "name": "web-01"}}
    ]
    assert run["status"] == "waiting"


def test_auto_accepted_confirm_does_not_wait(world):
    ask(world, {**ASK, "auto_accepted": True})
    assert status(world) == "running"
    assert world.ws.of("confirm.request") == []


def test_other_tools_do_not_hide_an_open_question(world):
    """Up to four tool calls run at once, so events keep coming while one of them waits."""
    ask(world)
    asyncio.run(events.forward(world.child, call("ls")))
    assert status(world) == "waiting"


def test_no_socket(world):
    state.active_ws.clear()
    ask(world)
    assert status(world) == "waiting"


def answer(world, connected="s1", **extra):
    msg = {"type": "confirm.response", "request_id": "cr_1", "confirmed": True, "session_id": world.child, **extra}
    asyncio.run(events.answer_confirm(connected, msg))


def test_answer_goes_to_the_child(world):
    ask(world)
    answer(world)
    assert state.confirm_responses == {f"{world.child}:cr_1": {"confirmed": True, "auto_accept": False}}
    assert world.chat.get_messages(world.child)[-1].type == "confirm_answer"
    assert status(world) == "running"
    assert state.session_auto_accept == set()


def test_this_session_covers_that_child_only(world):
    ask(world)
    answer(world, auto_accept=True)
    assert state.session_auto_accept == {world.child}


def test_answer_for_a_stranger_is_refused(world):
    ask(world)
    parent(world, "s2")
    answer(world, connected="s2")
    asyncio.run(events.answer_secret("s2", {"request_id": "sr_1", "value": "x", "session_id": world.child}))
    assert state.confirm_responses == {} and state.secret_responses == {}
    assert status(world) == "waiting"


def test_answer_target(world):
    assert events.answer_target("s1", None) == "s1"
    assert events.answer_target("s1", "s1") == "s1"
    assert events.answer_target("s1", world.child) == world.child
    assert events.answer_target("s1", "other") is None


def test_answer_inside_the_child_chat(world):
    ask(world)
    world.chat.add_message(
        world.child,
        "assistant",
        "confirm_answer",
        metadata={"type": "confirm_answer", "request_id": "cr_1", "confirmed": True},
    )
    asyncio.run(events.answered(world.child, "cr_1"))
    assert status(world) == "running"


def test_secret_is_never_stored(world, monkeypatch):
    logged = []
    monkeypatch.setattr(events.logger, "handle", logged.append)
    ask(world, SECRET)
    assert status(world) == "waiting"
    assert world.ws.of("secret.request")[0]["sub_agent"]["name"] == "web-01"
    asyncio.run(events.answer_secret("s1", {"request_id": "sr_1", "value": "hunter2", "session_id": world.child}))
    assert state.secret_responses == {f"{world.child}:sr_1": {"value": "hunter2"}}
    assert status(world) == "running"
    stored = json.dumps([msg.to_dict() for sid in ("s1", world.child) for msg in world.chat.get_messages(sid)])
    seen = stored + json.dumps(world.buffer.events) + json.dumps(world.ws.sent) + str(logged)
    assert "hunter2" not in seen


def test_cancelled_secret(world):
    ask(world, SECRET)
    asyncio.run(events.answer_secret("s1", {"request_id": "sr_1", "cancelled": True, "session_id": world.child}))
    assert state.secret_responses == {f"{world.child}:sr_1": {"cancelled": True}}


def test_denied_after_timeout(world):
    ask(world)
    asyncio.run(events.forward(world.child, {"type": "confirm.timeout", "request_id": "cr_1"}))
    denied = {"type": "confirm_answer", "request_id": "cr_1", "confirmed": False, "timed_out": True}
    world.chat.add_message(world.child, "assistant", "confirm_answer", metadata=denied)
    asyncio.run(events.forward(world.child, denied))
    assert world.ws.of("confirm.timeout")[0]["sub_agent"]["session_id"] == world.child
    assert status(world) == "running"


def test_late_event_does_not_reopen(world):
    asyncio.run(finish(world, world.enqueued[0]))
    ask(world)
    asyncio.run(events.forward(world.child, call("ls")))
    assert status(world) == "done"
