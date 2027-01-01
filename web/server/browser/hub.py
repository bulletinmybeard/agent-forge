"""The machines that can run the test browser, and the commands sent to them."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import time
from collections.abc import Callable
from typing import Any
from uuid import uuid4

from starlette.websockets import WebSocket, WebSocketDisconnect

logger = logging.getLogger(__name__)

# A machine that is back within this time keeps its browser. The worker uses the same number.
GRACE_SECONDS = 30
# The worker sends a sign of life every 10 seconds.
SILENCE_SECONDS = 30
REPLACED = 4000


class HostGone(Exception):
    """The machine is not connected, or the connection ended before the answer."""


class CommandFailed(Exception):
    def __init__(self, text: str, bad_call: bool = False) -> None:
        super().__init__(text)
        self.bad_call = bad_call


class _Machine:
    def __init__(self, ws: WebSocket, hello: dict) -> None:
        self.ws = ws
        self.name = str(hello["machine"])
        self.instance = str(hello.get("instance") or "")
        self.info = {"name": self.name, "os": str(hello.get("os") or ""), "browser": str(hello.get("browser") or "")}
        self.pending: dict[str, asyncio.Future] = {}
        self.seen = time.monotonic()
        self.lock = asyncio.Lock()

    async def write(self, message: dict) -> None:
        async with self.lock:
            await self.ws.send_text(json.dumps(message))


class Hub:
    def __init__(self) -> None:
        self._machines: dict[str, _Machine] = {}
        self._leaving: dict[str, tuple[str, asyncio.TimerHandle]] = {}
        self.on_hello: Callable[[str, str | None], Any] = lambda _name, _run_id: None
        self.on_lost: Callable[[str], Any] = lambda _name: None
        self.on_event: Callable[[str, str, dict], Any] = lambda _name, _event, _data: None
        self.on_picture: Callable[[str, bytes], Any] = lambda _name, _picture: None

    def machines(self) -> list[dict]:
        return [dict(self._machines[name].info) for name in sorted(self._machines)]

    async def send(self, name: str, command: str, args: dict, *, timeout: float = 60, run_id: str | None = None) -> Any:
        """The answer of the machine. A command is sent once, whatever happens to the connection."""
        machine = self._machines.get(name)
        if machine is None:
            raise HostGone(f"{name} is not connected.")
        key = uuid4().hex
        answer: asyncio.Future = asyncio.get_running_loop().create_future()
        machine.pending[key] = answer
        try:
            await machine.write({"id": key, "command": command, "args": args, "run_id": run_id})
            return await asyncio.wait_for(answer, timeout)
        except asyncio.TimeoutError:
            raise CommandFailed("The browser took too long.") from None
        except (RuntimeError, WebSocketDisconnect):
            raise HostGone(f"The connection to {name} ended.") from None
        finally:
            machine.pending.pop(key, None)

    async def tell(self, name: str, command: str, args: dict) -> None:
        """Without an answer. For input and pictures, where the next one makes up for a lost one."""
        machine = self._machines.get(name)
        if machine is None:
            return
        try:
            await machine.write({"command": command, "args": args})
        except (RuntimeError, WebSocketDisconnect):
            pass

    async def drop(self, name: str, code: int = 1001) -> None:
        machine = self._machines.get(name)
        if machine:
            await self._close(machine, code)

    @staticmethod
    async def _close(machine: _Machine, code: int) -> None:
        try:
            await machine.ws.close(code=code)
        except RuntimeError:
            pass

    async def serve(self, ws: WebSocket) -> None:
        """Runs as long as the machine is connected."""
        machine: _Machine | None = None
        watch: asyncio.Task | None = None
        try:
            hello = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
            machine = _Machine(ws, hello)
            await self._join(machine, hello.get("run_id"))
            watch = asyncio.create_task(self._watch(machine))
            while True:
                message = await ws.receive()
                if message["type"] == "websocket.disconnect":
                    break
                machine.seen = time.monotonic()
                if message.get("bytes"):
                    if self._machines.get(machine.name) is machine:
                        self.on_picture(machine.name, message["bytes"])
                elif message.get("text"):
                    self._read(machine, json.loads(message["text"]))
        except (WebSocketDisconnect, asyncio.TimeoutError, ValueError, KeyError, RuntimeError):
            pass
        finally:
            if watch:
                watch.cancel()
            if machine:
                self._leave(machine)

    async def _join(self, machine: _Machine, run_id: str | None) -> None:
        old = self._machines.get(machine.name)
        instance, timer = self._leaving.pop(machine.name, ("", None))
        if timer:
            timer.cancel()
            if instance != machine.instance:
                self.on_lost(machine.name)
        self._machines[machine.name] = machine
        if old:
            self._fail(old)
            if old.instance != machine.instance:
                self.on_lost(machine.name)
            asyncio.create_task(self._close(old, REPLACED if old.instance != machine.instance else 1001))
        logger.info("browser host connected: %s", machine.name)
        self.on_hello(machine.name, run_id)

    @staticmethod
    def _fail(machine: _Machine) -> None:
        for answer in machine.pending.values():
            if not answer.done():
                answer.set_exception(HostGone(f"The connection to {machine.name} ended."))

    def _leave(self, machine: _Machine) -> None:
        self._fail(machine)
        if self._machines.get(machine.name) is not machine:
            return
        del self._machines[machine.name]
        logger.info("browser host disconnected: %s", machine.name)
        timer = asyncio.get_running_loop().call_later(GRACE_SECONDS, self._lose, machine.name)
        self._leaving[machine.name] = (machine.instance, timer)

    def _lose(self, name: str) -> None:
        self._leaving.pop(name, None)
        self.on_lost(name)

    async def _watch(self, machine: _Machine) -> None:
        while True:
            left = machine.seen + SILENCE_SECONDS - time.monotonic()
            if left <= 0:
                # Closing waits for an answer that a sleeping laptop does not send.
                self._leave(machine)
                await self._close(machine, 1001)
                return
            await asyncio.sleep(left)

    def _read(self, machine: _Machine, message: dict) -> None:
        if message.get("event") == "alive":
            return
        if "event" in message:
            self.on_event(machine.name, str(message["event"]), message.get("data") or {})
            return
        answer = machine.pending.get(str(message.get("id")))
        if answer is None or answer.done():
            return
        if message.get("ok"):
            result = message.get("result")
            if isinstance(result, dict) and "base64" in result:
                result = base64.b64decode(result["base64"])
            answer.set_result(result)
        else:
            answer.set_exception(CommandFailed(str(message.get("error")), bool(message.get("bad_call"))))
