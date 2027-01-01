"""Watching the browser and taking it over, with fake viewers."""

from __future__ import annotations

import asyncio

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from tests.browser_world import SITE, Viewer, build
from web.server.browser import api
from web.server.browser import service as service_module
from web.server.browser.service import Refused

TYPED = "correct-horse&1"


@pytest.fixture
def world(tmp_path, monkeypatch):
    built = build(tmp_path, monkeypatch, "laptop")
    yield built
    built.chat.engine.dispose()


async def settle():
    await asyncio.sleep(0.03)


def start(world, session_id="s1"):
    return world.service.command(session_id, "start", {"url": SITE})


def test_pictures_only_while_somebody_watches(world):
    async def run():
        await start(world)
        assert not world.hub.of("watch")
        a = Viewer(world)
        await settle()
        b = Viewer(world)
        await settle()
        assert world.hub.of("watch") == [{"on": True}]
        assert a.last("state")["url"] == SITE and a.last("control")["who"] is None
        await a.leave()
        assert world.service.live.watched("s1") and world.hub.of("watch") == [{"on": True}]
        await b.leave()
        assert not world.service.live.watched("s1") and world.hub.of("watch")[-1] == {"on": False}

    asyncio.run(run())


def test_viewer_first_browser_later(world):
    async def run():
        viewer = Viewer(world)
        await settle()
        assert viewer.last("state") == {"type": "state", "open": False} and not world.hub.of("watch")
        await start(world)
        assert world.hub.of("watch") == [{"on": True}]
        world.hub.on_event("laptop", "state", {"open": True, "url": SITE})
        await settle()
        assert viewer.last("state")["url"] == SITE
        assert viewer.last("browser.updated")["step"]["kind"] == "act"
        # The connection dropped for a moment.
        world.hub.on_hello("laptop", world.db.runs("s1")[0]["id"])
        await settle()
        assert world.hub.of("watch") == [{"on": True}] * 2
        await viewer.leave()

    asyncio.run(run())


def test_a_slow_viewer_skips_pictures(world):
    async def run():
        await start(world)
        fast, slow = Viewer(world), Viewer(world)
        await settle()
        for number in range(1, 5):
            world.hub.on_picture("laptop", b"%d" % number)
            await settle()
            assert len(world.hub.of("ack")) == number - 1
            await fast.say("next")
            assert len(world.hub.of("ack")) == number
        assert fast.pictures == [b"1", b"2", b"3", b"4"] and slow.pictures == [b"1"]
        await slow.say("next")
        assert slow.pictures == [b"1", b"4"]
        await slow.say("next")
        assert len(world.hub.of("ack")) == 4
        # Somebody who comes later sees the page at once, also when it does not move.
        late = Viewer(world)
        await settle()
        assert late.pictures == [b"4"]
        for viewer in (fast, slow, late):
            await viewer.leave()

    asyncio.run(run())


def test_pictures_stay_with_their_chat(world):
    async def run():
        await start(world)
        viewer = Viewer(world)
        await settle()
        await world.service.close("s1")
        assert viewer.last("state")["open"] is False
        await start(world, "s2")
        world.hub.on_picture("laptop", b"other")
        world.hub.on_event("laptop", "state", {"open": True, "url": "https://other.example.com"})
        await settle()
        assert viewer.pictures == [] and viewer.last("state")["open"] is False
        await viewer.leave()

    asyncio.run(run())


def test_who_may_watch(world, monkeypatch):
    app = FastAPI()
    app.include_router(api.host_router)
    client = TestClient(app)
    monkeypatch.setattr(api, "negotiate_ws", lambda ws: (True, None))
    with client.websocket_connect("/ws/browser/s1") as ws:
        assert ws.receive_json()["open"] is False
    monkeypatch.setattr(api, "session_owned", lambda session_id: session_id != "s1")
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/browser/s1"):
        pass
    monkeypatch.setattr(api, "session_owned", lambda session_id: True)
    monkeypatch.setattr(api, "negotiate_ws", lambda ws: (False, None))
    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/ws/browser/s1"):
        pass


def test_control(world):
    async def run():
        await start(world)
        a, b = Viewer(world), Viewer(world)
        await settle()
        await a.say("input", kind="text", text=TYPED)
        assert not world.hub.of("input")
        await a.say("control.take")
        assert (a.last("control")["who"], b.last("control")["who"]) == ("you", "other")
        await a.say("input", kind="text", text=TYPED, command="close")
        assert world.hub.of("input") == [{"kind": "text", "text": TYPED}]
        await b.say("control.take")
        assert (a.last("control")["who"], b.last("control")["who"]) == ("other", "you")
        await a.say("input", kind="text", text="x")
        await a.say("control.release")
        assert len(world.hub.of("input")) == 1 and world.service.open_browser("s1").controlled
        assert world.hub.of("control") == [{"on": True}]
        # Leaving hands back.
        await b.leave()
        assert a.last("control")["who"] is None and world.hub.of("control")[-1] == {"on": False}
        step = world.db.runs("s1")[0]["steps"][-1]
        assert (step["kind"], step["detail"]) == ("takeover", {"pages": ["https://shop.example.com/account"]})
        assert TYPED not in str(world.db.runs("s1")) + str(a.sent)
        await a.leave()

    asyncio.run(run())


def test_the_agent_waits(world, monkeypatch):
    async def run():
        await start(world)
        viewer = Viewer(world)
        await settle()
        await viewer.say("control.take")
        step = asyncio.create_task(world.service.command("s1", "check", {"kind": "text", "expected": "a"}))
        await settle()
        assert not step.done() and not world.hub.of("check")
        await viewer.say("control.release")
        assert (await step)["ok"]
        assert [item["kind"] for item in world.db.runs("s1")[0]["steps"]] == ["act", "takeover", "check"]
        await viewer.say("control.take")
        monkeypatch.setattr(service_module, "CONTROL_SECONDS", 0.05)
        with pytest.raises(Refused, match="The user has control"):
            await world.service.command("s1", "read", {})
        # The run can still end, and so can the browser.
        monkeypatch.setattr(service_module, "CONTROL_SECONDS", 60)
        waiting = asyncio.create_task(world.service.command("s1", "read", {}))
        await settle()
        await world.service.close("s1")
        with pytest.raises(Refused, match="closed"):
            await waiting
        assert viewer.last("control")["who"] is None
        await viewer.leave()

    asyncio.run(run())


def test_time_with_the_user_does_not_count(world, monkeypatch):
    now = [100.0]
    monkeypatch.setattr(service_module.time, "monotonic", lambda: now[0])

    async def run():
        await start(world)
        await world.service.control("s1", True)
        now[0] += 5000
        await world.service.sweep()
        await world.service.control("s1", False)
        await world.service.sweep()
        assert world.db.runs("s1")[0]["status"] == "running"

    asyncio.run(run())
