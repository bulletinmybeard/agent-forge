"""The web runtime loads framework-config.yaml only, so the classifier keys must live there."""

from pathlib import Path

from agentforge.config import load_merged_yaml

ROOT = Path(__file__).resolve().parents[1]


def test_example_framework_config_carries_classifier_keys():
    raw = load_merged_yaml(ROOT / "framework-config.example.yaml")
    classifier = raw["routing"]["classifier"]
    assert classifier["escalation_threshold"] == "high"
    assert classifier["pass_hint"] is False
    assert classifier["profile"]


def test_routing_prompt_keeps_answered_from_conversation_rule():
    text = (ROOT / "agentforge" / "prompts" / "routing.md").read_text()
    assert "already answer is chat" in text


def test_routing_prompt_treats_pasted_report_with_followups_as_chat():
    text = (ROOT / "agentforge" / "prompts" / "routing.md").read_text()
    assert "I have follow-up questions" in text
