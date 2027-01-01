"""@design reads, saves and fixes in one run. The loop guards must let it."""

from __future__ import annotations

from types import SimpleNamespace

from agentforge.agent import AgentLoop
from agentforge.client import ChatResponse
from agentforge.tools.registry import ToolRegistry


class Scripted:
    def __init__(self, calls: list[tuple[str, dict]]) -> None:
        self.calls = list(calls)
        self._config = SimpleNamespace(name="fake", model="fake", provider="fake")
        self.profile = self._config
        self.display_label = "fake"

    def chat(self, messages, tools=None, **_kw):
        if not tools or not self.calls:
            return ChatResponse(content="done")
        name, arguments = self.calls.pop(0)
        return ChatResponse(tool_calls=[{"name": name, "arguments": arguments}])


def _run(calls, save_result="Saved as version 2."):
    saves = []

    def design_get(version: int = 0) -> str:
        """Read the page."""
        return "Version 1"

    def design_edit(summary: str) -> str:
        """Change the page."""
        saves.append(summary)
        return save_result

    registry = ToolRegistry()
    registry.register(design_get, in_process=True)
    registry.register(design_edit, in_process=True)
    client = Scripted(calls)
    loop = AgentLoop(client, registry, tools=["design_get", "design_edit"], max_iterations=0)  # ty: ignore[invalid-argument-type]
    ctx = loop.run("change it")
    nudges = [m for m in ctx.messages if "repeating the same tool call" in str(m.get("content"))]
    return saves, ctx, nudges


def test_reading_again_after_each_change_is_not_a_loop():
    calls = [call for n in range(4) for call in (("design_get", {}), ("design_edit", {"summary": f"change {n}"}))]
    saves, ctx, nudges = _run(calls)
    assert len(saves) == 4
    assert nudges == []
    assert ctx.result == "done"


def test_reading_without_changing_is_still_a_loop():
    _, ctx, nudges = _run([("design_get", {})] * 6)
    assert nudges
    assert ctx.result != "done"


def test_the_same_change_again_is_still_a_loop():
    saves, _, nudges = _run([("design_edit", {"summary": "same"})] * 6)
    assert nudges and len(saves) == 3
