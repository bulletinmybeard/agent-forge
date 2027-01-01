"""Admin-only files that file tools and the shell must not change for regular users.

The admin (and a request with no caller, the local/LAN pass-through) may still
edit these through the normal confirm flow. Any other signed-in user is refused.

The file tools are checked on the resolved real path, so symlinks and ``..``
do not get around it. The shell check is best-effort: it reads the command for
paths and refuses a non-read-only command that names one. A shell is not a
sandbox (variables, ``eval``, encoded payloads), so the hard boundary is the
read-only container mounts in docker-compose.yml and an OS user without write
access on a native worker.
"""

from __future__ import annotations

import glob
import os
import re
import shlex
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]

# Relative entries resolve against the service root. A directory entry covers
# everything below it.
DEFAULT_PROTECTED = (
    "user_context.md",
    "config.yaml",
    "framework-config.yaml",
    "custom_agents.yaml",
    "custom_agents.local.yaml",
    "skills.yaml",
    "playbooks.yaml",
    "tool_routing.yaml",
    "tool_routing.local.yaml",
    "deploy.env",
    "deploy.local.env",
    ".env",
    "profiles",
    "plugins",
    "markdown/local",
    "secrets",
    "data/web_chat.db",
    "data/agentforge_chat.db",
    "data/job_store.db",
    "data/prompt_lab.db",
)

_CASEFOLD = sys.platform in ("darwin", "win32")
_GLOB_CHARS = frozenset("*?[")
_REDIRECT_TO_FILE = re.compile(r">+\s*(?!&|/dev/(?:null|stderr|stdout)\b)\S")
_REDIRECT_PREFIX = re.compile(r"^\d*[<>]+&?")
_DESTRUCTIVE_VERBS = frozenset({"rm", "mv", "rmdir", "unlink", "shred", "trash"})


def _key(path: Path) -> str:
    text = str(path)
    return text.casefold() if _CASEFOLD else text


def _resolve(value: str | Path, base: Path | None = None) -> Path:
    path = Path(os.path.expanduser(str(value)))
    if not path.is_absolute():
        path = (base or Path.cwd()) / path
    return path.resolve()


def _configured_extras() -> list[str]:
    """``security.protected_paths`` from the config, plus the user_context file."""
    extras: list[str] = []
    try:
        from agentforge.config import get_config

        value = get_config().get("security.protected_paths") or []
        if isinstance(value, (list, tuple)):
            extras.extend(str(v) for v in value if str(v).strip())
    except Exception:  # noqa: BLE001 — a config read error must not open the guard
        pass
    try:
        from app.config import settings

        setting = (getattr(settings, "user_context_file", "") or "").strip()
        if setting:
            extras.append(setting)
    except Exception:  # noqa: BLE001
        pass
    return extras


def protected_entries() -> list[Path]:
    entries: list[Path] = []
    for raw in (*DEFAULT_PROTECTED, *_configured_extras()):
        entries.append(_resolve(raw, _ROOT))
    return entries


def is_admin_caller() -> bool:
    """Admin, or no caller resolved (local/LAN pass-through)."""
    try:
        from web.server.identity import ADMIN_USER_ID, current_user_id
    except Exception:  # noqa: BLE001 — no web layer (CLI use)
        return True
    user_id = current_user_id()
    return user_id is None or user_id == ADMIN_USER_ID


def touches_protected(path: str | Path, *, destructive: bool = False, base: Path | None = None) -> bool:
    """True when ``path`` is a protected entry or inside one.

    ``destructive`` (delete, move away) also counts a directory that contains
    a protected entry, since removing it removes the entry.
    """
    target = _key(_resolve(path, base))
    for entry in protected_entries():
        entry_key = _key(entry)
        if target == entry_key or target.startswith(entry_key + os.sep):
            return True
        if destructive and entry_key.startswith(target.rstrip(os.sep) + os.sep):
            return True
    return False


def _denial(path: str | Path) -> str:
    return f"Error: {path} is an admin-only file. Regular users cannot change it. Ask the admin to make the change."


def write_denied(*paths: str | Path, destructive: bool = False) -> str | None:
    """Error text when a regular user tries to change a protected path, else None."""
    if is_admin_caller():
        return None
    for path in paths:
        if path and touches_protected(path, destructive=destructive):
            return _denial(path)
    return None


def _candidates(command: str) -> list[str]:
    """Words in a shell command that may be paths, including inside nested strings."""
    found: list[str] = []
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    for token in tokens:
        token = _REDIRECT_PREFIX.sub("", token)
        if not token:
            continue
        if any(ch.isspace() for ch in token) and token != command:
            found.extend(_candidates(token))
            continue
        found.append(token)
        found.extend(part for part in re.split(r"[<>]+", token) if part)
        if "=" in token:
            found.append(token.split("=", 1)[1])
    return found


def _cd_targets(command: str, cwd: Path | None) -> list[Path]:
    bases = [cwd or Path.cwd()]
    try:
        tokens = shlex.split(command, posix=True)
    except ValueError:
        tokens = command.split()
    for i, token in enumerate(tokens[:-1]):
        if token in ("cd", "pushd"):
            bases.append(_resolve(tokens[i + 1], cwd))
    return bases


def shell_denied(command: str, cwd: Path | None = None) -> str | None:
    """Error text when a regular user's non-read-only command names a protected path."""
    if is_admin_caller():
        return None
    from agentforge.tools.readonly_guard import is_read_only_safe

    # readonly_guard only sees a redirection written as its own word, so
    # `echo x>>file` looks read-only to it. Any `>` that is not to /dev/* or an fd counts here.
    writes_by_redirect = bool(_REDIRECT_TO_FILE.search(command))
    if not writes_by_redirect and is_read_only_safe("shell", {"command": command}):
        return None
    bases = _cd_targets(command, cwd)
    words = _candidates(command)
    destructive = bool(_DESTRUCTIVE_VERBS & set(words))
    for word in words:
        for base in bases:
            hits = [word]
            if _GLOB_CHARS & set(word):
                pattern = os.path.expanduser(word)
                if not os.path.isabs(pattern):
                    pattern = str(base / pattern)
                hits = glob.glob(pattern)
            for hit in hits:
                try:
                    if touches_protected(hit, destructive=destructive, base=base):
                        return _denial(word)
                except (OSError, RuntimeError, ValueError):
                    continue
    return None
