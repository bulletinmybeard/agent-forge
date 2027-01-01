"""Sub-agents and the user's own prompts do not take each other's worker slots."""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest

from agentforge import sub_agents
from web.server.queue import jobs_common, jobs_saq, settings_shared, settings_tools


@pytest.fixture
def running(monkeypatch):
    """Run jobs that block until released. Returns the started job ids for a list of (id, is_sub_agent)."""
    monkeypatch.setattr(jobs_saq, "extra_agent_slots", lambda: 3)
    monkeypatch.setattr(jobs_common, "_post_status", lambda *a, **k: None)
    monkeypatch.setattr(jobs_saq, "_agent_semaphore", None)
    monkeypatch.setattr(jobs_saq, "_sub_agent_semaphore", None)

    def run(jobs):
        async def main():
            started, release = [], asyncio.Event()

            async def execute(ctx, job_id, *rest):
                started.append(job_id)
                await release.wait()

            monkeypatch.setattr(jobs_saq, "_execute_agent_job", execute)
            pending = []
            for job_id, is_sub_agent in jobs:
                overrides = json.dumps({"_sub_agent": "r"}) if is_sub_agent else None
                job = jobs_saq.run_agent_job_saq(
                    {}, job_id=job_id, session_id="s", query="q", mode="agent", overrides_json=overrides
                )
                pending.append(asyncio.create_task(job))
            await asyncio.sleep(0.05)
            seen = list(started)
            release.set()
            await asyncio.gather(*pending)
            return seen

        return asyncio.run(main())

    return run


def test_own_semaphore(running):
    assert running([("a", False), ("b", False), ("c", False), ("sub", True)]) == ["a", "b", "sub"]


def test_sub_agents_leave_the_normal_slots(running):
    subs = [(f"s{i}", True) for i in range(4)]
    assert running([*subs, ("mine", False)]) == ["s0", "s1", "s2", "mine"]


@pytest.mark.parametrize(("extra", "expected"), [(0, 4), (3, 7)])
def test_concurrency(monkeypatch, extra, expected):
    monkeypatch.setattr(sub_agents, "extra_agent_slots", lambda: extra)
    monkeypatch.delenv("AGENTFORGE_SAQ_TOOLS_CONCURRENCY", raising=False)
    try:
        assert importlib.reload(settings_shared).settings["concurrency"] == expected
        monkeypatch.setattr(settings_tools, "extra_agent_slots", lambda: extra)
        monkeypatch.setattr(settings_tools, "tools_worker_concurrency", lambda: 4)
        assert settings_tools._build_settings()["concurrency"] == expected
    finally:
        monkeypatch.undo()
        importlib.reload(settings_shared)
