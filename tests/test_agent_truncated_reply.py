"""The nudge after a cut-off reply names tools the run has."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentforge.agent import AgentLoop
from agentforge.client import ChatResponse
from agentforge.tools.registry import ToolRegistry


class CutOffOnce:
    def __init__(self) -> None:
        self.replies = [ChatResponse(content="<main>", done_reason="length")]
        self._config = SimpleNamespace(name="fake", model="fake", provider="fake")
        self.profile = self._config
        self.display_label = "fake"

    def chat(self, messages, tools=None, **_kw):
        return self.replies.pop(0) if self.replies else ChatResponse(content="done")


def _nudge(tool_name: str) -> str:
    def tool() -> str:
        """A tool."""
        return ""

    tool.__name__ = tool_name
    registry = ToolRegistry()
    registry.register(tool, in_process=True)
    loop = AgentLoop(CutOffOnce(), registry, tools=[tool_name], max_iterations=0)  # ty: ignore[invalid-argument-type]
    ctx = loop.run("build it")
    return next(m["content"] for m in ctx.messages if "was cut off" in str(m.get("content")))


def test_design_run_is_told_to_save_a_smaller_page():
    nudge = _nudge("design_save")
    assert "design_save" in nudge and "shorter" in nudge
    assert "code_edit" not in nudge


def test_other_runs_keep_the_file_tools():
    assert "code_edit" in _nudge("code_edit")


PART = "# Report\n\n## 1. Licence\nApache-2.0.\n\n## 2. Memory use\n- idle: 40 MB\n- index: not docu"
WHOLE = "# Report\n\n## 1. Licence\nApache-2.0.\n\n## 2. Memory use\n- idle: 40 MB\n- index: not documented\n\n## 3. Sources"


def _answer(*replies: ChatResponse, tools: tuple[str, ...] = ()) -> str:
    def tool() -> str:
        """A tool."""
        return "ok"

    registry = ToolRegistry()
    for name in tools:
        tool.__name__ = name
        registry.register(tool, in_process=True)
    model = CutOffOnce()
    model.replies = list(replies)
    return AgentLoop(model, registry, tools=list(tools), max_iterations=0).run("q").result  # ty: ignore[invalid-argument-type]


@pytest.mark.parametrize(
    "rest",
    [
        "- index: not documented\n\n## 3. Sources",
        "## 2. Memory use\n- idle: 40 MB\n- index: not documented\n\n## 3. Sources",
        WHOLE,
    ],
    ids=["continues", "repeats the last section", "starts over"],
)
def test_cut_off_answer_is_kept_and_nothing_appears_twice(rest):
    assert _answer(ChatResponse(content=PART, done_reason="length"), ChatResponse(content=rest)) == WHOLE


def test_new_opening_line_does_not_hide_a_fresh_start():
    fresh = f"Here is the complete answer:\n\n{WHOLE}"
    assert _answer(ChatResponse(content=PART, done_reason="length"), ChatResponse(content=fresh)) == fresh


def test_cut_off_text_before_a_tool_call_is_not_part_of_the_answer():
    call = ChatResponse(tool_calls=[{"name": "write_note", "arguments": {}}])
    replies = [ChatResponse(content=PART, done_reason="length"), call, ChatResponse(content="Saved the note.")]
    assert _answer(*replies, tools=("write_note",)) == "Saved the note."


def test_cut_off_reasoning_is_not_part_of_the_answer():
    counted = "\n".join(f"{n}: line" for n in range(1, 20))
    replies = [ChatResponse(content=counted, done_reason="length"), ChatResponse(content="The file is fine.")]
    assert _answer(*replies) == "The file is fine."


def test_cut_off_design_page_is_not_part_of_the_answer():
    replies = [ChatResponse(content="<main>\n<h1>Hi</h1>\n<p", done_reason="length"), ChatResponse(content="Saved it.")]
    assert _answer(*replies, tools=("design_save",)) == "Saved it."
