"""Component drafts of a ``@design`` page: source the web UI compiles in the browser."""

from __future__ import annotations

import re

# The file behind Tinker Lab's /components page. It shows components and is not one.
SHOWCASE = "Sheet"

_DECLARED = re.compile(r"^\s*export\s+(?:async\s+)?(?:function|const|let|class)\s+([A-Z]\w*)", re.M)
_LISTED = re.compile(r"^\s*export\s*\{([^}]*)\}", re.M)


def draft_exports(components: dict) -> set[str]:
    """Names a page may use because a draft exports them."""
    names: set[str] = set()
    for name, draft in components.items():
        if name == SHOWCASE:
            continue
        source = draft["tsx"]
        names.update(_DECLARED.findall(source))
        for listed in _LISTED.findall(source):
            exported = (item.split()[-1] for item in listed.split(",") if item.strip())
            names.update(name for name in exported if name[:1].isupper())
    return names
