"""When a custom agent gets screenshots, and which page is rendered before the run."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import yaml

from agentforge.tools import design_tools
from web.server import ws_endpoint

URL = "https://example.com/"


@pytest.mark.parametrize("text", [f"see {URL}.", f"({URL})", f"`{URL}`", f"<{URL}>, please"])
def test_first_url_drops_punctuation(text):
    assert ws_endpoint._first_url(text) == URL


def test_first_url_takes_the_first_or_none():
    assert ws_endpoint._first_url(f"{URL} and https://other.example/") == URL
    assert ws_endpoint._first_url("build a form") is None


@pytest.mark.parametrize(("value", "expected"), [(3, 3), ("2", 2), (None, 0), (-1, 0), ("many", 0)])
def test_screenshot_limit(value, expected):
    assert ws_endpoint._screenshot_limit({"tool_screenshots": value}) == expected


def _preload(monkeypatch, *, limit=3, tools=("web_fetch_rendered",), query=f"rebuild {URL}", images=None, page=False):
    monkeypatch.setattr(design_tools, "has_design_page", lambda session_id: page)
    message = {"role": "user", "content": query}
    if images:
        message["images"] = images
    tool_list = None if tools is None else list(tools)
    return ws_endpoint._screenshot_preload_url({"tool_screenshots": limit}, tool_list, "s1", query, [message])


def test_preload_url_when_all_hold(monkeypatch):
    assert _preload(monkeypatch) == URL
    assert _preload(monkeypatch, tools=None) == URL


@pytest.mark.parametrize(
    "change",
    [{"limit": 0}, {"tools": ("design_get",)}, {"query": "a form"}, {"images": ["abc"]}, {"page": True}],
)
def test_no_preload(monkeypatch, change):
    assert _preload(monkeypatch, **change) is None


@pytest.mark.parametrize(("status", "has_page"), [(404, False), (200, True), (500, True)])
def test_has_design_page(monkeypatch, status, has_page):
    monkeypatch.setattr(design_tools, "_request", lambda *a, **kw: httpx.Response(status))
    assert design_tools.has_design_page("s1") is has_page


def test_has_design_page_when_the_server_is_down(monkeypatch):
    def refuse(*args, **kwargs):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(design_tools, "_request", refuse)
    assert design_tools.has_design_page("s1") is True


def test_loader_keeps_tool_screenshots(tmp_path, monkeypatch):
    path = tmp_path / "agents.yaml"
    path.write_text(yaml.safe_dump({"agents": {"design": {"aliases": ["@design"], "tool_screenshots": 3}}}))
    monkeypatch.setattr("agentforge.config._config_with_example_fallback", lambda _path: path)
    runtime: Any = SimpleNamespace(custom_agents={}, _raw_config={})
    ws_endpoint.SearchRuntime._load_custom_agents(runtime)
    assert runtime.custom_agents["@design"]["tool_screenshots"] == 3
