from pathlib import Path

import pytest
import yaml

from agentforge.config import get_config, reset_config

_ROOT = Path(__file__).resolve().parents[1]
_OLLAMA = _ROOT / "profiles" / "providers" / "ollama.yaml"

# Spec maps from .claude/2026-12-10-effort-levels-design.md ("Levels").
# medium is the live provider_override_map and has no effort_maps entry.
_LOW = {
    "light": "ollama-glm-5-3-flash",
    "general": "ollama-glm-5-3-flash",
    "heavy": "ollama-glm-5-3-flash",
    "visual": "ollama-gemma4",
    "visual-light": "ollama-gemma4",
    "embed": "ollama-embed",
    "agent-light": "ollama-minimax-m3-1-flash",
    "coder-light": "ollama-glm-5-3-flash",
    "coder": "ollama-glm-5-3-flash",
    "coder-heavy": "ollama-inkling-2-small",
    "worker-light": "ollama-glm-5-3-flash",
    "worker": "ollama-glm-5-3-flash",
    "worker-heavy": "ollama-glm-5-3-flash",
    "reasoner": "ollama-deepseek-v4-1-flash-1214",
    "reasoner-heavy": "ollama-glm-5-3-flash",
}
_HIGH = {
    "light": "ollama-glm-5-3-flash",
    "general": "ollama-hy4",
    "heavy": "ollama-glm-5-4",
    "visual": "ollama-gemma4",
    "visual-light": "ollama-gemma4",
    "embed": "ollama-embed",
    "agent-light": "ollama-minimax-m3-1-flash",
    "coder-light": "ollama-glm-5-3-flash",
    "coder": "ollama-ergo",
    "coder-heavy": "ollama-kimi-k3-1-pro",
    "worker-light": "ollama-glm-5-3-flash",
    "worker": "ollama-hy4",
    "worker-heavy": "ollama-glm-5-4",
    "reasoner": "ollama-glm-5-4",
    "reasoner-heavy": "ollama-kimi-k3-1-pro",
}


def test_live_ollama_effort_maps():
    if not _OLLAMA.is_file():
        pytest.skip("local ollama.yaml is gitignored — not on CI")
    reset_config()
    try:
        cfg = get_config(_ROOT / "config.yaml")
        levels = cfg.effort_levels()
        assert levels["default"] == "medium"
        assert [level["name"] for level in levels["levels"]] == ["low", "medium", "high"]
        by_name = {level["name"]: level["map"] for level in levels["levels"]}
        raw = yaml.safe_load(_OLLAMA.read_text(encoding="utf-8"))
        file_map = raw["provider_override_map"]
        assert by_name["medium"] == file_map
        assert "medium" not in (raw.get("effort_maps") or {})
        assert by_name["low"] == _LOW
        assert by_name["high"] == _HIGH
        assert set(_LOW) == set(file_map)
        assert set(_HIGH) == set(file_map)
    finally:
        reset_config()
