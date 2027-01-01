"""The @design agent entry, its prompt, and how the catalogue reaches it."""

from __future__ import annotations

import fnmatch
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from agentforge.design.page_check import check_page
from tests.test_design_page_check import CAT
from web.server import ws_endpoint
from web.server.design import service
from web.server.design.database import DesignDatabase

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ["design_get", "design_save", "design_edit", "design_component_save", "design_history", "design_revert"]


def _agent() -> dict:
    return yaml.safe_load((ROOT / "custom_agents.example.yaml").read_text())["agents"]["design"]


def _prompt() -> str:
    return (ROOT / _agent()["system_prompt"]).read_text()


def test_agent_entry():
    agent = _agent()
    assert agent["aliases"] == ["@design"]
    assert agent["profile"] == "coder-heavy"
    assert agent["max_tool_output"] == 0
    assert agent["tools"] == [
        *TOOLS,
        "web_fetch_rendered",
        "lab_list",
        "lab_read",
        "lab_import",
        "lab_check",
        "lab_apply",
    ]
    assert agent["tool_screenshots"] == 3
    assert "auto_route" not in agent


def test_loader_keeps_max_tool_output(monkeypatch):
    monkeypatch.setattr(
        "agentforge.config._config_with_example_fallback", lambda path: ROOT / "custom_agents.example.yaml"
    )
    runtime: Any = SimpleNamespace(custom_agents={}, _raw_config={})
    ws_endpoint.SearchRuntime._load_custom_agents(runtime)
    assert runtime.custom_agents["@design"]["max_tool_output"] == 0
    assert "max_tool_output" not in runtime.custom_agents["@trip"]


def test_tools_route_remote():
    rules = yaml.safe_load((ROOT / "tool_routing.yaml").read_text())["rules"]
    for name in TOOLS:
        first = next(rule for rule in rules if any(fnmatch.fnmatch(name, pattern) for pattern in rule["tools"]))
        assert first["role"] == "remote"


def test_prompt_file():
    assert _prompt().count("{{design_catalogue}}") == 1


def test_prompt_example_passes_the_check():
    example = re.search(r"```html\n(.*?)```", _prompt(), re.S)
    catalogue = {
        "TextArea": {
            "use": "",
            "example": {},
            "props": {"name": {"type": "string"}, "label": {"type": "string"}, "tall": {"type": "boolean"}},
        },
        "Button": {
            "use": "",
            "example": {},
            "props": {key: {"type": "string"} for key in ("type", "label", "variant")},
        },
    }
    assert example
    assert check_page(example.group(1), catalogue) == []


def test_catalogue_is_filled():
    overrides = {"_design_catalogue": CAT, "model": "m"}
    out = ws_endpoint._fill_design_catalogue("Use:\n{{design_catalogue}}\nEnd {x}", overrides)
    assert "### Button" in out and "{{" not in out and out.endswith("End {x}")
    assert overrides == {"model": "m"}


def test_catalogue_missing():
    assert "web UI" in ws_endpoint._fill_design_catalogue("{{design_catalogue}}", None)
    assert ws_endpoint._fill_design_catalogue("plain", None) == "plain"


@pytest.fixture
def store(tmp_path, monkeypatch):
    db = DesignDatabase(tmp_path / "chat.db")
    db.create_tables()
    monkeypatch.setattr(service, "_db", db)
    return db


@pytest.mark.parametrize("mode", ["chat", "agent", "custom:trip"])
def test_catalogue_never_reaches_other_modes(store, mode):
    overrides = {"design_catalogue": CAT, "_design_catalogue": CAT, "source": "webui"}
    ws_endpoint._hand_over_design_catalogue(mode, "s1", overrides)
    assert overrides == {"source": "webui"}
    assert store.get_catalogue("s1") is None


def test_catalogue_is_stored_and_reused(store):
    overrides = {"design_catalogue": CAT}
    ws_endpoint._hand_over_design_catalogue("custom:design", "s1", overrides)
    assert overrides == {"_design_catalogue": store.get_catalogue("s1")}
    later: dict = {}
    ws_endpoint._hand_over_design_catalogue("custom:design", "s1", later)
    assert later["_design_catalogue"] == overrides["_design_catalogue"]


def test_prompt_explains_declared_themes():
    assert "data-page-theme" in _prompt()
