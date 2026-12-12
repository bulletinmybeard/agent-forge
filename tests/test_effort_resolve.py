from pathlib import Path

import pytest

from agentforge.config import (
    ConfigManager,
    get_request_effort,
    pack_effort_override,
    set_request_effort,
    set_request_provider_override,
    set_request_role_override_map,
    unpack_effort_override,
)

_OLLAMA = """\
profiles:
  ollama-glm-5-3-flash:
    provider: ollama
    model: glm-5.3-flash
  ollama-inkling-2-small:
    provider: ollama
    model: inkling-2-small
  ollama-ergo:
    provider: ollama
    model: ergo
  ollama-deepseek:
    provider: ollama
    model: deepseek-v4.1-flash
provider_override_map:
  coder: ollama-inkling-2-small
  agent-light: ollama-glm-5-3-flash
efforts:
  - low
  - medium
  - high
effort_maps:
  low:
    coder: ollama-glm-5-3-flash
    agent-light: ollama-glm-5-3-flash
  high:
    coder: ollama-ergo
    agent-light: ollama-glm-5-3-flash
"""

_INKLING = "inkling-2-small"
_GLM = "glm-5.3-flash"
_ERGO = "ergo"
_DEEPSEEK = "deepseek-v4.1-flash"


def _layout(tmp: Path) -> None:
    (tmp / "framework-config.yaml").write_text(
        "ai:\n  model: test\n  profiles:\n    coder: { abstract: true }\n    agent-light: { abstract: true }\n",
        encoding="utf-8",
    )
    (tmp / "config.yaml").write_text("{}\n", encoding="utf-8")
    providers = tmp / "profiles" / "providers"
    providers.mkdir(parents=True)
    (providers / "ollama.yaml").write_text(_OLLAMA, encoding="utf-8")


def test_request_effort_resolves_profiles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("AGENTFORGE_PROVIDER", raising=False)
    _layout(tmp_path)
    cfg = ConfigManager(tmp_path / "config.yaml")
    try:
        assert cfg.get_profile("coder").model == _INKLING
        set_request_effort("medium")
        assert cfg.get_profile("coder").model == _INKLING

        set_request_effort("low")
        assert cfg.get_profile("coder").model == _GLM
        set_request_effort("high")
        assert cfg.get_profile("coder").model == _ERGO
        set_request_effort("  HIGH ")
        assert get_request_effort() == "high"
        assert cfg.get_profile("coder").model == _ERGO

        set_request_effort(None)
        assert get_request_effort() is None
        set_request_effort("   ")
        assert get_request_effort() is None
        assert cfg.get_profile("coder").model == _INKLING

        set_request_role_override_map({"agent-light": "ollama-deepseek"})
        set_request_effort("high")
        assert cfg.get_profile("agent-light").model == _DEEPSEEK
        set_request_role_override_map(None)

        set_request_provider_override("bedrock")
        set_request_effort("high")
        assert cfg.get_profile("coder").model == _INKLING
        set_request_provider_override(None)

        set_request_effort("low")
        assert cfg.get_profile("ollama-ergo").model == _ERGO
        set_request_effort("high")
        assert cfg.get_profile("ollama-ergo").model == _ERGO

        packed: dict = {}
        pack_effort_override(packed, "high")
        assert packed == {"_effort": "high"}
        empty: dict = {}
        pack_effort_override(empty, None)
        assert empty == {}
        pack_effort_override(empty, "  ")
        assert empty == {}
        carried = {"_effort": "high"}
        pack_effort_override(carried, None)
        assert "_effort" not in carried
        blank = {"_effort": "high", "keep": 1}
        pack_effort_override(blank, "  ")
        assert blank == {"keep": 1}

        overrides = {"_effort": "low", "keep": 1}
        unpack_effort_override(overrides)
        assert overrides == {"keep": 1}
        assert get_request_effort() == "low"

        bad = {"_effort": 3, "keep": 1}
        unpack_effort_override(bad)
        assert bad == {"keep": 1}
        assert get_request_effort() is None
        unpack_effort_override(None)
        assert get_request_effort() is None

        set_request_effort("nope")
        # Unknown names resolve as medium. The warning is not asserted here:
        # app startup in other tests reconfigures logging and drops it.
        assert cfg.get_profile("coder").model == _INKLING
    finally:
        set_request_effort(None)
        set_request_role_override_map(None)
        set_request_provider_override(None)
