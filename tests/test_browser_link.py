"""The connection between a worker's browser host and the web app, over a real local socket."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

import pytest
import uvicorn
from fastapi import FastAPI

from agentforge.browser import BrowserSettings, client
from agentforge.browser.engine import BadCall, StepFailed
from web.server.browser import api, hub
from web.server.browser.hub import CommandFailed, HostGone, Hub

TOKEN = "made-up-token"
SECRET = "correct-horse&1"


class Engine:
    """Stands in for Chrome."""

    def __init__(self, settings, on_event, on_picture):
        self.settings, self.on_event, self.on_picture = settings, on_event, on_picture
        self.calls, self.isopen, self.gate = [], False, asyncio.Event()

    async def probe(self):
        return "1.0"

    def state(self):
        return {"open": self.isopen}

    async def open(self, **args):
        self.isopen = True
        self.calls.append(("open", args))
        return {"url": args["url"]}

    async def act(self, action, target="", value=""):
        self.calls.append((action, value))
        if action == "wait":
            await self.gate.wait()
        if action == "fail":
            raise StepFailed("no such button")
        if action == "bad":
            raise BadCall("unknown")
        if action == "break":
            raise RuntimeError(f"oops {value}")
        return {"url": "x"}

    async def type_secret(self, target, value, host):
        self.calls.append(("secret", value))

    async def picture(self):
        return b"\xff\xd8jpeg"

    async def close(self):
        self.isopen = False
        self.calls.append(("close",))


class World:
    server: uvicorn.Server

    def __init__(self, port):
        self.port, self.hub, self.engines = port, api.hub, {}
        self.lost, self.events, self.hellos, self.tasks = [], [], [], []
        self.hub.on_lost = self.lost.append
        self.hub.on_event = lambda *event: self.events.append(event)
        self.hub.on_hello = lambda *hello: self.hellos.append(hello)

    def host(self, name, monkeypatch=None, engine=Engine):
        stop = asyncio.Event()

        def make(settings, on_event, on_picture):
            self.engines[name] = engine(settings, on_event, on_picture)
            return self.engines[name]

        settings = BrowserSettings(enabled=True)
        task = asyncio.create_task(client.run_host(settings, stop, name=name, make_engine=make))
        self.tasks.append((task, stop))
        return task, stop

    async def online(self, *names):
        await until(lambda: {m["name"] for m in self.hub.machines()} == set(names))


async def until(true, seconds=5):
    async with asyncio.timeout(seconds):
        while not true():
            await asyncio.sleep(0.01)


@pytest.fixture
def serve(monkeypatch):
    monkeypatch.setenv("AGENTFORGE_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setattr(api, "hub", Hub())
    monkeypatch.setattr(api, "browser_settings", lambda: BrowserSettings(enabled=True))
    monkeypatch.setattr(client, "FIRST_PAUSE", 0.05)
    monkeypatch.setattr(client, "REPLACED_PAUSE", 5)

    @asynccontextmanager
    async def run():
        app = FastAPI()
        app.include_router(api.host_router)
        server = uvicorn.Server(uvicorn.Config(app, port=0, log_level="warning"))
        task = asyncio.create_task(server.serve())
        await until(lambda: server.started)
        port = server.servers[0].sockets[0].getsockname()[1]
        monkeypatch.setenv("AGENTFORGE_WEB_URL", f"http://127.0.0.1:{port}")
        world = World(port)
        world.server = server
        try:
            yield world
        finally:
            for host, stop in world.tasks:
                stop.set()
            await asyncio.wait_for(asyncio.gather(*(t for t, _ in world.tasks), return_exceptions=True), 5)
            server.should_exit = True
            await task

    return run


def test_each_machine_gets_its_own_commands(serve):
    async def run():
        async with serve() as world:
            world.host("laptop")
            world.host("desktop")
            await world.online("laptop", "desktop")
            answers = await asyncio.gather(
                world.hub.send("laptop", "open", {"url": "a"}), world.hub.send("desktop", "open", {"url": "b"})
            )
            assert answers == [{"url": "a"}, {"url": "b"}]
            assert world.engines["laptop"].calls == [("open", {"url": "a"})]
            assert await world.hub.send("laptop", "picture", {}) == b"\xff\xd8jpeg"
            machine = next(m for m in world.hub.machines() if m["name"] == "laptop")
            assert machine["browser"] == "1.0" and machine["os"]
            with pytest.raises(HostGone):
                await world.hub.send("nobody", "open", {})
            world.engines["laptop"].on_event("crashed", {})
            await until(lambda: world.events == [("laptop", "crashed", {})])

    asyncio.run(run())


def test_failures_keep_their_kind(serve, caplog):
    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            with pytest.raises(CommandFailed, match="no such button") as failed:
                await world.hub.send("laptop", "act", {"action": "fail"})
            assert not failed.value.bad_call
            with pytest.raises(CommandFailed) as failed:
                await world.hub.send("laptop", "act", {"action": "bad"})
            assert failed.value.bad_call
            with pytest.raises(CommandFailed) as failed:
                await world.hub.send("laptop", "act", {"action": "break", "value": SECRET})
            assert SECRET not in str(failed.value)
            with pytest.raises(CommandFailed):
                await world.hub.send("laptop", "probe", {})
            await world.hub.send("laptop", "type_secret", {"target": {}, "value": SECRET, "host": "x"})
            assert ("secret", SECRET) in world.engines["laptop"].calls
            with pytest.raises(CommandFailed, match="too long"):
                await world.hub.send("laptop", "act", {"action": "wait"}, timeout=0.1)

    # The debug output of the socket library shows whole messages.
    with caplog.at_level(logging.DEBUG, logger="websockets"), caplog.at_level(logging.DEBUG, logger="agentforge"):
        asyncio.run(run())
    assert SECRET not in caplog.text and TOKEN not in caplog.text


def test_close_overtakes(serve):
    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            first = asyncio.create_task(world.hub.send("laptop", "act", {"action": "wait"}))
            second = asyncio.create_task(world.hub.send("laptop", "act", {"action": "later"}))
            await until(lambda: world.engines["laptop"].calls)
            await asyncio.sleep(0.05)
            await asyncio.wait_for(world.hub.send("laptop", "close", {}), 1)
            for waiting in (first, second):
                with pytest.raises(CommandFailed, match="[Ss]topped"):
                    await waiting
            assert world.engines["laptop"].calls == [("wait", ""), ("close",)]

    asyncio.run(run())


def test_short_drop(serve, monkeypatch):
    monkeypatch.setattr(hub, "GRACE_SECONDS", 1)
    monkeypatch.setattr(client, "GRACE_SECONDS", 1)

    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            await world.hub.send("laptop", "open", {"url": "a"}, run_id="r1")
            engine = world.engines["laptop"]
            waiting = asyncio.create_task(world.hub.send("laptop", "act", {"action": "wait"}))
            await until(lambda: ("wait", "") in engine.calls)
            await world.hub.drop("laptop")
            with pytest.raises(HostGone):
                await waiting
            await world.online("laptop")
            engine.gate.set()
            await asyncio.sleep(1.3)
            assert world.lost == [] and engine.isopen
            assert engine.calls.count(("wait", "")) == 1
            assert world.hellos == [("laptop", None), ("laptop", "r1")]

    asyncio.run(run())


def test_long_drop(serve, monkeypatch):
    monkeypatch.setattr(hub, "GRACE_SECONDS", 0.3)
    monkeypatch.setattr(client, "GRACE_SECONDS", 0.3)
    monkeypatch.setattr(client, "FIRST_PAUSE", 1.0)

    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            await world.hub.send("laptop", "open", {"url": "a"}, run_id="r1")
            await world.hub.drop("laptop")
            await until(lambda: world.lost)
            await until(lambda: not world.engines["laptop"].isopen)
            await world.online("laptop")
            assert world.lost == ["laptop"] and world.hellos[-1] == ("laptop", None)

    asyncio.run(run())


def test_silence_counts_as_gone(serve, monkeypatch):
    monkeypatch.setattr(hub, "SILENCE_SECONDS", 0.3)
    monkeypatch.setattr(hub, "GRACE_SECONDS", 0.1)
    monkeypatch.setattr(client, "ALIVE_SECONDS", 60)
    monkeypatch.setattr(client, "FIRST_PAUSE", 5)

    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            await until(lambda: world.lost == ["laptop"])
            assert world.hub.machines() == []

    asyncio.run(run())


def test_alive_messages_keep_it_online(serve, monkeypatch):
    monkeypatch.setattr(hub, "SILENCE_SECONDS", 0.4)
    monkeypatch.setattr(client, "ALIVE_SECONDS", 0.1)

    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            await asyncio.sleep(1)
            assert len(world.hub.machines()) == 1 and len(world.hellos) == 1

    asyncio.run(run())


def test_same_name_replaces(serve):
    async def run():
        async with serve() as world:
            world.host("laptop")
            await world.online("laptop")
            old = world.engines["laptop"]
            world.host("laptop")
            await until(lambda: len(world.hellos) == 2)
            await asyncio.sleep(0.3)
            assert len(world.hellos) == 2 and world.lost == ["laptop"]
            await world.hub.send("laptop", "open", {"url": "a"})
            assert world.engines["laptop"].calls and old.calls in ([], [("close",)])

    asyncio.run(run())


@pytest.mark.parametrize("case", ["wrong", "missing", "unset", "off"])
def test_refused(serve, monkeypatch, case):
    async def run():
        async with serve() as world:
            monkeypatch.setattr(client, "_token", lambda: {"wrong": "nope", "missing": ""}.get(case, TOKEN))
            if case == "unset":
                monkeypatch.delenv("AGENTFORGE_INTERNAL_TOKEN")
            if case == "off":
                monkeypatch.setattr(api, "browser_settings", lambda: BrowserSettings())
            world.host("laptop")
            await asyncio.sleep(0.4)
            assert world.hellos == [] and world.hub.machines() == []

    asyncio.run(run())


def test_no_chrome(serve, caplog):
    class Without(Engine):
        async def probe(self):
            raise StepFailed("Chrome did not start: not installed")

    async def run():
        async with serve() as world:
            task, _ = world.host("laptop", engine=Without)
            await asyncio.wait_for(task, 2)
            assert world.hellos == []

    asyncio.run(run())
    assert caplog.text.count("not installed") == 1


def test_stop_closes_chrome(serve):
    async def run():
        async with serve() as world:
            task, stop = world.host("laptop")
            await world.online("laptop")
            await world.hub.send("laptop", "open", {"url": "a"})
            stop.set()
            await asyncio.wait_for(task, 2)
            assert world.engines["laptop"].calls[-1] == ("close",)

    asyncio.run(run())
