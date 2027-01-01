"""The browser service with fake machines."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from starlette.websockets import WebSocketDisconnect

from agentforge.browser import BrowserSettings
from tests.sub_agent_world import FakeWS
from web.server import state
from web.server.browser import service as service_module
from web.server.browser.database import BrowserDatabase
from web.server.browser.hub import CommandFailed, HostGone, Hub
from web.server.browser.service import BrowserService
from web.server.database import ChatDatabase
from web.server.queue.store import JobStore

SITE = "https://shop.example.com"


class FakeHub(Hub):
    """Machines whose browser answers at once."""

    def __init__(self, *names):
        super().__init__()
        self.names = list(names)
        self.calls = []
        self.urls = {}
        self.private = {"localhost", "router.example.com"}
        self.answers = {}
        self.gone = set()

    def machines(self):
        return [{"name": name, "os": "x", "browser": "1"} for name in sorted(self.names)]

    def of(self, command):
        return [args for _, name, args in self.calls if name == command]

    async def tell(self, name, command, args):
        self.calls.append((name, command, args))

    async def send(self, name, command, args, *, timeout=60, run_id=None):
        if name not in self.names or command in self.gone:
            raise HostGone("gone")
        self.calls.append((name, command, args))
        await asyncio.sleep(0)
        answer = self.answers.get(command)
        if isinstance(answer, Exception):
            raise answer
        if callable(answer):
            return await answer(args)
        if answer is not None:
            return answer
        if command == "state":
            url = self.urls.get(name)
            return {"open": True, "url": url} if url else {"open": False}
        if command == "classify":
            host, _, port = args["url"].split("//")[-1].split("/")[0].partition(":")
            return {
                "host": host,
                "port": int(port or 80),
                "listed": host in args["allowed"],
                "private": host in self.private,
            }
        if command == "known":
            return True
        if command == "picture":
            return b"\xff\xd8jpeg"
        if command == "open" and args["url"]:
            self.urls[name] = args["url"]
        if command == "act" and args["action"] == "goto":
            self.urls[name] = args["value"]
        if command == "control":
            return {"visited": [] if args["on"] else ["https://shop.example.com/account"]}
        if command == "close":
            self.urls.pop(name, None)
        if command in ("open", "act", "type_secret"):
            return {"url": self.urls.get(name), "changes": []}
        if command == "check":
            return {"ok": args["expected"] != "wrong", "found": "seen", "elapsed_ms": 3}
        if command == "request":
            return {"status": 200, "ok": args["expect_status"] in (0, 200), "body": "{}", "url": args["url"]}
        return "page text" if command == "read" else None


class Viewer:
    """A browser tab with the live view."""

    def __init__(self, world, session_id="s1"):
        self.sent, self.pictures, self.inbox = [], [], asyncio.Queue()
        self.stuck = False
        self.task = asyncio.create_task(world.service.live.serve(session_id, self))

    async def send_text(self, text):
        self.sent.append(json.loads(text))

    async def send_bytes(self, data):
        self.pictures.append(data)

    async def receive_text(self):
        message = await self.inbox.get()
        if message is None:
            raise WebSocketDisconnect(1001)
        return json.dumps(message)

    async def say(self, message_type, **data):
        self.inbox.put_nowait({"type": message_type, **data})
        await asyncio.sleep(0.02)

    async def leave(self):
        self.inbox.put_nowait(None)
        await self.task

    def last(self, kind):
        return next(message for message in reversed(self.sent) if message["type"] == kind)


def failed(text="no such button", bad_call=False):
    return CommandFailed(text, bad_call)


def build(tmp_path, monkeypatch, *machines, **settings):
    chat = ChatDatabase(tmp_path / "chat.db")
    chat.create_tables()
    jobs = JobStore(tmp_path / "jobs.db")
    world = SimpleNamespace(chat=chat, jobs=jobs, sockets={})
    monkeypatch.setattr(state, "active_ws", world.sockets)
    for session_id in ("s1", "s2"):
        chat.create_session(session_id, title=session_id)
        world.sockets[session_id] = FakeWS()
        jobs.create_job(job_id=f"job-{session_id}", session_id=session_id, query="q", mode="custom:browser")
    world.settings = BrowserSettings(enabled=True, **settings)
    monkeypatch.setattr(service_module, "browser_settings", lambda: world.settings)
    monkeypatch.setattr(service_module, "job_store", jobs)
    world.hub = FakeHub(*(machines or ("laptop",)))
    world.db = BrowserDatabase(tmp_path / "chat.db")
    world.pictures = tmp_path / "browser"
    world.service = BrowserService(world.db, chat, world.hub, world.pictures)
    monkeypatch.setattr(service_module, "_service", world.service)
    world.results = lambda session_id="s1": [
        message for message in chat.get_messages(session_id) if message.type == "browser.result"
    ]
    return world


async def allowed(world, session_id, name, args):
    """What the tools do when the user says yes."""
    question = (await world.service.command(session_id, name, dict(args), dry_run=True))["question"]
    return await world.service.command(session_id, name, {**args, "yes": question})
