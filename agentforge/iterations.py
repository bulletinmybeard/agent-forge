"""Round caps from ``iterations:`` in framework-config.yaml.

A positive integer is a cap. ``0``, a negative value, null, or a missing
key means no cap. The loop still stops on a final answer, cancel, or a
stuck-loop guard.
"""

from __future__ import annotations

from typing import Any

from .config import get_config


class UnsetCap:
    """The caller did not pass a round cap."""


UNSET_CAP = UnsetCap()


def parse_iteration_cap(value: object) -> int | None:
    """Return a positive cap, or None when *value* means no cap."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            value = int(text)
        except ValueError:
            return None
    if isinstance(value, int):
        return value if value > 0 else None
    return None


def iteration_cap(key: str) -> int | None:
    """``iterations.<key>`` from the merged config. Missing or invalid is no cap."""
    try:
        raw = get_config().get(f"iterations.{key}")
    except Exception:
        return None
    return parse_iteration_cap(raw)


def configured_cap(raw: dict[str, Any], fallback_key: str) -> int | None:
    """Per-entry ``max_iterations``, else ``iterations.<fallback_key>``."""
    if "max_iterations" not in raw:
        return iteration_cap(fallback_key)
    return parse_iteration_cap(raw.get("max_iterations"))
