"""The live picture of an open browser, and who has control of it.

A picture goes to a viewer only when that viewer has drawn the one before. The machine gets
the go-ahead for the next picture as soon as one viewer has drawn the last. A slow viewer
skips pictures instead of falling behind.
"""

from __future__ import annotations

import asyncio
import json
from typing import TYPE_CHECKING

from starlette.websockets import WebSocket, WebSocketDisconnect

if TYPE_CHECKING:
    from .service import BrowserService

_INPUT = {"kind", "action", "x", "y", "dx", "dy", "button", "clicks", "key", "text"}
_GONE = (RuntimeError, WebSocketDisconnect)


class _Viewer:
    def __init__(self, ws: WebSocket) -> None:
        self.ws = ws
        self.has = 0  # number of the picture it got last
        self.ready = True
        self.wake = asyncio.Event()
        self.lock = asyncio.Lock()

    async def write(self, message: dict) -> None:
        try:
            async with self.lock:
                await self.ws.send_text(json.dumps(message))
        except _GONE:
            pass


class _Room:
    """The viewers of one chat."""

    def __init__(self) -> None:
        self.viewers: list[_Viewer] = []
        self.controller: _Viewer | None = None
        self.number = 0
        self.latest: bytes | None = None
        self.acked = 0
        self.state: dict = {"type": "state", "open": False}


class LiveView:
    def __init__(self, service: BrowserService) -> None:
        self._service = service
        self._rooms: dict[str, _Room] = {}

    def watched(self, session_id: str) -> bool:
        return session_id in self._rooms

    async def _machine(self, session_id: str, command: str, args: dict) -> None:
        held = self._service.open_browser(session_id)
        if held:
            await self._service.hub.tell(held.machine, command, args)

    # -- From the browser ----------------------------------------------------

    async def opened(self, session_id: str) -> None:
        """A browser for this chat. Also after its machine came back."""
        if self.watched(session_id):
            await self._machine(session_id, "watch", {"on": True})

    async def closed(self, session_id: str) -> None:
        room = self._rooms.get(session_id)
        if room is None:
            return
        room.latest, room.controller = None, None
        room.state = {"type": "state", "open": False}
        await self._everybody(room, room.state)
        await self._control_changed(room)

    def picture(self, session_id: str, picture: bytes) -> None:
        room = self._rooms.get(session_id)
        if room is None:
            return
        room.latest = picture
        room.number += 1
        for viewer in room.viewers:
            viewer.wake.set()

    async def tell(self, session_id: str, message: dict) -> None:
        room = self._rooms.get(session_id)
        if room is None:
            return
        if message["type"] == "state":
            room.state = message
        await self._everybody(room, message)

    @staticmethod
    async def _everybody(room: _Room, message: dict) -> None:
        await asyncio.gather(*(viewer.write(message) for viewer in room.viewers))

    async def _control_changed(self, room: _Room) -> None:
        for viewer in list(room.viewers):
            who = None if room.controller is None else "you" if room.controller is viewer else "other"
            await viewer.write({"type": "control", "who": who})

    # -- Viewers -------------------------------------------------------------

    async def serve(self, session_id: str, ws: WebSocket) -> None:
        room = self._rooms.setdefault(session_id, _Room())
        viewer = _Viewer(ws)
        room.viewers.append(viewer)
        if len(room.viewers) == 1:
            await self.opened(session_id)
        held = self._service.open_browser(session_id)
        if held and not room.state["open"]:
            try:
                now = await self._service.hub.send(held.machine, "state", {}, timeout=15)
                if not room.state["open"]:
                    room.state = {**now, "type": "state"}
            except Exception:  # noqa: BLE001 -- the machine is busy or gone, the next event tells
                pass
        await viewer.write(room.state)
        who = None if room.controller is None else "other"
        await viewer.write({"type": "control", "who": who})
        sending = asyncio.create_task(self._pictures(session_id, room, viewer))
        viewer.wake.set()
        try:
            while True:
                await self._read(session_id, room, viewer, json.loads(await ws.receive_text()))
        except (*_GONE, ValueError, KeyError, AttributeError):
            pass
        finally:
            sending.cancel()
            room.viewers.remove(viewer)
            await self._left(session_id, room, viewer)

    async def _left(self, session_id: str, room: _Room, viewer: _Viewer) -> None:
        if room.controller is viewer:
            room.controller = None
            await self._service.control(session_id, False)
            await self._control_changed(room)
        if not room.viewers and self._rooms.get(session_id) is room:
            del self._rooms[session_id]
            await self._machine(session_id, "watch", {"on": False})

    async def _pictures(self, session_id: str, room: _Room, viewer: _Viewer) -> None:
        while True:
            await viewer.wake.wait()
            viewer.wake.clear()
            if not viewer.ready or room.latest is None or viewer.has == room.number:
                continue
            viewer.ready, viewer.has = False, room.number
            try:
                async with viewer.lock:
                    await viewer.ws.send_bytes(room.latest)
            except _GONE:
                return

    async def _read(self, session_id: str, room: _Room, viewer: _Viewer, message: dict) -> None:
        kind = message["type"]
        if kind == "next":
            viewer.ready = True
            if viewer.has == room.number and room.acked != room.number:
                room.acked = room.number
                await self._machine(session_id, "ack", {})
            viewer.wake.set()
        elif kind == "control.take":
            if self._service.open_browser(session_id) and room.controller is not viewer:
                room.controller = viewer
                await self._service.control(session_id, True)
                await self._control_changed(room)
        elif kind == "control.release":
            if room.controller is viewer:
                room.controller = None
                await self._service.control(session_id, False)
                await self._control_changed(room)
        elif kind == "input" and room.controller is viewer:
            held = self._service.open_browser(session_id)
            if held:
                held.touch()
                args = {name: value for name, value in message.items() if name in _INPUT}
                await self._machine(session_id, "input", args)
