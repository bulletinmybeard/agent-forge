"""``spawn_agents`` and who gets it."""

from __future__ import annotations

from types import SimpleNamespace

import httpx
import pytest

from agentforge.sub_agents import SubAgentSettings
from agentforge.tools import sub_agent_tools
from agentforge.tools.registry import ToolRegistry
from agentforge.tools.sub_agent_tools import register_sub_agent_tools, spawn_agents, with_spawn_tool
from web.server import ws_endpoint
from web.server.ws_endpoint import SearchRuntime, _parallel_blocked, _sub_agents_offered

TASKS = [{"name": "web-01", "task": "Check it"}, {"name": "db-01", "task": "Check it"}]


@pytest.fixture
def switch(monkeypatch):
    def apply(enabled=True):
        settings = SubAgentSettings(enabled, "auto", 3, 6, 600)
        monkeypatch.setattr(sub_agent_tools, "sub_agent_settings", lambda: settings)
        monkeypatch.setattr(ws_endpoint, "sub_agent_settings", lambda: settings)

    apply()
    return apply


@pytest.fixture
def server(monkeypatch, switch):
    """A web process that answers with ``server.answer`` and records the bodies."""
    fake = SimpleNamespace(answer=httpx.Response(200, json={"names": ["web-01", "db-01"], "start": "auto"}), bodies=[])

    def request(session_id, body):
        fake.bodies.append((session_id, body))
        if isinstance(fake.answer, Exception):
            raise fake.answer
        return fake.answer

    monkeypatch.setattr(sub_agent_tools, "_post", request)
    monkeypatch.setattr(sub_agent_tools, "get_request_session_id", lambda: "s1")
    return fake


def test_not_registered_when_off(switch):
    switch(False)
    registry = ToolRegistry()
    assert register_sub_agent_tools(registry) == 0
    assert registry.list_tools() == []


def test_success_text(server):
    text = spawn_agents(TASKS, "faster")
    assert "web-01" in text and "db-01" in text
    assert "one short sentence" in text
    assert "Do not" in text
    assert server.bodies == [("s1", {"tasks": TASKS, "reason": "faster"})]


def test_tasks_as_json_text(server):
    spawn_agents('[{"name": "a", "task": "x"}, {"name": "b", "task": "y"}]', "r")  # ty: ignore[invalid-argument-type]
    assert server.bodies[0][1]["tasks"][1] == {"name": "b", "task": "y"}


def test_refusal_is_not_an_error_prefix(server):
    server.answer = httpx.Response(422, json={"detail": "Names have to be unique."})
    assert spawn_agents(TASKS, "r") == "Not started. Names have to be unique."


def test_server_down(server):
    server.answer = httpx.ConnectError("refused")
    assert spawn_agents(TASKS, "r").startswith("Not started.")


def test_only_offered_with_the_override(switch):
    assert with_spawn_tool(["shell"], True) == ["shell", "spawn_agents"]
    assert with_spawn_tool(["shell", "spawn_agents"], True) == ["shell", "spawn_agents"]
    assert with_spawn_tool(["shell", "spawn_agents"], False) == ["shell"]


def test_never_part_of_all_tools(switch):
    registry = ToolRegistry()
    register_sub_agent_tools(registry)
    runtime = SearchRuntime.__new__(SearchRuntime)
    runtime.registry, runtime.agent_profiles = registry, {}
    assert runtime.tools_for_profile("agent") == []
    assert registry.tool_specs() == []
    assert registry.tool_specs(["spawn_agents"])[0]["function"]["name"] == "spawn_agents"


def test_override_only_for_web_agent_chats(switch):
    web = SimpleNamespace(source="web", parent_session_id=None)
    assert _sub_agents_offered("agent", web, {})
    assert not _sub_agents_offered("research", web, {})
    assert not _sub_agents_offered("agent", web, {"incognito": True})
    assert not _sub_agents_offered("agent", web, {"_tool_profile": "browser"})
    assert not _sub_agents_offered("agent", SimpleNamespace(source="cli", parent_session_id=None), {})
    assert not _sub_agents_offered("agent", SimpleNamespace(source="web", parent_session_id="p"), {})
    assert not _sub_agents_offered("agent", None, {})
    switch(False)
    assert not _sub_agents_offered("agent", web, {})


def test_planner_skipped_when_offered():
    assert _parallel_blocked(True, "agent", None, sub_agents_offered=False) is None
    assert "spawn_agents" in _parallel_blocked(True, "agent", None, sub_agents_offered=True)
    assert _parallel_blocked(False, "agent", None, sub_agents_offered=False)
    assert _parallel_blocked(True, "pipeline", None, sub_agents_offered=False)
