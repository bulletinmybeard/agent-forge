"""Small edits go in without a model, and half a file is never written."""

from __future__ import annotations

import pytest

from agentforge import client
from agentforge.agent import AgentLoop
from agentforge.client import ChatResponse
from agentforge.tools.code_edit import code_edit
from agentforge.tools.registry import ToolRegistry

TEXT = "import { a } from './aa'\nimport { b } from './b'\n" + "".join(f"line {n}\n" for n in range(900))


@pytest.fixture
def target(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENTFORGE_SNAPSHOT_DIR", str(tmp_path / "snapshots"))
    monkeypatch.setattr(client, "AIClient", NoModel)
    path = tmp_path / "tool.tsx"
    path.write_text(TEXT)
    return path


class NoModel:
    def __init__(self, *_args, **_kw):
        raise AssertionError("a model was asked")


def answers(monkeypatch, response):
    class Model:
        def __init__(self, *_args, **_kw):
            pass

        def chat(self, *_args, **_kw):
            return response

    monkeypatch.setattr(client, "AIClient", Model)


def test_exact_text_is_replaced_without_a_model(target):
    result = code_edit(str(target), old_text="from './aa'", new_text="from './a'")
    assert "VERIFIED" in result and "(+1 -1 lines)" in result
    assert target.read_text() == TEXT.replace("./aa", "./a")


def test_the_preview_shows_and_applies_the_same_edit(target):
    proposed = code_edit(str(target), old_text="line 7\n", new_text="", _propose=True)
    parsed = AgentLoop._parse_propose(proposed)
    assert parsed and (parsed["additions"], parsed["deletions"]) == (0, 1)
    assert target.read_text() == TEXT
    code_edit(str(target), _apply_token=parsed["token"])
    assert target.read_text() == TEXT.replace("line 7\n", "")


@pytest.mark.parametrize(
    ("args", "says"),
    [
        ({"old_text": "nowhere", "new_text": "x"}, "not in"),
        ({"old_text": "import", "new_text": "x"}, "2 times"),
        ({"old_text": "line 7\n"}, "new_text"),
        ({}, "instruction"),
    ],
)
def test_an_unclear_edit_changes_nothing(target, args, says):
    result = code_edit(str(target), **args)
    assert result.startswith("Error") and says in result
    assert target.read_text() == TEXT


@pytest.mark.parametrize(
    "answer",
    [
        ChatResponse(content=TEXT[: TEXT.index("line 500")], done_reason="length"),
        # Not every provider reports it. This one ends in the middle of a line.
        ChatResponse(content=TEXT[: TEXT.index("line 500") + 3]),
    ],
)
def test_a_cut_off_answer_is_not_written(target, monkeypatch, answer):
    answers(monkeypatch, answer)
    for extra in ({}, {"_propose": True}):
        result = code_edit(str(target), "fix the import", **extra)
        assert result.startswith("Error") and "old_text" in result
    assert target.read_text() == TEXT


def test_a_model_may_still_remove_the_end(target, monkeypatch):
    shorter = TEXT[: TEXT.index("line 500")]
    answers(monkeypatch, ChatResponse(content=shorter, done_reason="stop"))
    assert "VERIFIED" in code_edit(str(target), "remove everything from line 500 on")
    assert target.read_text() == shorter


def test_the_model_is_told_about_exact_edits():
    spec = ToolRegistry._func_to_spec("code_edit", code_edit)["function"]
    assert {"old_text", "new_text"} <= set(spec["parameters"]["properties"])
    assert spec["parameters"]["required"] == ["file_path"]
    assert "old_text" in spec["description"]
