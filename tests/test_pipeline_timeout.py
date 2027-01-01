"""The runner ceiling must tell the client why, and stop the worker thread."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import threading

import pytest

import app.config as app_config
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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [({}, 600.0), ({"service": {"run_timeout_seconds": 840}}, 840.0)],
)
def test_run_timeout_comes_from_yaml(monkeypatch, raw, expected):
    monkeypatch.delenv("AGENTFORGE_RUN_TIMEOUT_SECONDS", raising=False)
    monkeypatch.setattr("agentforge.config.load_merged_yaml", lambda *_: raw)
    # The YAML is read at import, so load a second copy of the module.
    spec = importlib.util.spec_from_file_location("app_config_under_test", app_config.__file__)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)

    assert module.settings.run_timeout_seconds == expected
