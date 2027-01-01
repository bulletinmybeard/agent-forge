"""The ``sub_agents`` block of framework-config.yaml."""

from __future__ import annotations

import pytest

from agentforge import sub_agents
from agentforge.sub_agents import SubAgentSettings, extra_agent_slots, sub_agent_settings


@pytest.fixture
def configure(monkeypatch):
    def apply(**values):
        class Config:
            def get(self, path, default=None):
                return values.get(path.removeprefix("sub_agents."), default)

        monkeypatch.setattr(sub_agents, "get_config", lambda: Config())
        monkeypatch.setattr(sub_agents, "agent_dispatch_timeout", lambda: 900.0)

    return apply


def test_defaults_without_a_section(configure):
    configure()
    assert sub_agent_settings() == SubAgentSettings(False, "ask", 3, 6, 600)
    assert extra_agent_slots() == 0


def test_enabled_adds_slots(configure):
    configure(enabled=True, max_running=2, start="auto")
    assert sub_agent_settings().start == "auto"
    assert extra_agent_slots() == 2


def test_unknown_start_counts_as_ask(configure):
    configure(start="maybe")
    assert sub_agent_settings().start == "ask"


def test_unusable_numbers_fall_back(configure):
    configure(max_running=0, max_per_group="many", timeout_seconds=None)
    assert sub_agent_settings() == SubAgentSettings(False, "ask", 3, 6, 600)


def test_timeout_stays_below_the_job_timeout(configure, monkeypatch):
    warnings = []
    monkeypatch.setattr(sub_agents.logger, "warning", lambda *args: warnings.append(args))
    configure(timeout_seconds=900)
    assert sub_agent_settings().timeout_seconds == 870
    assert len(warnings) == 1
