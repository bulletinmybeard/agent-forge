"""Events between a sub-agent's session and the chat that started it.

The parent hears a short form: status, current call, questions. Never tool output.
"""

from __future__ import annotations

import logging
import time

from web.server import protocol, state
from web.server.confirm import unanswered_confirm_request
from web.server.secret import SECRET_TIMEOUT_SECONDS

from . import service
from .database import ACTIVE_RUN

logger = logging.getLogger(__name__)

_CALL_CHARS = 80
_QUESTIONS = ("confirm.request", "secret.request")
# Open questions per child session: request id -> when it expires. A password that times out
# sends no event, so the time limit is the only end it has.
_open: dict[str, dict[str, float]] = {}


def short_call(name: str, args: dict) -> str:
    """One line for the card, e.g. ``df -h`` or ``read_file: /etc/hosts``."""
    command = args.get("command")
    if isinstance(command, str) and command.strip():
        text = command.strip()
    else:
        value = next((item for item in args.values() if isinstance(item, str) and item.strip()), "")
        text = f"{name}: {value.strip()}" if value else name
    return text.splitlines()[0][:_CALL_CHARS]


def _view(run: dict) -> dict:
    return {
        "id": run["id"],
        "session_id": run["child_session_id"],
        "status": run["status"],
        "current": run["current"],
        "calls": run["tool_calls"],
        "elapsed": service.elapsed(run),
    }


def _source(run: dict) -> dict:
    return {"run_id": run["id"], "session_id": run["child_session_id"], "name": run["name"]}


async def notify(group: dict, run: dict | None) -> None:
    """Listener for ``service.on_change``."""
    msg = protocol.sub_agents_update(group["id"], group["status"], _view(run) if run else None)
    await service.send(group["session_id"], msg)


def _active(child_session_id: str) -> tuple[dict, dict] | None:
    if service._db is None:
        return None
    run = service._db.run_by_child(child_session_id)
    if run is None or run["status"] not in ACTIVE_RUN:
        _open.pop(child_session_id, None)
        return None
    group = service._db.group(run["group_id"])
    return (group, run) if group else None


async def _refresh(group: dict, run_id: str) -> None:
    fresh = service.database().run(run_id)
    if fresh:
        await notify(group, fresh)


def _stored_question(group: dict, child_session_id: str) -> dict | None:
    with service.as_owner(group):
        messages = service.chat_database().get_messages(child_session_id)
    return unanswered_confirm_request([msg.to_dict() for msg in messages])


def _still_waiting(group: dict, child_session_id: str) -> bool:
    now = time.monotonic()
    waiting = {rid: end for rid, end in _open.get(child_session_id, {}).items() if end > now}
    if waiting:
        _open[child_session_id] = waiting
        return True
    _open.pop(child_session_id, None)
    # After a restart of this process only the stored messages know about an open question.
    return _stored_question(group, child_session_id) is not None


async def _resume(group: dict, run: dict, request_id: str | None) -> None:
    """Back to ``running`` once no question is open."""
    child = run["child_session_id"]
    if request_id:
        _open.get(child, {}).pop(request_id, None)
    if not _still_waiting(group, child):
        if service.database().move_run(run["id"], frm=("waiting",), to="running"):
            await _refresh(group, run["id"])
        return
    if request_id:
        # A row shows one question at a time, so the other one has to be asked again.
        await _refresh(group, run["id"])
        question = _stored_question(group, child)
        if question:
            await service.send(group["session_id"], {**question, "sub_agent": _source(run)})


async def forward(child_session_id: str, msg: dict) -> None:
    """Pass a worker event of a sub-agent on to its parent chat. Does nothing for a normal chat."""
    found = _active(child_session_id)
    if found is None:
        return
    group, run = found
    kind = msg.get("type")
    if kind in _QUESTIONS and not msg.get("auto_accepted"):
        questions = _open.setdefault(child_session_id, {})
        questions[str(msg.get("request_id"))] = time.monotonic() + SECRET_TIMEOUT_SECONDS
        service.database().move_run(run["id"], frm=("running", "waiting"), to="waiting")
    if (kind in _QUESTIONS and not msg.get("auto_accepted")) or kind == "confirm.timeout":
        await service.send(group["session_id"], {**msg, "sub_agent": _source(run)})
        await _refresh(group, run["id"])
        return
    if kind == "tool.call":
        service.database().add_call(run["id"], short_call(str(msg.get("name") or ""), msg.get("args") or {}))
        await _refresh(group, run["id"])
    if run["status"] == "waiting":
        await _resume(group, run, str(msg.get("request_id")) if kind == "confirm_answer" else None)


# -- Answers -----------------------------------------------------------------


def answer_target(connected_session_id: str | None, requested: str | None) -> str | None:
    """The session an answer is for. None when it is not the connected chat or one of its sub-agents."""
    if not requested or requested == connected_session_id:
        return connected_session_id
    found = _active(requested)
    return requested if found and found[0]["session_id"] == connected_session_id else None


async def answered(child_session_id: str, request_id: str) -> None:
    """A question was answered, in the parent chat or in the sub-agent's own."""
    found = _active(child_session_id)
    if found:
        await _resume(*found, request_id)


async def answer_confirm(connected_session_id: str, data: dict) -> None:
    child = answer_target(connected_session_id, data.get("session_id"))
    if child is None:
        logger.warning("confirm answer for a foreign session refused (connected: %s)", connected_session_id)
        return
    request_id = str(data.get("request_id") or "")
    confirmed, auto_accept = bool(data.get("confirmed")), bool(data.get("auto_accept"))
    state.confirm_responses[f"{child}:{request_id}"] = {"confirmed": confirmed, "auto_accept": auto_accept}
    if confirmed and auto_accept:
        state.session_auto_accept.add(child)
    service.chat_database().add_message(
        child,
        "assistant",
        "confirm_answer",
        content=str(data.get("prompt") or ""),
        metadata={
            "type": "confirm_answer",
            "request_id": request_id,
            "confirmed": confirmed,
            "timed_out": False,
            "auto_accepted": auto_accept,
        },
    )
    await answered(child, request_id)


async def answer_secret(connected_session_id: str, data: dict) -> None:
    """The value stays in memory until the worker has read it. Never logged or stored."""
    child = answer_target(connected_session_id, data.get("session_id"))
    if child is None:
        logger.warning("password answer for a foreign session refused (connected: %s)", connected_session_id)
        return
    request_id = str(data.get("request_id") or "")
    cancelled = bool(data.get("cancelled"))
    state.keep_secret_response(child, request_id, {"cancelled": True} if cancelled else {"value": data.get("value")})
    await answered(child, request_id)
