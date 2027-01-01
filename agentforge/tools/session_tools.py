"""Session note tool: saves a note to the Session Canvas and as a session instruction.

The web process owns the SQLite files, so the tool posts to
``/internal/sessions/{id}/note`` instead of writing them. That works the same
from a container worker and from the native Mac worker.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import httpx
from chalkbox.logging.bridge import get_logger

from agentforge.config import get_request_session_id

from .registry import tool

if TYPE_CHECKING:
    from .registry import ToolRegistry

logger = get_logger(__name__)

NOTE_MAX_CHARS = 500


def _post_note(session_id: str, text: str, remember: bool) -> httpx.Response:
    from web.server.queue.jobs_common import _get_sync_http

    return _get_sync_http().post(
        f"/internal/sessions/{session_id}/note",
        json={"text": text, "remember": remember},
    )


@tool(confirm="Save this note to the session? {text}")
def session_note(text: str, remember: bool = True) -> str:
    """Save a note for the user in this chat session.

    When to use: The user asks to "make a note", "note that", or "remember"
        something for this conversation (a path to ignore, a preference, a fact).
    When NOT to use: Editing files to keep notes. Never write user_context.md,
        config files or any project file for this. Not for global settings.
    Input: text — the note, one or two short sentences in the user's own words.
        remember — when true (default) the note is also kept as an instruction
        that applies to every later turn of this session.
    Output: Confirmation that the note is on the Session Canvas and, when
        remember is true, saved as a session instruction.
    """
    text = (text or "").strip()
    if not text:
        return "Error: note text is empty."
    if len(text) > NOTE_MAX_CHARS:
        return f"Error: note is too long ({len(text)} chars, limit {NOTE_MAX_CHARS}). Shorten it."
    session_id = get_request_session_id()
    if not session_id:
        return "Error: no chat session to attach the note to."
    try:
        resp = _post_note(session_id, text, bool(remember))
    except Exception as exc:  # noqa: BLE001 — surface as a tool error
        logger.warning("session_note post failed: %s", exc)
        return f"Error saving note: {exc}"
    if resp.status_code != 200:
        return f"Error saving note: HTTP {resp.status_code}"
    data = resp.json()
    parts = []
    if data.get("canvas_item_id"):
        parts.append("added to the Session Canvas")
    if data.get("instruction_id"):
        parts.append("saved as a session instruction")
    return "Note " + (" and ".join(parts) if parts else "received") + "."


def register_session_tools(registry: ToolRegistry) -> int:
    registry.register_category_hint(
        "Session",
        "Notes for the current chat session. Use session_note when the user asks to "
        "make a note or remember something. Never edit files to keep notes.",
    )
    registry.register(session_note, category="Session")
    return 1
