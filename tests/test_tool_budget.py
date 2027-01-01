"""Light-route tool budget: one wrap-up nudge, then a forced final answer."""

from __future__ import annotations

from types import SimpleNamespace

from agentforge.agent import AgentLoop
from agentforge.client import ChatResponse
from agentforge.tools.registry import ToolRegistry
from web.server import ws_endpoint
from web.server.ws_endpoint import _light_route_tool_budget


def peek(path: str) -> str:
    """Read a file."""
    return f"contents of {path}"


class EndlessReader:
    """Calls a tool on every turn it is offered tools; answers only when tools are withheld."""

    def __init__(self) -> None:
        self.calls = 0
        self._config = SimpleNamespace(name="fake", model="fake", provider="fake")
        self.profile = self._config
        self.display_label = "fake"

    def chat(self, messages, tools=None, **_kw):
        if not tools:
            return ChatResponse(content="final answer")
        self.calls += 1
        return ChatResponse(tool_calls=[{"name": "peek", "arguments": {"path": f"f{self.calls}"}}])


def _run(**budget):
    registry = ToolRegistry()
    registry.register(peek, in_process=True)
    client = EndlessReader()
    loop = AgentLoop(client, registry, tools=["peek"], max_iterations=0, **budget)  # ty: ignore[invalid-argument-type]
    ctx = loop.run("review f1")
    nudges = [m for m in ctx.messages if m.get("role") == "user" and "routed as a small task" in str(m.get("content"))]
    return client, ctx, nudges


def test_nudge_once_then_force_final_answer():
    client, ctx, nudges = _run(tool_call_nudge=2, max_tool_calls=4)
    assert len(nudges) == 1
    assert client.calls == 4
    assert ctx.result == "final answer"


def test_budget_only_on_the_light_route(monkeypatch):
    # The defaults, not the limits from this machine's config or the example file.
    monkeypatch.setattr(ws_endpoint, "get_config", lambda: SimpleNamespace(get=lambda _key, default: default))
    assert _light_route_tool_budget("agent-light") == (5, 10)
    assert _light_route_tool_budget("agent") == (None, None)
    assert _light_route_tool_budget("agent-heavy") == (None, None)
