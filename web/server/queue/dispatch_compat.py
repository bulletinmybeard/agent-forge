"""SAQ-only dispatch helpers.

Sync wrappers around SAQ enqueue / apply so that FastAPI endpoint bodies,
APScheduler callbacks, and framework tool dispatch (all sync contexts) can
hand work off to the async queue cleanly.

Four public entry points:

- ``enqueue_monitor_check(job_id, check_id)``           (fire-and-forget)
- ``enqueue_scheduled_command(job_id, run_id, command)`` (fire-and-forget)
- ``enqueue_agent_job(job_id, session_id, query, mode, overrides_json)``
  returns the SAQ job key for optional later abort
- ``saq_dispatch_tool(tool_name, args, target_role)`` enqueue + await
  a cross-role tool call

Every call goes straight to SAQ.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
from typing import Any

from agentforge.timeouts import timeout_seconds
from agentforge.tools.routing import agent_dispatch_timeout, tool_dispatch_timeout
from web.server.identity import current_user_id

logger = logging.getLogger(__name__)

# SAQ retry config for monitor / scheduled jobs (best-effort, idempotent tasks).
_SAQ_RETRIES = 2
_SAQ_RETRY_DELAY = 5.0
_SAQ_RETRY_BACKOFF = True

# Agent jobs stream events to the browser as they progress, so a retry would
# look like a duplicate answer. Allow exactly one retry for transient infra
# failures (worker crash, Redis blip) and nothing more.
_SAQ_AGENT_RETRIES = 1
_SAQ_AGENT_RETRY_DELAY = 10.0
_SAQ_AGENT_RETRY_BACKOFF = True
# SAQ default job timeout is 10s; agent runs (LLM calls + tool loops + RAG)
# routinely take minutes. 15 min is generous but safe — discovery / research
# modes occasionally run that long. Cancellation still works inside that
# window via the Stop button + SaqCancelEvent.
# Both default to 900s; override via tool_routing.yaml `dispatch:` or env.
_SAQ_AGENT_TIMEOUT = agent_dispatch_timeout()

# Tool calls — no retries (see cross-locality tool dispatch below).
# 900s matches shell.py's upper bound (_MIN_TIMEOUT=600s, auto-extended to 900s
# for long-running installs). The previous 120s cap killed brew/npm/pip calls
# and hid subprocess-side hangs behind a SAQ TimeoutError.
_SAQ_TOOL_TIMEOUT = tool_dispatch_timeout()

QUEUE_NAME_SHARED = "agentforge:shared"


def _run_coro_sync(coro) -> Any:
    """Run an async coroutine from a sync context, safe regardless of loop state."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    box: dict[str, Any] = {}

    def _runner():
        try:
            box["result"] = asyncio.run(coro)
        except BaseException as exc:  # noqa: BLE001 — re-raised below
            box["error"] = exc

    t = threading.Thread(target=_runner, daemon=True)
    t.start()
    t.join(timeout=10)
    if "error" in box:
        raise box["error"]
    return box.get("result")


async def _saq_enqueue(
    function: str,
    *,
    retries: int = _SAQ_RETRIES,
    retry_delay: float = _SAQ_RETRY_DELAY,
    retry_backoff: bool = _SAQ_RETRY_BACKOFF,
    timeout: float | None = None,
    queue_name: str | None = None,
    **kwargs,
) -> str | None:
    """Enqueue a SAQ job and return its key.

    Defaults to ``agentforge:shared``. Pass an explicit ``queue_name`` to pin the
    job to a specific tools queue (e.g., for mode-level routing).
    """
    from saq.job import Job

    from agentforge.tools.routing import _load
    from web.server.queue.queues import _build_client, get_queue

    if queue_name is None:
        queue = get_queue()
    elif queue_name == QUEUE_NAME_SHARED:
        queue = get_queue()
    else:
        # Match the queue_name against a known role's queue; fall through to
        # raw RedisQueue construction if the caller passed a hand-built name.
        roles_cfg = _load()["roles"]
        matching_role = next(
            (role for role, info in roles_cfg.items() if info.get("queue") == queue_name),
            None,
        )
        if matching_role is None:
            from saq.queue.redis import RedisQueue

            queue = RedisQueue(_build_client(), name=queue_name)
        else:
            from web.server.queue.queues import get_tool_queue_for_role

            queue = get_tool_queue_for_role(matching_role)
    job_kwargs: dict = dict(
        function=function,
        kwargs=kwargs,
        retries=retries,
        retry_delay=retry_delay,
        retry_backoff=retry_backoff,
    )
    if timeout is not None:
        job_kwargs["timeout"] = timeout
    job = Job(**job_kwargs)
    queued = await queue.enqueue(job)
    return getattr(queued, "key", None) if queued is not None else None


