"""Query overrides carry the session effort onto the row."""

from web.server.ws_endpoint import take_query_effort


def test_take_query_effort_absent():
    overrides = {"source": "cli"}
    assert take_query_effort(overrides) == (False, None, None)
    assert overrides == {"source": "cli"}
    assert take_query_effort(None) == (False, None, None)


def test_take_query_effort_pops_known_and_blank(monkeypatch):
    from agentforge.config import get_config

    cfg = get_config()
    monkeypatch.setattr(
        cfg, "normalize_effort", lambda value: None if not (value or "").strip() else value.strip().lower()
    )
    overrides = {"effort": "  High ", "source": "web"}
    assert take_query_effort(overrides) == (True, "high", None)
    assert "effort" not in overrides

    overrides = {"effort": ""}
    assert take_query_effort(overrides) == (True, None, None)


def test_take_query_effort_unknown(monkeypatch):
    from agentforge.config import get_config

    cfg = get_config()

    def _reject(value):
        raise ValueError(f"unknown effort {value!r}. Allowed: low, medium, high")

    monkeypatch.setattr(cfg, "normalize_effort", _reject)
    overrides = {"effort": "nope"}
    present, value, error = take_query_effort(overrides)
    assert present is True
    assert value is None
    assert error and "nope" in error
    assert overrides == {}
