"""Rules for changing a design: check the page, then store a new version."""

from __future__ import annotations

import logging
import re

from agentforge.design.catalogue import parse_catalogue
from agentforge.design.drafts import SHOWCASE, draft_exports
from agentforge.design.page_check import check_page

from .database import DesignDatabase, StaleVersionError

logger = logging.getLogger(__name__)

TITLE_MAX_CHARS = 120
SUMMARY_MAX_CHARS = 300
MAX_DRAFT_BYTES = 204_800

_DRAFT_NAME = re.compile(r"[a-z][a-z0-9-]{0,63}")

_db: DesignDatabase | None = None


class PageRejectedError(Exception):
    """The change is not allowed. ``errors`` are sentences for the model."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


def init(db: DesignDatabase) -> None:
    global _db
    _db = db


def database() -> DesignDatabase:
    if _db is None:
        raise RuntimeError("design database not initialised")
    return _db


def store_catalogue(session_id: str, raw: object) -> dict | None:
    """Keep the catalogue a prompt came with. Without a valid one, the stored one stays in use."""
    if raw is not None:
        try:
            catalogue = parse_catalogue(raw)
        except ValueError as exc:
            logger.warning("design catalogue for %s ignored: %s", session_id, exc)
        else:
            database().set_catalogue(session_id, catalogue)
            return catalogue
    return database().get_catalogue(session_id)


# Drafts can be saved before there is a page.
_NO_PAGE = "<p>No page yet.</p>"


def _current_version(session_id: str) -> int:
    page = database().get(session_id)
    return page["version"] if page else 0


def _add(
    session_id: str, title: str, html: str, summary: str, base_version: int, components: dict, amend: bool = False
) -> dict:
    """The next version. ``amend`` changes the current one, as does anything saved over the placeholder page."""
    current = database().get(session_id)
    placeholder = current is not None and current["html"] == _NO_PAGE
    write = database().replace_current if current and (amend or placeholder) else database().add_version
    return write(
        session_id,
        title=title.strip()[:TITLE_MAX_CHARS] or "Untitled",
        html=html,
        # A change that is not one of its own keeps the summary of the version it lands in.
        summary=None if amend else summary.strip()[:SUMMARY_MAX_CHARS],
        base_version=base_version,
        components=components,
    )


_PARTS = ("tsx", "css", "test")


def _check_drafts(components: dict) -> None:
    for name in components:
        # "index" is the barrel file, which lists the others.
        if name != SHOWCASE and (name == "index" or not _DRAFT_NAME.fullmatch(name)):
            raise PageRejectedError([f'"{name}" is not a component file name. Use small letters, digits and "-".'])
    size = sum(len(draft.get(key, "").encode()) for draft in components.values() for key in _PARTS)
    if size > MAX_DRAFT_BYTES:
        raise PageRejectedError(["The drafts are over the 200 KB limit."])


def _store(session_id: str, title: str, html: str, summary: str, base_version: int, components: dict) -> dict:
    catalogue = database().get_catalogue(session_id)
    if catalogue is None:
        raise PageRejectedError(["No component list for this chat. The user has to send the prompt from the web UI."])
    errors = check_page(html, catalogue, draft_exports(components))
    if errors:
        raise PageRejectedError(errors)
    return _add(session_id, title, html, summary, base_version, components)


def save(session_id: str, *, title: str, html: str, summary: str, base_version: int) -> dict:
    page = database().get(session_id)
    current = page["version"] if page else 0
    if base_version != current:
        raise StaleVersionError(current)
    return _store(session_id, title, html, summary, base_version, page["components"] if page else {})


def save_component(
    session_id: str,
    *,
    name: str,
    tsx: str,
    css: str,
    summary: str,
    base_version: int | None,
    sha: dict | None = None,
    test: str | None = None,
    amend: bool = False,
) -> dict:
    """Store a component draft. ``base_version=None`` means the current version, for the file tools."""
    page = database().get(session_id)
    current = page["version"] if page else 0
    if base_version is not None and base_version != current:
        raise StaleVersionError(current)
    drafts = dict(page["components"]) if page else {}
    # Without a new hash the draft keeps the one of the file it was imported from.
    sha = sha or drafts.get(name, {}).get("sha") or {"tsx": None, "css": None}
    if test is None:
        test = drafts.get(name, {}).get("test", "")
    drafts[name] = {"tsx": tsx, "css": css, "test": test, "sha": sha}
    _check_drafts(drafts)
    title, html = (page["title"], page["html"]) if page else ("Components", _NO_PAGE)
    return _add(session_id, title, html, summary, current, drafts, amend=amend and page is not None)


def _replace(text: str, old: str, new: str, number: int, where: str) -> str:
    count = text.count(old) if old else 0
    if count == 0:
        raise PageRejectedError([f"Edit {number}: the old text is not in {where}. Copy it from design_get."])
    if count > 1:
        raise PageRejectedError([f"Edit {number}: the old text occurs {count} times. Include more around it."])
    return text.replace(old, new)


def edit(session_id: str, *, edits: list[tuple[str, str, str | None]], summary: str, base_version: int) -> dict:
    """Apply exact replacements in order. One that fails leaves page and drafts as they were.

    An edit is ``(old, new, draft)``: ``draft`` names a component draft, ``None`` means the page.
    """
    page = database().get(session_id)
    if page is None:
        raise LookupError("no page yet")
    if base_version != page["version"]:
        raise StaleVersionError(page["version"])
    if not edits:
        raise PageRejectedError(["No edits given."])
    html = page["html"]
    drafts = {name: dict(draft) for name, draft in page["components"].items()}
    for number, (old, new, name) in enumerate(edits, start=1):
        if name is None:
            html = _replace(html, old, new, number, "the page")
            continue
        if name not in drafts:
            raise PageRejectedError([f'Edit {number}: there is no draft "{name}".'])
        key = next((part for part in _PARTS if old and old in drafts[name].get(part, "")), "tsx")
        drafts[name][key] = _replace(drafts[name][key], old, new, number, f'the draft "{name}"')
    _check_drafts(drafts)
    if html == page["html"]:
        # The page passed before. Changing only a draft does not need the component list.
        return _add(session_id, page["title"], html, summary, base_version, drafts)
    return _store(session_id, page["title"], html, summary, base_version, drafts)


def _with_current_hashes(old: dict, current: dict) -> dict:
    """The hashes say what the files hold now, which going back in the design does not change."""
    return {name: {**draft, "sha": current.get(name, draft)["sha"]} for name, draft in old.items()}


def revert(session_id: str, *, version: int, base_version: int | None = None) -> dict:
    """Copy an old version to the top.

    It is not checked again: it passed once, and the web UI shows a placeholder
    for a component that no longer exists.
    """
    current = _current_version(session_id)
    if base_version is None:
        base_version = current
    if base_version != current:
        raise StaleVersionError(current)
    page = database().get(session_id, version) if version > 0 else None
    if page is None:
        raise LookupError("no such version")
    if version == current:
        raise PageRejectedError([f"Version {version} is already the current one."])
    return database().add_version(
        session_id,
        title=page["title"],
        html=page["html"],
        summary=f"Restored version {version}",
        base_version=base_version,
        reverted_from=version,
        components=_with_current_hashes(page["components"], database().get(session_id)["components"]),
    )
