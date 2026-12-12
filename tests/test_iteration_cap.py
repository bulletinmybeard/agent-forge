"""Round caps come from the iterations: block, not from code."""

from types import SimpleNamespace
from typing import cast

from agentforge.agent import AgentLoop
from agentforge.client import AIClient
from agentforge.iterations import configured_cap, iteration_cap, parse_iteration_cap
from agentforge.tools import ToolRegistry
from web.server import ws_endpoint


class _Cfg:
    def __init__(self, data: dict):
        self._data = data

    def get(self, key: str, default=None):
        node = self._data
        for part in key.split("."):
            if isinstance(node, dict) and part in node:
                node = node[part]
            else:
                return default
        return node


def test_parse_iteration_cap_keeps_only_a_positive_int():
    assert parse_iteration_cap(8) == 8
    assert parse_iteration_cap("8") == 8
    assert parse_iteration_cap(0) is None
    assert parse_iteration_cap(-3) is None
    assert parse_iteration_cap(None) is None
    assert parse_iteration_cap(True) is None
    assert parse_iteration_cap("nope") is None


def test_iteration_cap_reads_the_yaml_key(monkeypatch):
    monkeypatch.setattr(
        "agentforge.iterations.get_config",
        lambda: _Cfg({"iterations": {"search": 8, "sql": 0}}),
    )
    assert iteration_cap("search") == 8
    assert iteration_cap("sql") is None
    assert iteration_cap("missing") is None


def test_configured_cap_uses_the_agent_value_then_the_fallback(monkeypatch):
    monkeypatch.setattr(
        "agentforge.iterations.get_config",
        lambda: _Cfg({"iterations": {"custom_agent": 10}}),
    )
    assert configured_cap({"max_iterations": 35}, "custom_agent") == 35
    assert configured_cap({"max_iterations": 0}, "custom_agent") is None
    assert configured_cap({}, "custom_agent") == 10


def test_agent_loop_uses_the_configured_default_unless_passed(monkeypatch):
    monkeypatch.setattr("agentforge.agent.iteration_cap", lambda key: 4)
    client = cast(AIClient, SimpleNamespace())
    registry = cast(ToolRegistry, SimpleNamespace())
    omitted = AgentLoop(client=client, registry=registry)
    explicit = AgentLoop(client=client, registry=registry, max_iterations=3)
    opened = AgentLoop(client=client, registry=registry, max_iterations=0)
    assert omitted._max_iterations == 4
    assert explicit._max_iterations == 3
    assert opened._max_iterations is None


def test_research_max_iterations_has_no_numeric_fallback(monkeypatch):
    monkeypatch.setattr(ws_endpoint, "get_config", lambda: _Cfg({"research": {}}))
    assert ws_endpoint._research_settings()["max_iterations"] is None
    monkeypatch.setattr(
        ws_endpoint,
        "get_config",
        lambda: _Cfg({"research": {"max_iterations": 0}}),
    )
    assert ws_endpoint._research_settings()["max_iterations"] is None
    monkeypatch.setattr(
        ws_endpoint,
        "get_config",
        lambda: _Cfg({"research": {"max_iterations": 6}}),
    )
    assert ws_endpoint._research_settings()["max_iterations"] == 6
