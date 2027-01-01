"""``spawn_agents``: hand parts of a prompt to background sub-agents.

The web process owns the chats and the queue, so the tool calls
``/internal/sessions/{id}/sub-agents``. No ``from __future__ import annotations``
here: the registry looks parameter types up by class.
"""

import json
from typing import TYPE_CHECKING

import httpx
from chalkbox.logging.bridge import get_logger

from agentforge.config import get_request_session_id
from agentforge.sub_agents import sub_agent_settings

from .registry import AlwaysAsk, tool

if TYPE_CHECKING:
    from .registry import ToolRegistry

logger = get_logger(__name__)

TOOL_NAME = "spawn_agents"
# Goes into the system prompt. Most backends send only the first docstring line of a tool.
SPAWN_RULES = """\
## Sub-agents (`spawn_agents`)
Use `spawn_agents` when the request has at least two parts that do not need each other's result and each takes
several steps, such as checking the health of three servers. Do not use it when one command per target is enough,
or when a step needs the result of another.
- `tasks` is a list of {"name": short unique label, "task": full instructions}.
- A sub-agent does not see this chat. Each task has to name the target, the goal, and every path or limit the user gave.
- Write hosts, paths and names exactly as the user wrote them. Never replace a host alias with an address or a login:
  the alias may be the only form that is allowed.
- `reason` is one sentence for the user on why splitting helps."""


def _post(session_id: str, body: dict) -> httpx.Response:
    # jobs_common imports the tool registry.
    from web.server.queue.jobs_common import _get_sync_http

    return _get_sync_http().post(f"/internal/sessions/{session_id}/sub-agents", json=body)


def _parse(tasks: list | str) -> list:
    if isinstance(tasks, str):
        try:
            tasks = json.loads(tasks)
        except ValueError:
            return []
    return tasks if isinstance(tasks, list) else []


class _Problem(str):
    refused = False  # True when the server looked at the call and said no


class _Refused(_Problem):
    refused = True


def _spawn(tasks: list | str, reason: str, **extra) -> tuple[dict | None, _Problem]:
    """The server's answer, or None and why it did not start."""
    session_id = get_request_session_id()
    if not session_id:
        return None, _Refused("There is no chat session.")
    try:
        response = _post(session_id, {"tasks": _parse(tasks), "reason": reason, **extra})
    except httpx.HTTPError as exc:
        logger.warning("spawn_agents request failed: %s", exc)
        never_sent = isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))
        return None, (_Problem if never_sent else _Unclear)(f"The server did not answer ({exc}).")
    if response.status_code == 200:
        return response.json(), _Problem()
    detail = response.json().get("detail") if response.status_code == 422 else None
    if isinstance(detail, str):
        return None, _Refused(detail)
    return None, _Problem(f"HTTP {response.status_code}")


class _Unclear(_Problem):
    """The request went out but no answer came back."""


class SubAgentsAsk(AlwaysAsk):
    """The web UI shows its own two buttons for this one."""

    kind = "sub_agents"
    declined = "The user wants one stream. Do the work yourself."


def _ask_first(tasks: list, reason: str) -> SubAgentsAsk | None:
    """The question for the user, or None when the config says ``auto`` or the call is refused anyway."""
    checked, problem = _spawn(tasks, reason, dry_run=True)
    if checked and checked["start"] == "auto":
        return None
    if checked is None and problem.refused:
        return None
    names = checked["names"] if checked else [str(task.get("name")) for task in _parse(tasks) if isinstance(task, dict)]
    return SubAgentsAsk("\n".join([reason, "", *(f"- {name}" for name in names)]))


@tool(locality="local", confirm_condition=_ask_first)
def spawn_agents(tasks: list, reason: str) -> str:
    """Hand independent parts of the user's request to sub-agents that run in the background.

    ``SPAWN_RULES`` tells the model when to use it.

    tasks: List of {"name": short unique label, "task": full instructions}.
    reason: One sentence for the user on why splitting helps.
    """
    started, problem = _spawn(tasks, reason)
    if isinstance(problem, _Unclear):
        return (
            f"{problem} The sub-agents may have started anyway. Do not do their work and do not call this tool again. "
            "End your turn and ask the user to check whether the sub-agents card is there."
        )
    if started is None:
        # Not "Error:". The agent loop aborts after a few of those in a row.
        return f"Not started. {problem}"
    return (
        f"Started in the background: {', '.join(started['names'])}. The user sees their progress, and one combined "
        "reply follows by itself. End your turn now with one short sentence. "
        "Do not guess results and do not do their work yourself."
    )


# Only for runs that ask for it by name, never as part of "all tools".
setattr(spawn_agents, "_explicit_only", True)


def with_spawn_tool(tools: list[str], offered: bool) -> list[str]:
    return [name for name in tools if name != TOOL_NAME] + ([TOOL_NAME] if offered else [])


def register_sub_agent_tools(registry: "ToolRegistry") -> int:
    if not sub_agent_settings().enabled:
        return 0
    registry.register(spawn_agents, category="Sub-agents", in_process=True)
    return 1
