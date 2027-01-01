from pathlib import Path

import pytest

from agentforge.config import DEFAULT_EFFORT, ConfigManager, load_merged_yaml

_PROFILES = """\
profiles:
  ollama-low:
    abstract: true
    provider: ollama
    model: low-model
  ollama-med:
    abstract: true
    provider: ollama
    model: med-model
  ollama-high:
    abstract: true
    provider: ollama
    model: high-model
"""

_OVERRIDE = """\
provider_override_map:
  coder: ollama-med
  agent-light: ollama-med
"""

_MAPS = """\
effort_maps:
  low:
    coder: ollama-low
    agent-light: ollama-low
  high:
    coder: ollama-high
    agent-light: ollama-high
"""

_EFFORTS = """\
efforts:
  - low
  - medium
  - high
"""

_MEDIUM_MAP = {"coder": "ollama-med", "agent-light": "ollama-med"}
_LOW_MAP = {"coder": "ollama-low", "agent-light": "ollama-low"}
_HIGH_MAP = {"coder": "ollama-high", "agent-light": "ollama-high"}


def _layout(tmp: Path, ollama: str, extra: dict[str, str] | None = None) -> None:
    (tmp / "framework-config.yaml").write_text(
        "ai:\n  model: test\n  profiles:\n    coder: { abstract: true }\n    agent-light: { abstract: true }\n",
        encoding="utf-8",
    )
    (tmp / "config.yaml").write_text("{}\n", encoding="utf-8")
    providers = tmp / "profiles" / "providers"
    providers.mkdir(parents=True)
    (providers / "ollama.yaml").write_text(ollama, encoding="utf-8")
    for name, body in (extra or {}).items():
        (providers / name).write_text(body, encoding="utf-8")


def _load(tmp: Path) -> ConfigManager:
    load_merged_yaml(tmp / "config.yaml")
    return ConfigManager(tmp / "config.yaml")


def test_three_levels_resolve_medium_from_provider_map(tmp_path: Path):
    _layout(tmp_path, _PROFILES + _OVERRIDE + _EFFORTS + _MAPS)
    raw = load_merged_yaml(tmp_path / "config.yaml")
    assert raw["ai"]["_effort_order"] == ["low", "medium", "high"]
    assert raw["ai"]["_effort_maps"] == {"low": _LOW_MAP, "high": _HIGH_MAP}

    cfg = ConfigManager(tmp_path / "config.yaml")
    levels = cfg.effort_levels()
    assert levels["default"] == "medium"
    assert DEFAULT_EFFORT == "medium"
    assert [level["name"] for level in levels["levels"]] == ["low", "medium", "high"]
    by_name = {level["name"]: level["map"] for level in levels["levels"]}
    assert by_name["medium"] == _MEDIUM_MAP
    assert by_name["low"] == _LOW_MAP
    assert by_name["high"] == _HIGH_MAP
    assert cfg._effort_order == ("low", "medium", "high")
    assert cfg._effort_maps == {"low": _LOW_MAP, "high": _HIGH_MAP}
    assert cfg.normalize_effort(" High ") == "high"
    assert cfg.normalize_effort(None) is None
    assert cfg.normalize_effort("  ") is None
    with pytest.raises(ValueError, match="Allowed: low, medium, high"):
        cfg.normalize_effort("nope")

    low_map = by_name["low"]
    low_map["coder"] = "mutated"
    again = {level["name"]: level["map"] for level in cfg.effort_levels()["levels"]}
    assert again["low"]["coder"] == "ollama-low"


def test_missing_efforts_is_medium_only(tmp_path: Path):
    _layout(tmp_path, _PROFILES + _OVERRIDE)
    cfg = _load(tmp_path)
    assert cfg.effort_levels() == {
        "default": "medium",
        "levels": [{"name": "medium", "map": _MEDIUM_MAP}],
    }
    assert cfg._effort_order == ("medium",)
    assert cfg._effort_maps == {}


