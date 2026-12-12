"""Discovery synthesis keeps a report when the planner reply is not clean JSON."""

from typing import Any, cast

from agentforge.client import ChatResponse
from agentforge.discovery import (
    AreaFinding,
    DiscoveryRunner,
    _loads_model_json,
)
from agentforge.tools import ToolRegistry


class _Planner:
    def __init__(self, content: str, thinking: str | None = None) -> None:
        self._content = content
        self._thinking = thinking

    def chat(self, messages: list[dict], temperature: float = 0.2) -> ChatResponse:
        return ChatResponse(content=self._content, thinking=self._thinking)


def _runner(content: str, thinking: str | None = None) -> DiscoveryRunner:
    client = _Planner(content, thinking)
    return DiscoveryRunner(
        planner_client=cast(Any, client),
        worker_client=cast(Any, client),
        registry=cast(ToolRegistry, object()),
        max_rounds=1,
        max_workers=1,
        output_max_chars=3000,
    )


def _finding() -> AreaFinding:
    return AreaFinding(
        area_id="docker",
        area_label="Docker",
        raw_outputs=[{"command": "docker system df", "output": "Images  1GB"}],
    )


def test_model_json_accepts_fences_literals_and_trailing_commas():
    text = """Here is the plan:
```json
{
  "summary": "Two containers are running.",
  "total_reclaimable": "",
  "recommendations": [
    {
      "area": "Docker",
      "action": "Leave them",
      "size": "",
      "risk": "safe",
      "commands": [],
      "needs_sudo": False,
      "needs_confirm": True,
    },
  ],
}
```
"""
    data = _loads_model_json(text)
    assert data is not None
    assert data["summary"] == "Two containers are running."
    assert data["recommendations"][0]["needs_sudo"] is False


def test_a_quoted_command_keeps_python_literals():
    text = '{"summary": "echo True", "total_reclaimable": "", "recommendations": []}'
    data = _loads_model_json(text)
    assert data is not None
    assert data["summary"] == "echo True"


def test_unparseable_synthesis_keeps_the_playbook_output():
    playbook = "## Disk Footprint (docker system df)\nTYPE  SIZE\nImages  1GB"
    plan = _runner("not json at all").synthesise(
        "Audit the security posture of this machine, including open ports",
        [_finding()],
        extra_context=playbook,
    )
    assert plan.summary.startswith("Synthesis failed")
    assert "docker system df" in plan.raw_report
    assert "Images  1GB" in plan.raw_report
    assert plan.recommendations == []


def test_unparseable_synthesis_falls_back_to_command_transcripts():
    plan = _runner("").synthesise("what is using disk", [_finding()])
    assert "$ docker system df" in plan.raw_report
    assert "Images  1GB" in plan.raw_report


def test_synthesis_reads_json_from_the_thinking_channel():
    reply = '{"summary": "From the thinking channel.", "total_reclaimable": "", "recommendations": []}'
    plan = _runner("I will answer in prose.", thinking=reply).synthesise("docker status", [_finding()])
    assert plan.summary == "From the thinking channel."
    assert plan.raw_report == ""


def test_valid_synthesis_has_no_raw_report():
    reply = '{"summary": "Containers are healthy.", "total_reclaimable": "", "recommendations": []}'
    plan = _runner(reply).synthesise("docker status", [_finding()])
    assert plan.summary == "Containers are healthy."
    assert plan.raw_report == ""
