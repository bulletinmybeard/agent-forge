"""``start: ask``: the user picks one stream or sub-agents before anything starts."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from agentforge.tools import sub_agent_tools
from agentforge.tools.registry import AlwaysAsk, ToolRegistry, tool
from agentforge.tools.sub_agent_tools import SubAgentsAsk, spawn_agents
from web.server.confirm import ConfirmationBroker, unanswered_confirm_request
from web.server.queue.jobs_common import HttpConfirmationBroker

TASKS = [{"name": "web-01", "task": "Check it"}, {"name": "db-01", "task": "Check it"}]
ONE_STREAM = "The user wants one stream. Do the work yourself."


class Server:
    def __init__(self):
        self.start, self.refuse, self.down, self.started, self.dry_runs = "ask", None, False, 0, 0

    def post(self, session_id, body):
        if body.get("dry_run"):
            self.dry_runs += 1
            if self.down:
                raise httpx.ConnectError("refused")
        if self.refuse:
            return httpx.Response(422, json={"detail": self.refuse})
        if not body.get("dry_run"):
            self.started += 1
        return httpx.Response(200, json={"names": [task["name"] for task in body["tasks"]], "start": self.start})


@pytest.fixture
def server(monkeypatch):
    fake = Server()
    monkeypatch.setattr(sub_agent_tools, "_post", fake.post)
    monkeypatch.setattr(sub_agent_tools, "get_request_session_id", lambda: "s1")
    return fake


def run(handler, tasks=TASKS):
    registry = ToolRegistry()
    registry.register(spawn_agents, in_process=True)
    registry.set_confirm_handler(handler)
    return registry.execute("spawn_agents", {"tasks": tasks, "reason": "Three servers at once"})


def never(prompt):
    raise AssertionError("asked")


def test_yes_starts(server):
    seen = []
    assert run(lambda prompt: seen.append(prompt) or True).startswith("Started in the background")
    assert server.started == 1
    assert isinstance(seen[0], AlwaysAsk) and seen[0].kind == "sub_agents"
    assert "Three servers at once" in seen[0] and "- web-01" in seen[0] and "- db-01" in seen[0]


def test_no_and_timeout_mean_one_stream(server):
    assert run(lambda prompt: False) == ONE_STREAM
    assert server.started == 0


def test_broken_dialog_means_one_stream(server):
    def broken(prompt):
        raise RuntimeError("socket gone")

    assert run(broken) == ONE_STREAM
    assert server.started == 0


def test_auto_never_asks(server):
    server.start = "auto"
    assert run(never).startswith("Started")


def test_refused_call_does_not_ask(server):
    server.refuse = "Names have to be unique."
    assert run(never) == "Not started. Names have to be unique."


def test_failed_check_asks_instead_of_starting(server):
    server.down = True
    assert run(lambda prompt: False) == ONE_STREAM
    assert server.started == 0


def test_kind_reaches_the_browser(monkeypatch):
    sent = []

    async def keep(self, *args):
        sent.extend(item for item in args if isinstance(item, dict))

    async def stop(_seconds):
        raise asyncio.CancelledError

    async def main():
        broker = ConfirmationBroker()
        broker.set_sender(sent.append)
        broker.auto_accept = True
        task = asyncio.create_task(broker.request(SubAgentsAsk("Split?")))
        await asyncio.sleep(0)
        assert not task.done()
        task.cancel()
        worker = HttpConfirmationBroker("s1")
        worker.auto_accept = True
        monkeypatch.setattr(HttpConfirmationBroker, "_persist_confirm", keep)
        monkeypatch.setattr("web.server.queue.jobs_common.asyncio.sleep", stop)
        with pytest.raises(asyncio.CancelledError):
            await worker.request(SubAgentsAsk("Split?"))

    asyncio.run(main())
    assert [msg["kind"] for msg in sent] == ["sub_agents", "sub_agents"]
    assert not any(msg.get("auto_accepted") for msg in sent)


def test_kind_survives_a_reload():
    asked = {"type": "confirm.request", "request_id": "c", "prompt": "Split?", "kind": "sub_agents"}
    found = unanswered_confirm_request([{"type": "confirm_prompt", "content": "Split?", "metadata": asked}])
    assert found and found["kind"] == "sub_agents"


def test_other_tools_unchanged():
    @tool(confirm_condition=lambda name: f"Write {name}?")
    def write_thing(name: str) -> str:
        """Write a thing."""
        return "wrote"

    def broken(prompt):
        raise RuntimeError

    registry = ToolRegistry()
    registry.register(write_thing)
    registry.set_confirm_handler(lambda prompt: False)
    assert registry.execute("write_thing", {"name": "a"}) == "Operation cancelled by user."
    registry.set_confirm_handler(broken)
    assert registry.execute("write_thing", {"name": "a"}) == "wrote"
    assert (AlwaysAsk.kind, AlwaysAsk.declined) == ("always", "Operation cancelled by user.")
