"""Per-tool-result size caps from ``tool_output:`` in framework-config.yaml.

A positive integer is a cap in characters. ``0``, a negative value or null means
no cap: the full result goes back to the model. A missing key uses the fallback
the caller passes.
"""

from __future__ import annotations

from typing import Any

from .config import get_config

# Used only when framework-config.yaml has no ``tool_output.default``.
BUILTIN_DEFAULT = 64_000


def _parse(value: object) -> int | None:
    """Return the cap (0 = unlimited), or None when *value* is missing or invalid."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        n = int(str(value).strip())
    except ValueError:
        return None
    return n if n > 0 else 0


def tool_output_cap(key: str, fallback: int | None = None) -> int:
    """``tool_output.<key>``, else ``tool_output.default``, else *fallback*, else the builtin.

    Returns 0 for "no cap".
    """
    try:
        cfg = get_config()
        for path in (f"tool_output.{key}", "tool_output.default"):
            parsed = _parse(cfg.get(path))
            if parsed is not None:
                return parsed
    except Exception:
        pass
    parsed = _parse(fallback)
    return parsed if parsed is not None else BUILTIN_DEFAULT


def configured_tool_output(raw: dict[str, Any], key: str, fallback: int | None = None) -> int:
    """Per-entry ``max_tool_output`` (custom agents), else :func:`tool_output_cap`."""
    if "max_tool_output" in raw:
        parsed = _parse(raw.get("max_tool_output"))
        if parsed is not None:
            return parsed
    return tool_output_cap(key, fallback)
