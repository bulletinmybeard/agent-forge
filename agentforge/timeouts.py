"""Wait limits from ``system_timeouts:`` in config.yaml, in whole seconds."""

from __future__ import annotations

from .config import get_config


def timeout_seconds(key: str, default: int) -> int:
    """``system_timeouts.<key>`` from the merged config. Missing, invalid or below 1 returns *default*."""
    try:
        n = int(get_config().get(f"system_timeouts.{key}"))
    except Exception:
        return default
    return n if n > 0 else default
