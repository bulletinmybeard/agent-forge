"""Size and count limits from ``limits:`` in framework-config.yaml.

``0``, a negative value or null means no limit. A missing key uses the
default the caller passes. Callers get a very large int for "no limit", so
plain comparisons and arithmetic keep working.
"""

from __future__ import annotations

from .config import get_config

NO_LIMIT = 10**9


def limit(key: str, default: int) -> int:
    """``limits.<key>`` from the merged config, else *default*. No limit returns NO_LIMIT."""
    try:
        raw = get_config().get(f"limits.{key}")
    except Exception:
        raw = None
    if raw is None or isinstance(raw, bool):
        return default if default > 0 else NO_LIMIT
    try:
        n = int(str(raw).strip())
    except ValueError:
        return default if default > 0 else NO_LIMIT
    return n if n > 0 else NO_LIMIT
