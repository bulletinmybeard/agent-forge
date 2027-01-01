"""Tool calls that arrive as Kimi's native markup in the text are run."""

from __future__ import annotations

import pytest
from test_ollama_thinking import _backend, _raw


def _argument(key: str, kind: str, value: str) -> str:
    return f'<|open|>argument key="{key}" type="{kind}"<|sep|>{value}<|close|>argument<|sep|>'


def _call(name: str, *arguments: str) -> str:
    return f'<|open|>call tool="{name}" index="1"<|sep|>{"".join(arguments)}<|close|>call<|sep|>'


def _block(*calls: str) -> str:
    return f"<|open|>tools<|sep|>{''.join(calls)}<|close|>tools<|sep|>"


EDIT = _call(
    "design_edit",
    _argument("base_version", "number", "2"),
    _argument("summary", "string", "Add twigs."),
    _argument("edits", "array", '[{"old":"<path d=\\"M2 12\\">","new":"<path>"}]'),
)


def test_leaked_block_becomes_a_tool_call():
    resp = _backend()._wrap_response(_raw(content=f"Small edits.{_block(EDIT)}\n"))
    assert resp.tool_calls == [
        {
            "name": "design_edit",
            "arguments": {
                "base_version": 2,
                "summary": "Add twigs.",
                "edits": [{"old": '<path d="M2 12">', "new": "<path>"}],
            },
        }
    ]
    assert resp.content == "Small edits."


@pytest.mark.parametrize(
    "content",
    [
        _block(EDIT).removesuffix("<|close|>tools<|sep|>"),
        _block(_call("design_edit", _argument("edits", "array", "[{"))),
        f"{_block(EDIT)} That is what the call looks like.",
    ],
    ids=["cut off", "broken argument", "quoted mid-reply"],
)
def test_incomplete_or_quoted_blocks_are_left_alone(content):
    resp = _backend()._wrap_response(_raw(content=content))
    assert resp.tool_calls is None
    assert resp.content == content