def test_high_map_missing_key(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + _EFFORTS
        + """\
effort_maps:
  low:
    coder: ollama-low
    agent-light: ollama-low
  high:
    coder: ollama-high
"""
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match=r"effort_maps\.high keys must equal"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_high_map_names_unknown_profile(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + _EFFORTS
        + """\
effort_maps:
  low:
    coder: ollama-low
    agent-light: ollama-low
  high:
    coder: coder
    agent-light: ollama-high
"""
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match="unknown profile 'coder'"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_effort_maps_rejects_medium(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + _EFFORTS
        + """\
effort_maps:
  low:
    coder: ollama-low
    agent-light: ollama-low
  medium:
    coder: ollama-med
    agent-light: ollama-med
  high:
    coder: ollama-high
    agent-light: ollama-high
"""
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match="must not contain 'medium'"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_efforts_rejects_repeat(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + """\
efforts:
  - low
  - low
  - medium
  - high
"""
        + _MAPS
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match="repeats 'low'"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_efforts_requires_medium(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + """\
efforts:
  - low
  - high
"""
        + _MAPS
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match="must include 'medium'"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_high_map_rejects_extra_key(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + _EFFORTS
        + """\
effort_maps:
  low:
    coder: ollama-low
    agent-light: ollama-low
  high:
    coder: ollama-high
    agent-light: ollama-high
    visual: ollama-low
"""
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match=r"Extra: \['visual'\]"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_effort_maps_requires_every_non_medium_name(tmp_path: Path):
    ollama = (
        _PROFILES
        + _OVERRIDE
        + """\
efforts:
  - low
  - medium
  - high
  - max
"""
        + _MAPS
    )
    _layout(tmp_path, ollama)
    with pytest.raises(ValueError, match=r"Missing: \['max'\]"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_bedrock_rejects_efforts(tmp_path: Path):
    _layout(
        tmp_path,
        _PROFILES + _OVERRIDE,
        extra={"bedrock.yaml": "efforts:\n  - medium\n"},
    )
    with pytest.raises(ValueError, match=r"bedrock\.yaml: unknown top-level key\(s\) \['efforts'\]"):
        load_merged_yaml(tmp_path / "config.yaml")


_CODEX_PROFILES = """\
profiles:
  codex-low:
    abstract: true
    provider: codex
    model: gpt-6-sol
  codex-med:
    abstract: true
    provider: codex
    model: gpt-6-sol
  codex-high:
    abstract: true
    provider: codex
    model: gpt-6-sol
"""

_CODEX_OVERRIDE = "provider_override_map:\n  coder: codex-med\n  agent-light: codex-med\n"
_CODEX_MAPS = """\
effort_maps:
  low:
    coder: codex-low
    agent-light: codex-low
  high:
    coder: codex-high
    agent-light: codex-high
"""


def test_codex_efforts_resolve_like_ollama(tmp_path: Path):
    _layout(
        tmp_path,
        _PROFILES + _OVERRIDE + _EFFORTS + _MAPS,
        {"codex.yaml": _CODEX_PROFILES + _CODEX_OVERRIDE + _EFFORTS + _CODEX_MAPS},
    )
    cfg = _load(tmp_path)
    assert cfg._compute_active_map("codex") == {"coder": "codex-med", "agent-light": "codex-med"}
    assert cfg._compute_active_map("codex", "low")["coder"] == "codex-low"
    assert cfg._compute_active_map("codex", "high")["agent-light"] == "codex-high"
    # Ollama maps are untouched by Codex's levels.
    assert cfg._compute_active_map("ollama", "low") == _LOW_MAP
    by_name = {lv["name"]: lv["map"] for lv in cfg.effort_levels("codex")["levels"]}
    assert by_name["medium"]["coder"] == "codex-med" and by_name["low"]["coder"] == "codex-low"


def test_codex_medium_block_is_rejected_like_ollama(tmp_path: Path):
    bad = _CODEX_MAPS + "  medium:\n    coder: codex-med\n    agent-light: codex-med\n"
    _layout(tmp_path, _PROFILES + _OVERRIDE, {"codex.yaml": _CODEX_PROFILES + _CODEX_OVERRIDE + _EFFORTS + bad})
    with pytest.raises(ValueError, match="must not contain 'medium'"):
        load_merged_yaml(tmp_path / "config.yaml")


def test_codex_efforts_must_match_ollama_order(tmp_path: Path):
    other = "efforts:\n  - medium\n  - high\n"
    maps = "effort_maps:\n  high:\n    coder: codex-high\n    agent-light: codex-high\n"
    _layout(
        tmp_path,
        _PROFILES + _OVERRIDE + _EFFORTS + _MAPS,
        {"codex.yaml": _CODEX_PROFILES + _CODEX_OVERRIDE + other + maps},
    )
    with pytest.raises(ValueError, match="must match"):
        load_merged_yaml(tmp_path / "config.yaml")