async def _saq_abort(job_key: str, *, error: str = "user cancelled") -> bool:
    """Best-effort abort of a SAQ job by key. Returns True if abort was sent."""
    from web.server.queue.queues import get_queue

    queue = get_queue()
    try:
        job = await queue.job(job_key)
        if job is None:
            return False
        await queue.abort(job, error)
        return True
    except Exception as exc:
        logger.warning("SAQ abort failed for %s: %s", job_key, exc)
        return False


# ---------------------------------------------------------------------------
# Monitor check
# ---------------------------------------------------------------------------


def enqueue_monitor_check(job_id: str, check_id: int) -> None:
    logger.info("enqueue_monitor_check: job_id=%s check_id=%s", job_id, check_id)
    _run_coro_sync(
        _saq_enqueue(
            "run_monitor_check_saq",
            job_id=job_id,
            check_id=check_id,
        )
    )


# ---------------------------------------------------------------------------
# Scheduled command
# ---------------------------------------------------------------------------


def enqueue_scheduled_command(job_id: str, run_id: str, command: str) -> None:
    logger.info("enqueue_scheduled_command: job_id=%s run_id=%s", job_id, run_id)
    _run_coro_sync(
        _saq_enqueue(
            "run_scheduled_command_saq",
            job_id=job_id,
            run_id=run_id,
            command=command,
        )
    )


# ---------------------------------------------------------------------------
# Agent job — chat queries (every mode flows through here)
# ---------------------------------------------------------------------------


# Modes pinned to a specific role (read from tool_routing.yaml -> modes).
# When a chat mode appears there, agent jobs for that mode go to that role's
# tools queue instead of agentforge:shared, so only the matching worker picks them
# up. Anything not listed stays on agentforge:shared.
def _mode_queue_name(mode: str) -> str | None:
    from agentforge.tools.routing import dispatch_mode, get_queue_for_role, get_role_for_mode

    # Single-host: ignore the role map, run the job on the shared queue. The
    # `local` tools queue has no separate worker here, so pinning would hang.
    if dispatch_mode() == "in_process":
        return None
    role = get_role_for_mode(mode)
    if role is None:
        return None
    return get_queue_for_role(role)


def enqueue_agent_job(
    job_id: str,
    session_id: str,
    query: str,
    mode: str,
    overrides_json: str | None,
    user_id: str | None = None,
) -> str | None:
    """Enqueue a chat agent job. Returns the SAQ job key for later abort/lookup."""
    queue_name = _mode_queue_name(mode)
    logger.info(
        "enqueue_agent_job: job_id=%s session=%s mode=%s queue=%s",
        job_id[:8],
        session_id,
        mode,
        queue_name or QUEUE_NAME_SHARED,
    )
    # @film Simkl import + TMDB enrich can run 20–40 min on a large library.
    timeout = timeout_seconds("film_job_seconds", 3600) if mode == "film" else _SAQ_AGENT_TIMEOUT
    return _run_coro_sync(
        _saq_enqueue(
            "run_agent_job_saq",
            retries=_SAQ_AGENT_RETRIES,
            retry_delay=_SAQ_AGENT_RETRY_DELAY,
            retry_backoff=_SAQ_AGENT_RETRY_BACKOFF,
            timeout=timeout,
            queue_name=queue_name,
            job_id=job_id,
            session_id=session_id,
            query=query,
            mode=mode,
            overrides_json=overrides_json,
            user_id=user_id,
        )
    )


# ---------------------------------------------------------------------------
# Cross-role tool dispatch
# ---------------------------------------------------------------------------


async def _saq_tool_apply(
    target_role: str,
    tool_name: str,
    args_json: str,
    *,
    session_id: str | None = None,
    knowledge_collection: str | None = None,
    timeout: float = _SAQ_TOOL_TIMEOUT,
    allowed_tools: list[str] | None = None,
    user_id: str | None = None,
    workdir: str | None = None,
) -> str | dict:
    """Enqueue a tool call on the role's tools queue and await its result."""
    from saq.job import Job

    from web.server.queue.queues import get_tool_queue_for_role

    queue = get_tool_queue_for_role(target_role)
    # session_id lets the worker prompt the user (e.g., for sudo) back through
    # this session's WebSocket; None when there's no session context.
    kwargs = {
        "tool_name": tool_name,
        "args_json": args_json,
        "session_id": session_id,
    }
    if knowledge_collection:
        kwargs["knowledge_collection"] = knowledge_collection
    if allowed_tools is not None:
        kwargs["allowed_tools"] = allowed_tools
    if user_id:
        kwargs["user_id"] = user_id
    if workdir:
        kwargs["workdir"] = workdir
    job = Job(
        function="execute_tool_saq",
        kwargs=kwargs,
        timeout=timeout,
        retries=0,  # tool calls are not retried
    )
    # Queue.apply = enqueue + wait for result. Raises on timeout/abort.
    result = await queue.apply(job, timeout=timeout)
    return result if result is not None else ""


