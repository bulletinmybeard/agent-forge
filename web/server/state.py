"""Shared in-process state for agentforge-web.

A thin module that both ws_endpoint.py and api.py can import without
creating circular dependencies.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from starlette.websockets import WebSocket

# Maps session_id -> currently connected WebSocket.
# Populated by ws_endpoint when a client connects; cleared on disconnect.
# Read by the /internal/sessions/{session_id}/event endpoint to broadcast
# worker messages to any live browser connection in real-time.
active_ws: dict[str, "WebSocket"] = {}

# Maps "{session_id}:{request_id}" -> {"confirmed": bool, "auto_accept": bool}.
# Written by ws_endpoint when the browser sends a confirm.response WS message.
# Read (and consumed once) by the worker via:
#   GET /internal/sessions/{session_id}/confirm/{request_id}
# This enables the HttpConfirmationBroker in jobs_common.py to poll for the user's
# answer while the worker thread is waiting for confirmation.
confirm_responses: dict[str, dict] = {}

# Session IDs where the user picked "This session" on a confirm prompt.
# Survives across agent runs in the same chat; cleared when the WS goes away
# or via POST /internal/sessions/{id}/auto-accept {"auto_accept": false}.
session_auto_accept: set[str] = set()

# Maps "{session_id}:{request_id}" -> {"value": str} or {"cancelled": True}.
# Written by ws_endpoint when the browser sends a secret.response WS message
# (the masked sudo-password prompt). Read (and consumed once) by the native
# local worker via GET /internal/sessions/{session_id}/secret/{request_id} so
# WorkerSecretProvider can fetch a password for a sudo command running there.
# Memory-only + popped on first read; never logged or persisted.
secret_responses: dict[str, dict] = {}
# The worker polls twice a second. What it has not fetched by then, it no longer waits for.
SECRET_KEEP_SECONDS = 30


def keep_secret_response(session_id: str, request_id: str, response: dict) -> None:
    """Store a password answer for the worker and drop it if nobody fetches it. Needs a running loop."""
    key = f"{session_id}:{request_id}"
    secret_responses[key] = response

    def drop() -> None:
        if secret_responses.get(key) is response:
            del secret_responses[key]

    asyncio.get_running_loop().call_later(SECRET_KEEP_SECONDS, drop)


# Job ids whose worker ``agent.cancelled`` card must be dropped. Set when the
# web process already wrote a synthetic card because the worker had not
# persisted one before the next prompt started.
suppress_cancel_jobs: set[str] = set()

# session_id -> turns this process is routing or running itself. Worker turns are in job_store.
# A sub-agent reply waits until both are empty.
inline_runs: Counter[str] = Counter()


def _finish_inline(session_id: str) -> None:
    inline_runs[session_id] -= 1
    if inline_runs[session_id] <= 0:
        del inline_runs[session_id]


@contextmanager
def busy(session_id: str | None) -> Iterator[None]:
    if not session_id:
        yield
        return
    inline_runs[session_id] += 1
    try:
        yield
    finally:
        _finish_inline(session_id)


def busy_until_done(session_id: str | None, task: asyncio.Task) -> None:
    """A callback, not a ``finally`` in the task: a task cancelled before its first step never runs one."""
    if session_id:
        inline_runs[session_id] += 1
        task.add_done_callback(lambda _task: _finish_inline(session_id))
