"""The @browser agent entry, its prompt and who can use it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from agentforge.browser import BrowserSettings
from tests.test_browser_tools import TOOLS
from web.server import ws_endpoint

ROOT = Path(__file__).resolve().parents[1]


def _agent() -> dict:
    return yaml.safe_load((ROOT / "custom_agents.example.yaml").read_text())["agents"]["browser"]


def test_agent_entry():
    agent = _agent()
    assert agent["aliases"] == ["@browser"]
    assert agent["tools"] == TOOLS
    assert "auto_route" not in agent
    prompt = (ROOT / agent["system_prompt"]).read_text()
    assert all(name in prompt for name in TOOLS)


@pytest.mark.parametrize("enabled", [True, False])
def test_hidden_when_off(monkeypatch, enabled):
    monkeypatch.setattr(
        "agentforge.config._config_with_example_fallback", lambda path: ROOT / "custom_agents.example.yaml"
    )
    monkeypatch.setattr(ws_endpoint, "browser_settings", lambda: BrowserSettings(enabled=enabled))
    runtime: Any = SimpleNamespace(custom_agents={}, _raw_config={})
    ws_endpoint.SearchRuntime._load_custom_agents(runtime)
    assert ("@browser" in runtime.custom_agents) is enabled


def test_no_other_mode_has_the_tools():
    names = ["shell", "spawn_agents", *TOOLS]
    runtime: Any = SimpleNamespace(registry=SimpleNamespace(list_tools=lambda: names), agent_profiles={})
    assert ws_endpoint.SearchRuntime.tools_for_profile(runtime, "agent") == ["shell"]
    assert not set(TOOLS) & set(ws_endpoint._WEB_SEARCH_TOOLS)


def test_machine_choice_is_handed_over(monkeypatch):
    chosen = []
    service = SimpleNamespace(prefer_machine=lambda *args: chosen.append(args))
    monkeypatch.setattr(ws_endpoint.browser_tests, "running", lambda: service)
    for mode in ("custom:browser", "agent"):
        overrides = {"browser_machine": "laptop", "x": 1}
        ws_endpoint._hand_over_browser_machine(mode, "s1", overrides)
        assert overrides == {"x": 1}
    ws_endpoint._hand_over_browser_machine("custom:browser", "s1", {"browser_machine": ["no"]})
    assert chosen == [("s1", "laptop")]


@pytest.mark.parametrize(
    ("mode", "session", "overrides", "refused"),
    [
        ("custom:browser", SimpleNamespace(source="web"), {}, False),
        ("custom:browser", SimpleNamespace(source=None), {}, False),
        ("custom:browser", SimpleNamespace(source="web"), {"incognito": True}, True),
        ("custom:browser", SimpleNamespace(source="cli"), {}, True),
        ("custom:browser", None, {}, True),
        ("agent", SimpleNamespace(source="cli"), {"incognito": True}, False),
    ],
)
def test_where_it_works(mode, session, overrides, refused):
    assert bool(ws_endpoint._browser_refusal(mode, session, overrides)) is refused