async def asaq_codex_exec(request: dict, target_role: str, *, timeout: float | None = None) -> dict:
    """Run a ``codex exec`` request on *target_role*'s tools worker and await the result."""
    from saq.job import Job

    from web.server.queue.queues import get_tool_queue_for_role

    # Headroom over the CLI's own timeout so its error surfaces first.
    job_timeout = timeout if timeout is not None else max(_SAQ_TOOL_TIMEOUT, float(request.get("timeout") or 0) + 30)
    queue = get_tool_queue_for_role(target_role)
    job = Job(function="codex_exec_saq", kwargs={"request": request}, timeout=job_timeout, retries=0)
    result = await queue.apply(job, timeout=job_timeout)
    if not isinstance(result, dict):
        raise RuntimeError(f"codex worker returned {type(result).__name__}, expected dict")
    if result.get("error"):
        from agentforge.backends.codex import CodexError

        raise CodexError(str(result["error"]))
    return result


def saq_codex_exec(request: dict, target_role: str, *, timeout: float | None = None) -> dict:
    """Sync wrapper around :func:`asaq_codex_exec`."""
    logger.info("[cross_dispatch] Dispatching codex_exec to %s worker", target_role)
    return _run_coro_sync(asaq_codex_exec(request, target_role, timeout=timeout))


async def asaq_gemini_exec(request: dict, target_role: str, *, timeout: float | None = None) -> dict:
    """Run an ``agy`` request on *target_role*'s tools worker and await the result."""
    from saq.job import Job

    from web.server.queue.queues import get_tool_queue_for_role

    job_timeout = timeout if timeout is not None else max(_SAQ_TOOL_TIMEOUT, float(request.get("timeout") or 0) + 30)
    queue = get_tool_queue_for_role(target_role)
    job = Job(function="gemini_exec_saq", kwargs={"request": request}, timeout=job_timeout, retries=0)
    result = await queue.apply(job, timeout=job_timeout)
    if not isinstance(result, dict):
        raise RuntimeError(f"gemini worker returned {type(result).__name__}, expected dict")
    if result.get("error"):
        from agentforge.backends.gemini import GeminiError

        raise GeminiError(str(result["error"]))
    return result


def saq_gemini_exec(request: dict, target_role: str, *, timeout: float | None = None) -> dict:
    """Sync wrapper around :func:`asaq_gemini_exec`."""
    logger.info("[cross_dispatch] Dispatching gemini_exec to %s worker", target_role)
    return _run_coro_sync(asaq_gemini_exec(request, target_role, timeout=timeout))


def saq_dispatch_tool(
    tool_name: str,
    args: dict,
    target_role: str,
    *,
    timeout: float = _SAQ_TOOL_TIMEOUT,
    allowed_tools: list[str] | None = None,
) -> str:
    """Sync cross-role tool dispatch. Called from framework/agent.py and
    registry.execute_with_role when the tool's role doesn't match the
    current worker's role.
    """
    args_json = json.dumps(args, default=str)
    from agentforge.config import get_request_session_id, get_request_workdir

    session_id = get_request_session_id()
    workdir = get_request_workdir()
    user_id = current_user_id()
    knowledge_collection = None
    try:
        from app.services.knowledge_registry import get_request_knowledge_collection

        knowledge_collection = get_request_knowledge_collection()
    except Exception:
        knowledge_collection = None
    logger.info(
        "[cross_dispatch] Dispatching '%s' to %s worker (args=%s)",
        tool_name,
        target_role,
        args_json[:200],
    )
    try:
        result = _run_coro_sync(
            _saq_tool_apply(
                target_role,
                tool_name,
                args_json,
                session_id=session_id,
                knowledge_collection=knowledge_collection,
                timeout=timeout,
                allowed_tools=allowed_tools,
                user_id=user_id,
                workdir=workdir,
            )
        )
    except Exception as exc:
        logger.error(
            "[cross_dispatch] '%s' on %s worker failed: %s",
            tool_name,
            target_role,
            exc,
        )
        raise
    from agentforge.tools.shell import publish_executed_shell_command, unpack_tool_result

    output, executed = unpack_tool_result(result)
    if executed:
        publish_executed_shell_command(executed)
    return output
