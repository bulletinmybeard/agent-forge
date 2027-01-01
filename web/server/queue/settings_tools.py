"""SAQ worker settings for per-role tools queues.

Reads ``AGENTFORGE_WORKER_ROLE`` and binds to that role's queue from
``tool_routing.yaml``. Replaces the old ``settings_local_tools`` and
``settings_remote_tools`` modules.

Registers ``execute_tool_saq`` (cross-role tool dispatch) and
``run_agent_job_saq`` (so mode-pinned agent jobs like ``@coding`` can land
on a specific role's queue without spawning a third worker process).

Run::

    AGENTFORGE_WORKER_ROLE=local  saq -v web.server.queue.settings_tools.settings
    AGENTFORGE_WORKER_ROLE=remote saq -v web.server.queue.settings_tools.settings
"""

from __future__ import annotations

import asyncio
import logging

from agentforge.browser import browser_settings
from agentforge.session_logging import (
    bind_session_from_job,
    clear_session_binding,
    configure_session_logging,
)
from agentforge.sub_agents import extra_agent_slots
from agentforge.tools.routing import tools_worker_concurrency
from agentforge.tools.system import publish_host_context
from web.server.queue.jobs_saq import codex_exec_saq, execute_tool_saq, gemini_exec_saq, run_agent_job_saq
from web.server.queue.queues import get_tool_queue_for_role

try:
    from agentforge.browser.client import run_host
except ImportError:  # images without Playwright
    run_host = None

logger = logging.getLogger(__name__)
configure_session_logging()


def start_browser_host(ctx: dict, role: str) -> None:
    """Offer Chrome on this machine for ``@browser``. Runs next to the jobs and cannot stop them."""
    settings = browser_settings()
    if role != "local" or not settings.enabled or run_host is None:
        return
    ctx["browser_stop"] = asyncio.Event()
    ctx["browser_host"] = asyncio.create_task(run_host(settings, ctx["browser_stop"]))


async def stop_browser_host(ctx: dict) -> None:
    task = ctx.pop("browser_host", None)
    if task is None:
        return
    ctx.pop("browser_stop").set()
    done, _ = await asyncio.wait([task], timeout=10)
    if not done:
        task.cancel()
    elif task.exception():
        logger.warning("Browser host ended with %s", type(task.exception()).__name__)


def _build_settings() -> dict:
    """Resolve the worker's role at import time and bind to its queue.

    Settings dicts are read once when ``saq`` boots, so this runs in the
    worker process where ``AGENTFORGE_WORKER_ROLE`` is set.
    """
    from agentforge.tools.routing import my_role

    role = my_role()
    queue = get_tool_queue_for_role(role)
    logger.info("Tools SAQ worker role=%s queue=%s", role, queue.name)

    async def startup(ctx: dict) -> None:
        logger.info("Tools SAQ worker (role=%s) starting up — pre-loading SearchRuntime", role)
        try:
            publish_host_context(role)
        except Exception as exc:
            logger.warning("Host context publish failed (role=%s): %s", role, exc)
        try:
            from web.server.audit_log import ensure_audit_log
            from web.server.ws_endpoint import SearchRuntime

            ctx["runtime"] = SearchRuntime()
            ensure_audit_log()
            logger.info("Tools SAQ worker (role=%s) ready", role)
        except Exception as exc:
            logger.warning("SearchRuntime preload failed (jobs will lazy-load): %s", exc)

        start_browser_host(ctx, role)

    async def shutdown(ctx: dict) -> None:
        await stop_browser_host(ctx)
        logger.info("Tools SAQ worker (role=%s) shutting down", role)

    async def before_process(ctx: dict) -> None:
        job = ctx.get("job")
        if job:
            bind_session_from_job(job)
            logger.info("Starting job: %s (key=%s)", job.function, job.key)

    async def after_process(ctx: dict) -> None:
        try:
            job = ctx.get("job")
            if job:
                logger.info("Completed job: %s (status=%s)", job.function, job.status)
        finally:
            clear_session_binding()

    return {
        "queue": queue,
        "functions": [execute_tool_saq, run_agent_job_saq, codex_exec_saq, gemini_exec_saq],
        "concurrency": tools_worker_concurrency() + extra_agent_slots(),
        "startup": startup,
        "shutdown": shutdown,
        "before_process": before_process,
        "after_process": after_process,
    }


settings = _build_settings()
