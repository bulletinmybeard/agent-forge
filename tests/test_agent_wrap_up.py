"""After a small fix has been checked, the model is told to answer."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from agentforge.agent import AgentLoop
from agentforge.client import ChatResponse
from agentforge.tools.registry import ToolRegistry

MARK = "[System] The edit is in"
EDIT = ("code_edit", {"file_path": "/project/tool.tsx", "old_text": "a", "new_text": "b"})


class Scripted:
    """Makes the given calls, one round each, then answers."""

    def __init__(self, rounds) -> None:
        self.rounds = list(rounds)
        self.profile = self._config = SimpleNamespace(name="fake", model="fake", provider="fake")
        self.display_label = "fake"

    def chat(self, messages, tools=None, **_kw):
        if not self.rounds:
            return ChatResponse(content="done")
        return ChatResponse(tool_calls=[{"name": name, "arguments": args} for name, args in self.rounds.pop(0)])


def check(number: int, command: str = "curl"):
    return ("run_check", {"command": f"{command} {number}"})


def reminders(*rounds) -> list[int]:
    """How many tool results the model had seen before each reminder."""

    def code_edit(file_path: str, old_text: str = "", new_text: str = "") -> str:
        """Edit."""
        return "Error: old_text is not in the file." if old_text == "missing" else "✓ VERIFIED tool.tsx updated"

    def write_file(path: str, content: str = "") -> str:
        """Write."""
        return "Wrote it"

    def run(command: str) -> str:
        """Run. Not named shell, whose commands go to a model for a safety check."""
        return "Error: it broke" if command.startswith("fail") else "200"

    run.__name__ = "run_check"
    registry = ToolRegistry()
    for tool in (code_edit, write_file, run):
        registry.register(tool, in_process=True)
    names = ["code_edit", "write_file", "run_check"]
    loop = AgentLoop(Scripted(rounds), registry, tools=names, max_iterations=20)  # ty: ignore[invalid-argument-type]
    # Both would ask a real model.
    loop._max_retries, loop._search_escalation = 0, False
    seen, found = 0, []
    for message in loop.run("fix it").messages:
        seen += message["role"] == "tool"
        if str(message.get("content")).startswith(MARK):
            found.append(seen)
    return found


def test_told_after_the_first_check_and_again_when_it_goes_on():
    assert reminders([EDIT], [check(1)]) == [2]
    assert reminders([EDIT], *[[check(n)] for n in range(5)]) == [2, 4, 6]


def test_not_told_before_an_edit_or_when_it_did_not_work():
    assert reminders([check(1)], [check(2)], [check(3)]) == []
    assert reminders([("code_edit", {**EDIT[1], "old_text": "missing"})], [check(1)]) == []


def test_a_failed_check_leaves_room_to_look_further():
    assert reminders([EDIT], [check(1, "fail")]) == []


def test_a_second_edit_starts_over():
    again = ("code_edit", {**EDIT[1], "old_text": "c"})
    assert reminders([EDIT], [check(1, "fail")], [again], [check(2)]) == [4]


@pytest.mark.parametrize(
    "more",
    [("code_edit", {**EDIT[1], "file_path": "/project/other.tsx"}), ("write_file", {"path": "/project/new.ts"})],
)
def test_larger_work_is_left_alone(more):
    assert reminders([EDIT], [more], *[[check(n)] for n in range(4)]) == []


def test_scratch_files_are_no_larger_work():
    assert reminders([EDIT], [("write_file", {"path": "/tmp/check.py"})], [check(1)], [check(2)]) == [2, 4]
