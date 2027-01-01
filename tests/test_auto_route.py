"""Custom agents are opt-in for the LLM mode router (auto_route: true)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import agentforge.intent_classifier as ic
import web.server.ws_endpoint as wsmod


def _run(monkeypatch, agents, connectors=None):
    seen = {}

    async def fake_classify(query, **kwargs):
        seen["custom_agents"] = kwargs.get("custom_agents")
        return ic.RouteResult(mode="chat", reason="test", source="llm")

    monkeypatch.setattr(ic, "classify_intent", fake_classify)
    monkeypatch.setattr(wsmod, "_classify_mode_heuristic", lambda *a, **k: ("chat", "low"))
    monkeypatch.setattr(wsmod, "_connector_aliases", lambda rt: connectors or {})
    monkeypatch.setattr(wsmod, "_strip_custom_prefix", lambda q, rt: (q, None))
    rt: Any = SimpleNamespace(custom_agents=agents)
    asyncio.run(wsmod._classify_mode("Add a note to ignore ~/archive", rt))
    return seen["custom_agents"] or []


def test_auto_route_false_agent_is_hidden_from_router(monkeypatch):
    agents = {
        "@notes": {"id": "notes", "description": "Notes app agent", "auto_route": False},
        "@cloud": {"id": "cloud", "description": "Cloud storage", "auto_route": True},
    }
    aliases = [entry["alias"] for entry in _run(monkeypatch, agents)]
    assert aliases == ["cloud"]


def test_agents_without_the_key_are_not_offered(monkeypatch):
    agents = {"@cloud": {"id": "cloud", "description": "Cloud storage"}}
    assert _run(monkeypatch, agents) == []


def test_client_pinned_agent_is_never_offered(monkeypatch):
    agents = {"@afemail": {"id": "afemail", "description": "Mail search, CSV export", "auto_route": True}}
    assert _run(monkeypatch, agents) == []


def test_connector_agents_stay_routable_without_the_key(monkeypatch):
    connectors = {"@drive": {"id": "drive", "description": "My Drive", "source": "connector"}}
    assert [e["alias"] for e in _run(monkeypatch, {}, connectors)] == ["drive"]


def test_example_config_marks_notes_agent_as_not_auto_routed():
    from pathlib import Path

    import yaml

    data = yaml.safe_load((Path(__file__).resolve().parents[1] / "custom_agents.example.yaml").read_text())
    assert (data.get("agents", data))["notes"]["auto_route"] is False
