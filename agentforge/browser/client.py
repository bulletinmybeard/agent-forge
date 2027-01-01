"""The worker's side of ``@browser``: keeps a connection to the web app and runs its commands in Chrome."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import platform
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidHandshake, InvalidURI

from . import BrowserSettings
from .engine import BadCall, BrowserEngine, StepFailed

logger = logging.getLogger(__name__)
# At debug level the library logs whole messages, passwords included.
_quiet = logging.getLogger("agentforge.browser.socket")
_quiet.setLevel(logging.WARNING)

ALIVE_SECONDS = 10
GRACE_SECONDS = 30  # as in web/server/browser/hub.py
FIRST_PAUSE = 1.0
LONGEST_PAUSE = 60.0
REPLACED_PAUSE = 60.0
_REPLACED = 4000
_COMMANDS = {
    "open",
    "act",
    "type_secret",
    "check",
    "request",
    "read",
    "picture",
    "state",
    "approve",
    "control",
    "classify",
    "known",
    "can_login",
    "named",
    "forget_logins",
    "close",
    "stop",
}

_LIVE = {"watch", "ack", "input"}


def _token() -> str:
    return os.environ.get("AGENTFORGE_INTERNAL_TOKEN", "").strip()


def _address() -> str:
    base = os.environ.get("AGENTFORGE_WEB_URL", "http://localhost:8200").rstrip("/")
    return f"ws{base.removeprefix('http')}/internal/browser/host"


class _Host:
    def __init__(self, engine: Any, name: str, version: str) -> None:
        self.engine = engine
        self._hello = {
            "machine": name,
            "instance": uuid4().hex,
            "os": platform.system(),
            "browser": version,
        }
        self._socket: ClientConnection | None = None
        self._run_id: str | None = None
        self._queue: asyncio.Queue[dict] = asyncio.Queue()
        self._live: asyncio.Queue[dict] = asyncio.Queue()
        self._current: asyncio.Task | None = None
        self._sending: set[asyncio.Task] = set()

    # -- Sending -------------------------------------------------------------

    async def _send(self, message: dict | bytes) -> None:
        if self._socket is None:
            return
        try:
            await self._socket.send(message if isinstance(message, bytes) else json.dumps(message))
        except ConnectionClosed:
            pass

    def emit(self, name: str, data: dict) -> None:
        task = asyncio.ensure_future(self._send({"event": name, "data": data}))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    def show(self, picture: bytes) -> None:
        task = asyncio.ensure_future(self._send(picture))
        self._sending.add(task)
        task.add_done_callback(self._sending.discard)

    async def _alive(self) -> None:
        while True:
            await asyncio.sleep(ALIVE_SECONDS)
            await self._send({"event": "alive"})

    # -- Commands ------------------------------------------------------------

    async def _run(self, command: str, args: dict) -> Any:
        if command not in _COMMANDS:
            raise BadCall(f"Unknown command {command}.")
        if command == "stop":
            return None
        result = getattr(self.engine, command)(**args)
        if asyncio.iscoroutine(result):
            result = await result
        return {"base64": base64.b64encode(result).decode()} if isinstance(result, bytes) else result

    async def _answer(self, message: dict) -> None:
        key = message.get("id")
        try:
            result = await self._run(str(message.get("command")), message.get("args") or {})
        except asyncio.CancelledError:
            await self._send({"id": key, "ok": False, "error": "Stopped."})
            return
        except StepFailed as exc:
            await self._send({"id": key, "ok": False, "error": str(exc), "bad_call": isinstance(exc, BadCall)})
            return
        except Exception as exc:  # noqa: BLE001 -- the text may hold what was typed
            logger.warning("browser command %s failed: %s", message.get("command"), type(exc).__name__)
            await self._send({"id": key, "ok": False, "error": f"The step failed ({type(exc).__name__})."})
            return
        if self.engine.state()["open"]:
            self._run_id = message.get("run_id") or self._run_id
        else:
            self._run_id = None
        await self._send({"id": key, "ok": True, "result": result})

    async def work(self) -> None:
        """One command after another."""
        while True:
            message = await self._queue.get()
            self._current = asyncio.create_task(self._answer(message))
            await asyncio.wait([self._current])

    async def work_live(self) -> None:
        """Pictures and the user's input. Not behind the steps, which can take long."""
        while True:
            message = await self._live.get()
            try:
                await getattr(self.engine, message["command"])(**(message.get("args") or {}))
            except Exception as exc:  # noqa: BLE001 -- the text may hold what was typed
                logger.info("live %s failed: %s", message["command"], type(exc).__name__)

    async def _receive(self, message: dict) -> None:
        if message.get("command") in _LIVE:
            self._live.put_nowait(message)
            return
        if message.get("command") in ("stop", "close"):
            while not self._queue.empty():
                waiting = self._queue.get_nowait()
                await self._send({"id": waiting.get("id"), "ok": False, "error": "Stopped."})
            if self._current and not self._current.done():
                self._current.cancel()
        self._queue.put_nowait(message)

    # -- Connection ----------------------------------------------------------

    async def serve(self) -> int | None:
        """One connection. Returns its close code."""
        headers = {"X-Internal-Token": _token()}
        async with connect(
            _address(),
            additional_headers=headers,
            max_size=8 * 1024 * 1024,
            ping_interval=10,
            ping_timeout=20,
            close_timeout=2,
            logger=_quiet,
        ) as socket:
            await socket.send(json.dumps({**self._hello, "run_id": self._run_id}))
            self._socket = socket
            alive = asyncio.create_task(self._alive())
            try:
                async for text in socket:
                    await self._receive(json.loads(text))
            except ConnectionClosed:
                pass
            finally:
                self._socket = None
                alive.cancel()
        return socket.close_code

    async def forget(self) -> None:
        """The web app has given up on this browser by now."""
        await asyncio.sleep(GRACE_SECONDS)
        self._run_id = None
        if self.engine.state()["open"]:
            logger.info("no connection to the web app, closing the test browser")
            await self.engine.close()

    async def keep_connected(self) -> None:
        pause, said = FIRST_PAUSE, ""
        forgetting: asyncio.Task | None = None
        try:
            while True:
                code = None
                try:
                    code = await self._serve_and_keep(forgetting)
                    pause, said = FIRST_PAUSE, ""
                except (OSError, InvalidHandshake, InvalidURI, asyncio.TimeoutError) as exc:
                    if str(exc) != said:
                        said = str(exc)
                        logger.warning("browser host cannot connect: %s", exc)
                if forgetting is None or forgetting.done():
                    forgetting = asyncio.create_task(self.forget())
                await asyncio.sleep(REPLACED_PAUSE if code == _REPLACED else pause)
                pause = min(pause * 2, LONGEST_PAUSE)
        finally:
            if forgetting:
                forgetting.cancel()

    async def _serve_and_keep(self, forgetting: asyncio.Task | None) -> int | None:
        serving = asyncio.create_task(self.serve())
        try:
            while not serving.done():
                if self._socket is not None:
                    if forgetting:
                        forgetting.cancel()
                    break
                await asyncio.wait([serving], timeout=0.05)
            return await serving
        finally:
            serving.cancel()


async def run_host(
    settings: BrowserSettings,
    stop: asyncio.Event,
    *,
    name: str = "",
    make_engine: Callable[..., Any] = BrowserEngine,
) -> None:
    """Offer this machine's Chrome to the web app until *stop* is set."""
    host: _Host | None = None
    engine = make_engine(
        settings, lambda event, data: host and host.emit(event, data), lambda picture: host and host.show(picture)
    )
    try:
        version = await engine.probe()
    except StepFailed as exc:
        logger.warning("@browser is not available on this machine. %s", exc)
        return
    host = _Host(engine, name or platform.node().removesuffix(".local") or "worker", version)
    tasks = [asyncio.create_task(work) for work in (host.work(), host.work_live(), host.keep_connected())]
    stopping = asyncio.create_task(stop.wait())
    try:
        await asyncio.wait([stopping, *tasks], return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in (*tasks, stopping):
            task.cancel()
        await asyncio.gather(*tasks, stopping, return_exceptions=True)
        await engine.close()
