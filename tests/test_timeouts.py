"""``system_timeouts:`` values from YAML, with the built-in default as fallback."""

from __future__ import annotations

import pytest

from agentforge import timeouts


@pytest.mark.parametrize(("raw", "expected"), [(45, 45), ("45", 45), (None, 600), (0, 600), (-1, 600), ("x", 600)])
def test_timeout_seconds(monkeypatch, raw, expected):
    monkeypatch.setattr(timeouts, "get_config", lambda: {"system_timeouts.model_call_seconds": raw})

    assert timeouts.timeout_seconds("model_call_seconds", 600) == expected
