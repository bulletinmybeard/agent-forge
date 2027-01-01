"""The tools @design works with. They call the web process over HTTP."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from agentforge.agent import AgentLoop
from agentforge.tools import design_tools
from agentforge.tools.registry import ToolRegistry

PAGE = {
    "version": 3,
    "current_version": 3,
    "title": "Contact",
    "html": "<h1>Contact</h1>",
    "summary": "s",
    "reverted_from": None,
    "created_at": "2026-01-01T00:00:00",
}


@pytest.fixture
def http(monkeypatch):
    calls = []
    answer: dict[str, Any] = {"status": 200, "body": {"version": 4, "title": "Contact"}}

    def fake(method, session_id, path="", **kwargs):
        calls.append((method, session_id, path, kwargs))
        return httpx.Response(answer["status"], json=answer["body"])

    monkeypatch.setattr(design_tools, "_request", fake)
    monkeypatch.setattr(design_tools, "get_request_session_id", lambda: "s1")
    return calls, answer


def test_schema_types():
    registry = ToolRegistry()
    assert design_tools.register_design_tools(registry) == 6
    specs = {spec["function"]["name"]: spec["function"]["parameters"] for spec in registry.tool_specs()}
    assert specs["design_edit"]["properties"]["edits"]["type"] == "array"
    assert specs["design_edit"]["properties"]["base_version"]["type"] == "integer"
    assert specs["design_save"]["properties"]["html"]["type"] == "string"
    assert specs["design_get"]["required"] == []
    for parameters in specs.values():
        assert all(prop.get("description") for prop in parameters["properties"].values())


def test_get_shows_version_and_html(http):
    _, answer = http
    answer["body"] = PAGE
    out = design_tools.design_get()
    assert out.startswith("Version 3")
    assert "<h1>Contact</h1>" in out


def test_design_get_lists_and_reads_drafts(http):
    _, answer = http
    answer["body"] = {**PAGE, "components": {"rating": {"tsx": "const a = 1", "css": ".a {}"}}}
    assert "Drafts: rating" in design_tools.design_get()
    out = design_tools.design_get(file="rating")
    assert "const a = 1" in out and ".a {}" in out and "<h1>" not in out
    assert design_tools.design_get(file="nope").startswith("Error:")


def test_get_without_page(http):
    _, answer = http
    answer.update(status=404, body={"detail": "not found"})
    out = design_tools.design_get()
    assert "no page yet" in out and "base_version 0" in out
    assert design_tools.design_get(7).startswith("Error:")


def test_save_sends_the_page(http):
    calls, _ = http
    assert "version 4" in design_tools.design_save("Contact", "<p>x</p>", "First", 0)
    method, session_id, path, kwargs = calls[0]
    assert (method, session_id, path) == ("POST", "s1", "/save")
    assert kwargs["json"] == {"title": "Contact", "html": "<p>x</p>", "summary": "First", "base_version": 0}


def test_rejected_save_lists_reasons(http):
    _, answer = http
    answer.update(status=422, body={"detail": "rejected", "errors": ["one", "two"]})
    assert design_tools.design_save("t", "h", "s", 0).splitlines() == ["Not saved.", "- one", "- two"]


def test_invalid_arguments_are_explained(http):
    _, answer = http
    answer.update(status=422, body={"detail": [{"loc": ["body", "base_version"], "msg": "Field required"}]})
    out = design_tools.design_save("t", "h", "s", 0)
    assert "base_version" in out and "Field required" in out


def test_stale_save_says_what_to_do(http):
    _, answer = http
    answer.update(status=409, body={"detail": "stale version", "current_version": 5})
    out = design_tools.design_save("t", "h", "s", 3)
    assert out.startswith("Not saved.") and "version 5" in out and "design_get" in out


@pytest.mark.parametrize(("status", "body"), [(422, {"errors": ["one"]}), (409, {"current_version": 5})])
def test_a_refusal_is_not_a_tool_failure(http, status, body):
    """Four failures in a row abort the run, and a refused page is there to be fixed."""
    _, answer = http
    answer.update(status=status, body=body)
    assert not AgentLoop._is_tool_error(design_tools.design_save("t", "h", "s", 0))


def test_edits_as_json_text(http):
    calls, _ = http
    edits = [{"old": "a", "new": "b"}]
    assert "version 4" in design_tools.design_edit(json.dumps(edits), "s", 3)
    assert calls[0][3]["json"]["edits"] == edits
    assert design_tools.design_edit("[{", "s", 3).startswith("Error:")
    assert design_tools.design_edit(["a"], "s", 3).startswith("Error:")
    assert len(calls) == 1


def test_history(http):
    _, answer = http
    first = {**PAGE, "version": 1, "summary": "First", "reverted_from": None}
    answer["body"] = {"versions": [{**PAGE, "summary": "Restored version 1", "reverted_from": 1}, first]}
    out = design_tools.design_history().splitlines()
    assert out[0].startswith("Version 3 (current)") and "copy of version 1" in out[0]
    assert out[1].startswith("Version 1:")


def test_unreachable_server(http, monkeypatch):
    def down(*args, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(design_tools, "_request", down)
    assert design_tools.design_revert(1, 3).startswith("Error:")


def test_no_session(http, monkeypatch):
    calls, _ = http
    monkeypatch.setattr(design_tools, "get_request_session_id", lambda: None)
    assert design_tools.design_get().startswith("Error:")
    assert calls == []
