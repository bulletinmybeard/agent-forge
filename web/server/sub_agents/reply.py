"""The combined reply: written once every sub-agent has ended, posted once the chat is idle."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime

from agentforge.client import AIClient
from agentforge.config import (
    set_request_provider_override,
    set_request_role_override_map,
    set_request_session_id,
    unpack_effort_override,
)
from web.server import protocol, state
from web.server.queue.store import job_store

from . import service
from .database import now_iso

logger = logging.getLogger(__name__)

IDLE_SECONDS = 2.0
POLL_SECONDS = 0.25
# For all reports together. Short ones leave their room to the long ones.
_REPORTS_CHARS = 60_000
_SYSTEM_PROMPT = """\
Several sub-agents worked on parts of one request. Write the one reply the user gets.
Lead with the overall result, then what each sub-agent found, by name.
Every sub-agent that failed, timed out or was stopped gets its own line that says so.
Use only what the summaries say. Do not guess what a failed one would have found.
If a summary is marked as shortened, say so and point to that sub-agent's row for the full report."""
_STATUS_TEXT = {"done": "done", "error": "failed", "timeout": "timed out", "stopped": "was stopped"}

# One task per group. The sweep reports a group again until it is posted.
_tasks: dict[str, asyncio.Task] = {}


async def on_change(group: dict, run: dict | None) -> None:
    """Listener for ``service.on_change``."""
    if group["status"] not in ("merging", "ready"):
        return
    task = _tasks.get(group["id"])
    if task and not task.done():
        return
    task = asyncio.create_task(_finish(group["id"]), name=f"sub-agents-reply-{group['id']}")
    _tasks[group["id"]] = task
    task.add_done_callback(lambda done: _forget(group["id"], done))


def _forget(group_id: str, task: asyncio.Task) -> None:
    if _tasks.get(group_id) is task:
        del _tasks[group_id]
    if not task.cancelled() and task.exception():
        logger.error("combined reply failed for group %s", group_id, exc_info=task.exception())


async def _finish(group_id: str) -> None:
    group = service.database().group(group_id)
    if group is None:
        return
    with service.as_owner(group):
        if group["status"] == "merging":
            await merge(group)
        await post_when_idle(group)


# -- Writing -----------------------------------------------------------------


def _outcome(run: dict) -> str:
    text = _STATUS_TEXT.get(run["status"], run["status"])
    return f"{text}: {run['error']}" if run["error"] else text


def name_the_failed(text: str, group: dict) -> str:
    """Add a line for every sub-agent that did not finish and that the text leaves out."""
    missing = [
        f"- **{run['name']}** {_outcome(run)}"
        for run in group["runs"]
        if run["status"] != "done"
        and not re.search(rf"(?<![\w-]){re.escape(run['name'])}(?![\w-])", text, re.IGNORECASE)
    ]
    return "\n\n".join([text, "\n".join(missing)]) if missing else text


def _plain_list(group: dict) -> str:
    return "\n\n".join(f"**{run['name']}**\n\n{run['summary'] or _outcome(run)}" for run in group["runs"])


def _report_limit(lengths: list[int]) -> int:
    """The longest a single report may be so that all of them fit into ``_REPORTS_CHARS``."""
    left = _REPORTS_CHARS
    for index, length in enumerate(sorted(lengths)):
        share = left // (len(lengths) - index)
        if length > share:
            return share
        left -= length
    return _REPORTS_CHARS


def _merge_input(group: dict) -> str:
    limit = _report_limit([len(run["summary"] or "") for run in group["runs"]])
    parts = [f"The user's request:\n{group['prompt']}"]
    for run in group["runs"]:
        summary = run["summary"] or ""
        if len(summary) > limit:
            summary = f"{summary[:limit]}\n[Report shortened: {limit} of {len(summary)} characters]"
        parts.append(f"Sub-agent: {run['name']}\nStatus: {_outcome(run)}\nTask: {run['task']}\nSummary:\n{summary}")
    return "\n\n---\n\n".join(parts)


async def merge(group: dict) -> None:
    # This runs in a task of its own, so the request settings end with it.
    overrides = dict(group["overrides"])
    overrides.pop("_sub_agent_mode", None)
    set_request_session_id(group["session_id"])
    set_request_provider_override(overrides.pop("_provider_override", None) or None)
    set_request_role_override_map(overrides.pop("_role_override_map", None) or None)
    unpack_effort_override(overrides)
    text = ""
    try:
        response = await AIClient(profile="agent", session_overrides=overrides).achat(
            [{"role": "system", "content": _SYSTEM_PROMPT}, {"role": "user", "content": _merge_input(group)}],
            stream=False,
        )
        text = (response.content or "").strip()
    except Exception as exc:
        logger.warning("combined reply for group %s: model call failed: %s", group["id"], exc)
    reply = name_the_failed(text, group) if text else _plain_list(group)
    service.database().move_group(group["id"], frm=("merging",), to="ready", reply=reply)


# -- Posting -----------------------------------------------------------------


def is_idle(session_id: str) -> bool:
    return not state.inline_runs[session_id] and job_store.get_active_job(session_id) is None


def _seconds_since_prompt(group: dict) -> float | None:
    """From the prompt that started the sub-agents until now."""
    asked_at = None
    for msg in service.chat_database().get_messages(group["session_id"]):
        if msg.type == "query":
            asked_at = msg.created_at
        elif msg.type == "sub_agents.started" and group["id"] in (msg.metadata_json or ""):
            # Message times are naive local ones.
            return round((datetime.now() - asked_at).total_seconds(), 1) if asked_at else None
    return None


async def post_when_idle(group: dict) -> None:
    """Post once no turn has run for ``IDLE_SECONDS``. Gives up when the group is stopped."""
    # Now, because a busy chat can hold the reply back for long.
    elapsed = _seconds_since_prompt(group)
    idle_since: float | None = None
    while True:
        current = service.database().group(group["id"])
        if current is None or current["status"] != "ready":
            return
        if not is_idle(group["session_id"]):
            idle_since = None
        elif idle_since is None:
            idle_since = time.monotonic()
        elif time.monotonic() - idle_since >= IDLE_SECONDS:
            break
        await asyncio.sleep(POLL_SECONDS)

    # No await up to ``move_group``: a stop cannot come between.
    chat = service.chat_database()
    session_id, text = group["session_id"], current["reply"] or ""
    msg = protocol.sub_agents_result(
        group["id"],
        text,
        len(current["runs"]),
        elapsed=elapsed,
        tool_calls=sum(run["tool_calls"] for run in current["runs"]),
    )
    stored = any(
        row.type == "sub_agents.result" and group["id"] in (row.metadata_json or "")
        for row in chat.get_messages(session_id)
    )
    if not stored:
        chat.add_message(session_id, "assistant", msg["type"], content=text, metadata=msg)
    service.database().move_group(group["id"], frm=("ready",), to="posted", posted_at=now_iso())
    if not stored:
        await service.send(session_id, msg)
    await service.announce(group["id"])


# -- While they run ----------------------------------------------------------


def status_lines(session_id: str) -> str:
    """For the prompt of the parent chat, so it can answer "how far are they?"."""
    group = service.active_group(session_id)
    if group is None:
        return ""
    lines = "\n".join(f"- {run['name']}: {run['status']}" for run in group["runs"])
    return (
        "Sub-agents of this chat are working in the background. Their combined reply posts by itself. "
        f"Do not do their work and do not guess their results.\n{lines}"
    )
