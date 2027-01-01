"""Design tools: read and change the page of the current ``@design`` chat.

The web process owns the SQLite file and checks every page, so the tools call
``/internal/sessions/{id}/design``. No ``from __future__ import annotations``
here: the registry looks parameter types up by class.
"""

import json
from typing import TYPE_CHECKING

import httpx
from chalkbox.logging.bridge import get_logger

from agentforge.config import get_request_session_id

from .registry import tool

if TYPE_CHECKING:
    from .registry import ToolRegistry

logger = get_logger(__name__)


class _DesignToolError(Exception):
    pass


def _request(method: str, session_id: str, path: str = "", **kwargs) -> httpx.Response:
    from web.server.queue.jobs_common import _get_sync_http

    return _get_sync_http().request(method, f"/internal/sessions/{session_id}/design{path}", **kwargs)


def _reasons(body: dict) -> list[str]:
    if body.get("errors"):
        return body["errors"]
    detail = body.get("detail")
    if isinstance(detail, list):
        return [f"{'.'.join(str(part) for part in item['loc'][1:])}: {item['msg']}" for item in detail]
    return [str(detail)]


def _call(method: str, path: str = "", **kwargs) -> httpx.Response:
    session_id = get_request_session_id()
    if not session_id:
        raise _DesignToolError("Error: no chat session.")
    try:
        response = _request(method, session_id, path, **kwargs)
    except httpx.HTTPError as exc:
        logger.warning("design request failed: %s", exc)
        raise _DesignToolError(f"Error: the design server did not answer ({exc}).") from exc
    # A refusal does not start with "Error:". The agent loop aborts after a few of those in a row,
    # and the model is meant to fix the page and save again.
    if response.status_code == 409:
        current = response.json()["current_version"]
        raise _DesignToolError(
            f"Not saved. The page is at version {current} now. Call design_get, "
            f"make the change on that page, and pass base_version {current}."
        )
    if response.status_code == 422:
        raise _DesignToolError("\n".join(["Not saved.", *(f"- {reason}" for reason in _reasons(response.json()))]))
    if response.status_code not in (200, 404):
        raise _DesignToolError(f"Error: HTTP {response.status_code}")
    return response


def has_design_page(session_id: str) -> bool:
    """False only when the chat has no page yet. An error counts as "has one"."""
    try:
        return _request("GET", session_id).status_code != 404
    except httpx.HTTPError as exc:
        logger.warning("design request failed: %s", exc)
        return True


def _change(path: str, body: dict, missing: str) -> str:
    try:
        response = _call("POST", path, json=body)
    except _DesignToolError as exc:
        return str(exc)
    if response.status_code == 404:
        return missing
    page = response.json()
    return f'Saved as version {page["version"]}: "{page["title"]}". The user sees it now.'


@tool(locality="remote")
def design_get(version: int = 0, file: str = "") -> str:
    """Read the page of this chat with its version number. Call it before the first change.

    version: 0 for the current page, or the number of an older version.
    file: Name of a component draft to read instead of the page. Empty for the page.
    """
    try:
        response = _call("GET", params={"version": version})
    except _DesignToolError as exc:
        return str(exc)
    if response.status_code == 404:
        if version:
            return f"Error: there is no version {version}. design_history lists them."
        return "There is no page yet. Create one with design_save and base_version 0."
    page = response.json()
    current = "" if page["version"] == page["current_version"] else f" (current is {page['current_version']})"
    head = f'Version {page["version"]}{current}: "{page["title"]}"'
    drafts = page.get("components") or {}
    if file:
        if file not in drafts:
            return f'Error: there is no draft "{file}". Drafts: {", ".join(drafts) or "none"}.'
        draft = drafts[file]
        test = f"\n--- {file}.test.tsx\n{draft['test']}" if draft.get("test") else ""
        return f"{head}\n\n--- {file}.tsx\n{draft['tsx']}\n--- {file}.css\n{draft['css']}{test}"
    if drafts:
        head += f"\nDrafts: {', '.join(drafts)}"
    return f"{head}\n\n{page['html']}"


@tool(locality="remote")
def design_save(title: str, html: str, summary: str, base_version: int) -> str:
    """Save a whole page as the new version. For a new page or a large rewrite.

    title: Short page title.
    html: The complete page as an HTML fragment, without html, head or body tags.
    summary: What changed, one short sentence. The user sees it in the version list.
    base_version: The current version number, from design_get or your last save. 0 when there is no page yet.
    """
    body = {"title": title, "html": html, "summary": summary, "base_version": base_version}
    return _change("/save", body, "Error: not saved, the chat was not found.")


@tool(locality="remote")
def design_edit(edits: list, summary: str, base_version: int) -> str:
    """Replace parts of the current page. For small changes. Applies all edits or none.

    edits: List of {"old": text copied exactly from design_get and unique, "new": replacement}. Add "file": the
        draft name to change a component draft instead of the page.
    summary: What changed, one short sentence. The user sees it in the version list.
    base_version: The current version number, from design_get or your last save.
    """
    if isinstance(edits, str):
        try:
            edits = json.loads(edits)
        except ValueError:
            return "Error: edits is not valid JSON."
    if isinstance(edits, dict):
        edits = [edits]
    if not isinstance(edits, list) or not all(isinstance(edit, dict) for edit in edits):
        return 'Error: edits must be a list of {"old": ..., "new": ...}.'
    body = {"edits": edits, "summary": summary, "base_version": base_version}
    return _change("/edit", body, "Error: there is no page yet. Create one with design_save.")


@tool(locality="remote")
def design_component_save(name: str, tsx: str, css: str, summary: str, base_version: int, test: str = "") -> str:
    """Save a whole component draft, a new one or a rewrite. For small changes use design_edit with "file".

    name: File name without extension, small letters and "-", for example rating.
    tsx: The complete source of the file.
    css: The complete styles of the component, or an empty string.
    summary: What changed, one short sentence. The user sees it in the version list.
    base_version: The current version number, from design_get or your last save. 0 when there is no page yet.
    test: The complete test file of the component. Empty keeps the one the draft has.
    """
    body = {"name": name, "tsx": tsx, "css": css, "summary": summary, "base_version": base_version}
    body["test"] = test or None
    return _change("/component", body, "Error: not saved, the chat was not found.")


@tool(locality="remote")
def design_history() -> str:
    """List all versions of the page, newest first, with what changed in each."""
    try:
        response = _call("GET", "/history")
    except _DesignToolError as exc:
        return str(exc)
    versions = response.json().get("versions") or []
    if not versions:
        return "There is no page yet."
    lines = []
    for item in versions:
        current = " (current)" if item["version"] == item["current_version"] else ""
        copy = f" (copy of version {item['reverted_from']})" if item["reverted_from"] else ""
        lines.append(f"Version {item['version']}{current}: {item['summary']}{copy}")
    return "\n".join(lines)


@tool(locality="remote")
def design_revert(version: int, base_version: int) -> str:
    """Go back to an older version. It is copied to a new version, nothing is lost.

    version: The version to bring back.
    base_version: The current version number, as design_get or design_history showed it.
    """
    body = {"version": version, "base_version": base_version}
    return _change("/revert", body, f"Error: there is no version {version}. design_history lists them.")


def register_design_tools(registry: "ToolRegistry") -> int:
    tools = [design_get, design_save, design_edit, design_component_save, design_history, design_revert]
    for func in tools:
        registry.register(func, category="Design")
    return len(tools)
