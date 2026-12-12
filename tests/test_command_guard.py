"""CommandGuard client cache follows the request effort."""

from dataclasses import dataclass
from unittest.mock import patch

from agentforge.config import get_request_effort, set_request_effort
from agentforge.tools.command_guard import CommandGuard


@dataclass
class _Profile:
    name: str
    model: str
    max_tokens: int = 2000
    temperature: float = 0.2


class _Cfg:
    def __init__(self) -> None:
        self._raw: dict = {}

    def get_profile(self, name: str) -> _Profile:
        assert name == "fast"
        return _Profile(name="fast", model=f"model-{get_request_effort()}")


class _Client:
    def __init__(self, *, profile: _Profile) -> None:
        self.profile = profile


def test_different_request_efforts_do_not_share_guard_client():
    try:
        with (
            patch("agentforge.tools.command_guard.get_config", return_value=_Cfg()),
            patch("agentforge.tools.command_guard.AIClient", _Client),
        ):
            guard = CommandGuard()
            set_request_effort("low")
            low = guard._get_client()
            same = guard._get_client()
            set_request_effort("high")
            high = guard._get_client()
        assert low is same
        assert low is not high
        assert low.profile.model == "model-low"
        assert high.profile.model == "model-high"
    finally:
        set_request_effort(None)
