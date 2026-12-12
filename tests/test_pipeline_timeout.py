"""The runner ceiling must tell the client why, and stop the worker thread."""

from __future__ import annotations

import asyncio
import threading

import pytest

from web.server.ws_endpoint import _cancellable_wait


@pytest.mark.asyncio
async def test_timeout_message_and_cancel_flag():
    cancel = threading.Event()

    async def hang():
        await asyncio.sleep(30)

    with pytest.raises(asyncio.TimeoutError, match="timed out after") as caught:
        await _cancellable_wait(hang(), cancel, timeout=0.01)

    assert str(caught.value)
    assert cancel.is_set()
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_timeout_without_cancel_event_still_has_a_message():
    async def hang():
        await asyncio.sleep(30)

    with pytest.raises(asyncio.TimeoutError, match="timed out after"):
        await _cancellable_wait(hang(), None, timeout=0.01)


@pytest.mark.asyncio
async def test_cancel_event_is_not_a_timeout():
    cancel = threading.Event()
    cancel.set()

    async def hang():
        await asyncio.sleep(30)

    with pytest.raises(asyncio.CancelledError):
        await _cancellable_wait(hang(), cancel, timeout=5)
    await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_finished_call_returns_its_result():
    cancel = threading.Event()

    async def ok():
        return 7

    assert await _cancellable_wait(ok(), cancel, timeout=2) == 7
    assert not cancel.is_set()
