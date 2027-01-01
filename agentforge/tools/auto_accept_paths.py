"""Folders where ``write_file`` / ``append_file`` skip the confirm prompt.

Read from ``file_write.auto_accept_paths`` in framework-config.yaml. A missing
key means ``/tmp`` only; an empty list turns the shortcut off. The diff card is
still shown, so every write stays on record.

Paths are compared after ``realpath``: ``..`` segments and symlinks that point
out of a listed folder do not count as inside it. ``/`` is never accepted as a
root. The admin-file guard in the file tools still applies.
"""

from __future__ import annotations

import os
from pathlib import Path

from agentforge.config import get_config

DEFAULT_AUTO_ACCEPT_PATHS = ("/tmp",)


def configured_roots() -> list[str]:
    """Listed folders, or the default when the key is missing."""
    try:
        value = get_config().get("file_write.auto_accept_paths")
    except Exception:
        value = None
    if value is None:
        return list(DEFAULT_AUTO_ACCEPT_PATHS)
    if isinstance(value, str):
        value = [value]
    return [str(v).strip() for v in value if str(v).strip()]


def _real(path: str) -> Path:
    return Path(os.path.realpath(Path(path).expanduser()))


def auto_accepts_write(path: str, roots: list[str] | None = None) -> bool:
    """True when *path* resolves to a file strictly inside one of the roots."""
    if not path:
        return False
    target = _real(path)
    for root in configured_roots() if roots is None else roots:
        resolved = _real(root)
        if resolved == Path(resolved.anchor):
            continue  # "/" would accept every write
        if target != resolved and target.is_relative_to(resolved):
            return True
    return False
