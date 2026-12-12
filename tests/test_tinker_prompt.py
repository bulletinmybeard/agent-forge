"""The visual-block contract is appended after format, braces and all."""

from pathlib import Path

import agentforge
from web.server.ws_endpoint import _with_tinker


def test_with_tinker_appends_the_contract():
    out = _with_tinker("Hello {name}")
    assert out.startswith("Hello {name}\n")
    assert "```tinker" not in out
    assert "# Visual blocks" in out
    assert "Do not split one list" in out
    assert '{"component":"<Name>","props":{...}}' in out
    assert "SimpleTable" in out
    assert "Button" not in out


def test_disabled_skips_the_contract(monkeypatch):
    from app.config import settings
    from app.services.response_refiner import _with_tinker as refiner_with_tinker

    monkeypatch.setattr(settings.tinker, "enabled", False)
    assert _with_tinker("Hello {name}") == "Hello {name}"
    assert refiner_with_tinker("Hello {name}") == "Hello {name}"
    monkeypatch.setattr(settings.tinker, "enabled", True)
    assert "SimpleTable" in _with_tinker("Hello")


def test_agent_template_still_formats():
    path = Path(agentforge.__file__).resolve().parent / "prompts" / "agent.md"
    rendered = path.read_text(encoding="utf-8").format(sys_ctx_summary="ctx", tool_hints="hints")
    assert "ctx" in rendered
    assert "visual blocks section" in rendered


def test_clients_that_cannot_render_get_no_contract():
    from agentforge.config import set_request_tinker, tinker_for_source
    from app.services.response_refiner import _with_tinker as refiner_with_tinker

    assert tinker_for_source("web") and tinker_for_source(None)
    assert not tinker_for_source("cli")
    set_request_tinker(False)
    try:
        assert _with_tinker("Hello") == "Hello"
        assert refiner_with_tinker("Hello") == "Hello"
    finally:
        set_request_tinker(True)
    assert "SimpleTable" in _with_tinker("Hello")
