"""Tells an address that the site or the user named from one that the model made up."""

from __future__ import annotations

import re
from collections.abc import Sequence
from urllib.parse import urlsplit

from .hosts import with_scheme

_END = r"[^\s\"'`<>()\[\]{}]"
_NAMED = re.compile(
    rf"(?:https?://)?(?:localhost|[\w-]+(?:\.[\w-]+)+)(?::\d+)?(?:/{_END}*)?|(?<![\w/:.])/{_END}+", re.IGNORECASE
)


def address(url: str) -> tuple[str, str]:
    """Host and path. The query does not count, nor do ``www.`` and a slash at the end."""
    try:
        parts = urlsplit(with_scheme(url))
        port = parts.port
    except ValueError:
        return "", ""
    host = (parts.hostname or "").removeprefix("www.")
    if port and (parts.scheme, port) not in (("http", 80), ("https", 443)):
        host = f"{host}:{port}"
    return host, parts.path.rstrip("/")


def named_addresses(text: str) -> list[str]:
    """Addresses and bare paths in what the user wrote."""
    found = (match.rstrip(".,;:!?*") for match in _NAMED.findall(text))
    return list(dict.fromkeys(item for item in found if item))


def is_named(wanted: tuple[str, str], named: Sequence[str]) -> bool:
    """A named path covers what lies below it. A host alone covers its first page only."""
    host, path = wanted
    for item in named:
        if item.startswith("/"):
            on, at = host, item.split("?")[0].split("#")[0].rstrip("/")
        else:
            on, at = address(item)
        if on == host and (path == at or (at and path.startswith(f"{at}/"))):
            return True
    return False
