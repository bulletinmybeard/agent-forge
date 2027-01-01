"""Browser runs: which chat holds which machine, what the user allowed, and the verdict.

Runs in the web process. The state in memory is about open browsers only, everything worth
keeping is in ``BrowserDatabase``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from agentforge.browser import BROKEN_CONTROL, browser_settings
from agentforge.browser.addresses import named_addresses
from agentforge.browser.credentials import (
    NO_RESET,
    asked_for_reset,
    is_reset_address,
    names_file,
    sent_logins,
    typed_by_user,
)
from web.server import protocol, state
from web.server.queue.store import job_store

from .database import BrowserDatabase, counted_checks, is_check, is_next_case, unchecked_values
from .export import DEFAULT_SIZE, plan, target_of, usable
from .hub import CommandFailed, HostGone, Hub
from .live import LiveView

logger = logging.getLogger(__name__)

SWEEP_SECONDS = 5
ADOPT_SECONDS = 60  # for a machine to come back after a restart of the web app
SECRET_SECONDS = 290
CONTROL_SECONDS = 300
MAX_DEAD_ENDS = 8
_DEAD_END = (
    f"Not done. {MAX_DEAD_ENDS} steps of this run did not work. Do not look any further. "
    "Call browser_finish and report what you have found."
)
NO_MACHINE = "No machine with Chrome is online. The user has to start the local worker."
# These touch the page. The rest only looks or moves around.
_TOUCHING = ("click", "fill", "select", "upload", "check", "press")


# What a test needs to find the same thing again, and what happened to the tab.
_FOR_A_TEST = ("stable", "control", "tab", "chooser")


class Refused(Exception):
    """Not done. The text is for the model."""


_REF = re.compile(r"(?:f\d+)?e\d+")


def _sent(args: dict) -> dict:
    return {key: args[key] for key in ("url", "headers", "body")}


def numbered_target(target: Any) -> Any:
    """Models write a number in many ways: {"ref": "e12"}, the same as text, or only e12."""
    if isinstance(target, str) and target.strip().startswith("{"):
        try:
            target = json.loads(target)
        except ValueError:
            return target
    number = target.get("ref") if isinstance(target, dict) else target
    number = str(number or "").strip().removeprefix("ref=").strip("[]")
    return {"ref": number} if _REF.fullmatch(number) or (isinstance(target, dict) and "ref" in target) else target


def _wanted(args: dict) -> dict:
    return {key: args.get(key) or "" for key in ("kind", "target", "expected")}


@dataclass
class OpenBrowser:
    """A machine that a chat holds, from the first page until the browser closes."""

    session_id: str
    machine: str
    run_id: str | None = None  # the running one
    last_run_id: str | None = None
    job_id: str | None = None
    stopped_job: str | None = None  # the user stopped this one, it gets no new run
    dead_ends: int = 0  # steps that did not work, and failed checks that were repeated, in this job
    broken: int = 0  # tries at a control that is known to be broken, in this job
    failed_checks: list[dict] = field(default_factory=list)
    login_tried: bool = False  # a password was entered since this browser was opened
    asked: bool = False  # whether the run was sent back once for values without a check
    allowed: set[tuple[str, bool]] = field(default_factory=set)  # host (private: with port), private
    started: float = 0.0
    paused: float = 0.0
    waiting_since: float | None = None
    used: float = field(default_factory=time.monotonic)
    controlled: bool = False
    handed_back: asyncio.Event = field(default_factory=asyncio.Event)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def wait(self) -> None:
        """The clock of the run stands still while something waits for the user."""
        if self.waiting_since is None:
            self.waiting_since = time.monotonic()

    def go_on(self) -> None:
        if self.waiting_since is not None:
            self.paused += time.monotonic() - self.waiting_since
            self.waiting_since = None
        self.used = time.monotonic()

    def touch(self) -> None:
        self.used = time.monotonic()

    def running_for(self) -> float:
        now = self.waiting_since if self.waiting_since is not None else time.monotonic()
        return now - self.started - self.paused


class BrowserService:
    def __init__(self, db: BrowserDatabase, chat: Any, hub: Hub, pictures: Path) -> None:
        self.db, self.chat, self.hub, self.pictures = db, chat, hub, pictures
        self._open: dict[str, OpenBrowser] = {}
        self._preferred: dict[str, str] = {}
        self._replays: set[str] = set()  # runs that repeat the steps of another one
        self._tasks: set[asyncio.Task] = set()
        self._born = time.monotonic()
        self._loop: asyncio.AbstractEventLoop | None = None
        self.live = LiveView(self)
        hub.on_hello = self._hello
        hub.on_lost = lambda name: self._later(self._machine_lost(name))
        hub.on_event = self._event
        hub.on_picture = self._pictured

    def _later(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    # -- Machines ------------------------------------------------------------

    def held_by(self, machine: str) -> OpenBrowser | None:
        return next((item for item in self._open.values() if item.machine == machine), None)

    def open_browser(self, session_id: str) -> OpenBrowser | None:
        return self._open.get(session_id)

    def prefer_machine(self, session_id: str, name: str) -> None:
        self._preferred[session_id] = name

    def _gives_way(self, machine: str, session_id: str) -> bool:
        """True when nobody holds the machine, or another chat of the same user is done with it."""
        held = self.held_by(machine)
        if held is None:
            return True
        if held.run_id is not None or held.controlled or held.lock.locked():
            return False
        return self.chat.get_session_owner(held.session_id) == self.chat.get_session_owner(session_id)

    def _pick(self, session_id: str) -> str:
        online = [machine["name"] for machine in self.hub.machines()]
        if not online:
            raise Refused(NO_MACHINE)
        wanted = self._preferred.get(session_id)
        if wanted in online:
            if not self._gives_way(wanted, session_id):
                raise Refused(f"The browser on {wanted} is in use by another chat. The user can close it there.")
            return wanted
        free = [name for name in online if not self.held_by(name)] or [
            name for name in online if self._gives_way(name, session_id)
        ]
        if not free:
            raise Refused(f"The browser on {online[0]} is in use by another chat. The user can close it there.")
        last = self.db.last_machine()
        return last if last in free else free[0]

    def _hello(self, machine: str, run_id: str | None) -> None:
        held = self.held_by(machine)
        if held:
            if run_id is None:
                self._later(self._gone(held))
            else:
                self._later(self.live.opened(held.session_id))
            return
        run = self.db.run(run_id) if run_id else None
        if run_id is None:
            return
        if run is None or run["session_id"] in self._open:
            self._later(self._send(machine, "close", {}))
            return
        # The web app was restarted. What the user allowed is forgotten, so it asks again.
        running = run["id"] if run["status"] == "running" else None
        job = job_store.get_active_job(run["session_id"])
        self._open[run["session_id"]] = OpenBrowser(
            run["session_id"],
            machine,
            run_id=running,
            last_run_id=run["id"],
            job_id=job.job_id if job else None,
            started=time.monotonic(),
        )
        self._later(self.live.opened(run["session_id"]))

    async def _send(self, machine: str, command: str, args: dict) -> None:
        try:
            await self.hub.send(machine, command, args, timeout=15)
        except (HostGone, CommandFailed):
            pass

    def _event(self, machine: str, event: str, data: dict) -> None:
        held = self.held_by(machine)
        if held and event == "crashed":
            self._later(self._gone(held))
        elif held and event in ("state", "refused"):
            self._later(self.live.tell(held.session_id, {**data, "type": event}))

    def _pictured(self, machine: str, picture: bytes) -> None:
        held = self.held_by(machine)
        if held:
            self.live.picture(held.session_id, picture)

    async def _machine_lost(self, machine: str) -> None:
        held = self.held_by(machine)
        if held:
            await self._gone(held)

    async def _gone(self, held: OpenBrowser) -> None:
        if self._open.get(held.session_id) is not held:
            return
        del self._open[held.session_id]
        await self._finish(held, ended="lost")
        await self._closed(held)
        # A crashed Chrome, or one that a dropped command still opened.
        if self.held_by(held.machine) is None:
            await self._send(held.machine, "close", {})

    async def _closed(self, held: OpenBrowser) -> None:
        held.controlled = False
        held.handed_back.set()
        await self.live.closed(held.session_id)
        await self._tell(held.session_id, protocol.browser_updated(held.last_run_id or "", "closed"))

    # -- What the user allowed -----------------------------------------------

    async def _refuse_guess(self, held: OpenBrowser, name: str, args: dict) -> None:
        """Only addresses that the site showed or the user named. Trying out others is probing."""
        if name == "request" or (name == "start" and held.last_run_id):
            url = str(args.get("url") or "")
        elif name == "act" and args.get("action") == "goto":
            url = str(args.get("value") or args.get("target") or "")
        else:
            return
        if not url:
            return
        method = str(args.get("method") or "GET").upper() if name == "request" else "GET"
        wanted = {"method": method, "url": url, "named": self._named(held.session_id), "start": name == "start"}
        if not await self._command(held, held.machine, "known", wanted):
            raise Refused(
                f"Not done. {method} {url} looks made up: no page of this run links to it or uses it, and the user did "
                "not name it. Do not try others. Use the links and buttons of the site. What cannot be reached that "
                "way is not tested. Say so in the answer."
            )

    def _written(self, session_id: str) -> list[str]:
        """What the user wrote in this chat."""
        job = job_store.get_active_job(session_id)
        texts = [
            str(message.content or "") for message in self.chat.get_messages(session_id) if message.type == "query"
        ]
        return [*texts, job.query if job else ""]

    def _named(self, session_id: str) -> list[str]:
        """Addresses in what the user wrote in this chat."""
        return named_addresses("\n".join(self._written(session_id)))

    def _no_reset(self, held: OpenBrowser) -> bool:
        """After a login was tried, unless the user asked for the reset in this prompt."""
        job = job_store.get_active_job(held.session_id)
        return held.login_tried and not asked_for_reset(job.query if job else "")

    def _refuse_login(self, held: OpenBrowser, name: str, args: dict) -> None:
        """No made-up login in an address or a request, and no address of a password reset."""
        if name == "act" and args.get("action") == "goto":
            url = str(args.get("value") or args.get("target") or "")
        elif name in ("start", "request"):
            url = str(args.get("url") or "")
        else:
            return
        sent = name == "request"
        logins = sent_logins(
            url, (args.get("headers") or {}) if sent else {}, str(args.get("body") or "") if sent else ""
        )
        texts = self._written(held.session_id)
        if not all(typed_by_user(value, texts) for value in logins):
            raise Refused(
                "Not done. This holds a user name or password that the user did not give you. Never make one up. "
                "Sign in through the page, with browser_secret for each field. The user types it."
            )
        if is_reset_address(url) and self._no_reset(held):
            raise Refused(NO_RESET)

    async def _question(self, held: OpenBrowser | None, machine: str, name: str, args: dict) -> dict | None:
        """The host a yes is missing for, or None."""
        action = str(args.get("action") or "")
        touches = name == "secret" or (name == "act" and action in _TOUCHING)
        url = ""
        if name == "start":
            url = str(args.get("url") or "")
        elif name == "act" and action == "goto":
            url = str(args.get("value") or args.get("target") or "")
        elif name == "request":
            url = str(args.get("url") or "")
            touches = str(args.get("method") or "GET").upper() not in ("GET", "HEAD", "OPTIONS")
        elif not touches:
            return None
        if not url or url.startswith("/"):
            url = (await self._command(held, machine, "state", {})).get("url") or ""
            if not urlsplit(url).hostname:
                raise Refused("No page is open. Use browser_start.")
        allowed = list(browser_settings().allowed_hosts)
        rule = await self._command(held, machine, "classify", {"url": url, "allowed": allowed})
        if rule["listed"] or not (rule["private"] or touches):
            return None
        # Behind another port of a private host is another program.
        host = f"{rule['host']}:{rule['port']}" if rule["private"] else rule["host"]
        if held and ((host, rule["private"]) in held.allowed):
            return None
        return {"host": host, "private": rule["private"], "touches": touches}

    async def _command(
        self, held: OpenBrowser | None, machine: str, command: str, args: dict, *, timeout: float = 60
    ) -> Any:
        try:
            return await self.hub.send(
                machine, command, args, timeout=timeout, run_id=held.last_run_id if held else None
            )
        except CommandFailed as exc:
            if exc.bad_call or command in ("state", "classify", "known"):
                raise Refused(str(exc)) from None
            raise

    # -- Commands of the tools -----------------------------------------------

    async def command(
        self, session_id: str, name: str, args: dict, *, dry_run: bool = False, replay: bool = False
    ) -> dict:
        """Run a tool's command. With *dry_run* only say which question the user has to answer first.

        *replay* is for steps that the user picked from an earlier run.
        """
        if not browser_settings().enabled:
            raise Refused("@browser is switched off.")
        yes = args.pop("yes", None)
        held = self._open.get(session_id)
        if held is None and name != "start":
            if name == "finish":
                raise Refused("No run is open.")
            raise Refused("No page is open. Use browser_start.")
        try:
            machine = held.machine if held else self._pick(session_id)
            if held is None and not dry_run:
                # Taken before the first await, so that no other chat gets it.
                before = self.held_by(machine)
                if before:
                    del self._open[before.session_id]
                held = self._open[session_id] = OpenBrowser(session_id, machine)
                if before:
                    async with held.lock:
                        await self._send(machine, "close", {})
                        await self._closed(before)
                await self.live.opened(session_id)
            if held is None:
                return {"question": await self._question(None, machine, name, args)}
            async with held.lock:
                if held.run_id in self._replays and not replay:
                    # A new prompt is worth more than the rest of a replay.
                    await self._finish(held, ended="stopped")
                return await self._locked(held, name, args, yes, dry_run, replay)
        except HostGone:
            if held and held.run_id is None and held.last_run_id is None:
                self._open.pop(session_id, None)
            raise Refused(
                f"The connection to {machine} ended. It is not known whether the last step was carried out. "
                "Do not repeat it blindly."
            ) from None
        except Refused:
            if held and held.last_run_id is None and self._open.get(session_id) is held:
                del self._open[session_id]
            raise

    async def _until_handed_back(self, held: OpenBrowser) -> None:
        held.wait()
        try:
            await asyncio.wait_for(held.handed_back.wait(), CONTROL_SECONDS)
        except asyncio.TimeoutError:
            raise Refused("The user has control of the browser. End your turn and say so.") from None

    async def control(self, session_id: str, on: bool) -> None:
        """The user takes over, or hands back."""
        held = self._open.get(session_id)
        if held is None or held.controlled == on:
            return
        held.controlled = on
        if on:
            held.handed_back.clear()
            held.wait()
            await self._send(held.machine, "control", {"on": True})
            return
        started = time.monotonic()
        try:
            visited = (await self.hub.send(held.machine, "control", {"on": False}, timeout=15) or {}).get("visited", [])
        except (HostGone, CommandFailed):
            visited = []
        if held.run_id:
            step = self._keep(held, "takeover", {"pages": visited}, True, visited[-1] if visited else "", started, 0)
            await self._tell(session_id, protocol.browser_updated(held.run_id, "running", self._shown(step)))
        if not held.controlled:
            held.go_on()
            held.handed_back.set()

    async def _locked(
        self, held: OpenBrowser, name: str, args: dict, yes: dict | None, dry_run: bool, replay: bool = False
    ) -> dict:
        if held.controlled and name != "finish":
            await self._until_handed_back(held)
        if self._open.get(held.session_id) is not held:
            raise Refused("The browser was closed.")
        held.go_on()
        if not replay:
            self._refuse_login(held, name, args)
            await self._refuse_guess(held, name, args)
        question = await self._question(held, held.machine, name, args)
        if dry_run:
            if question:
                held.wait()
            return {"question": question}
        if question:
            if not yes or (yes.get("host"), yes.get("private")) != (question["host"], question["private"]):
                raise Refused(f"Not done. The user has not allowed this for {question['host']}. Try the step again.")
            held.allowed.add((question["host"], question["private"]))
            if question["private"]:
                await self._command(held, held.machine, "approve", {"host": question["host"].rpartition(":")[0]})
        job = job_store.get_active_job(held.session_id)
        if held.run_id is None and job and job.job_id == held.stopped_job:
            raise Refused("The run was stopped. End your turn and say so.")
        if max(held.dead_ends, held.broken) >= MAX_DEAD_ENDS and job and job.job_id == held.job_id:
            if name in ("start", "act", "secret", "request") or (
                name == "check" and _wanted(args) in held.failed_checks
            ):
                raise Refused(_DEAD_END)
        if name == "start":
            return await self._start(held, args)
        if name == "read":
            return await self._read(held, args)
        if held.run_id is None:
            if name == "finish":
                raise Refused("No run is open.")
            # Going on in the open page with a new prompt.
            await self._new_run(held, (await self._command(held, held.machine, "state", {})).get("url") or "")
            await self._command(held, held.machine, "open", {"url": "", "fresh": False})
        handlers: dict[str, Any] = {
            "act": self._act,
            "secret": self._secret,
            "check": self._check,
            "request": self._request,
        }
        if name == "finish":
            before = self.db.run(held.run_id)
            unchecked = unchecked_values(before["steps"]) if before else []
            # After too many dead ends nothing could be entered again.
            able = not held.controlled and max(held.dead_ends, held.broken) < MAX_DEAD_ENDS
            if unchecked and able and not held.asked:
                held.asked = True
                return {"unchecked": unchecked}
            run = await self._finish(held, summary=str(args.get("summary") or ""))
            return {**self._outcome(run), "unchecked": unchecked} if run else {}
        if name not in handlers:
            raise Refused("Unknown command.")
        return await handlers[name](held, args)

    async def _new_run(self, held: OpenBrowser, url: str, replay: bool = False) -> None:
        await self._finish(held)
        run = self.db.create_run(held.session_id, held.machine, url)
        job = job_store.get_active_job(held.session_id)
        held.run_id = held.last_run_id = run["id"]
        job_id = job.job_id if job else None
        if job_id != held.job_id:
            held.dead_ends = held.broken = 0
        if job_id != held.job_id or replay:
            await self._command(held, held.machine, "forget_logins", {})
        held.job_id, held.failed_checks, held.asked = job_id, [], False
        held.started, held.paused, held.waiting_since = time.monotonic(), 0.0, None
        if replay:
            self._replays.add(run["id"])
        await self._tell(held.session_id, protocol.browser_updated(run["id"], "running"))

    async def _start(self, held: OpenBrowser, args: dict) -> dict:
        url = str(args.get("url") or "")
        replay_of = str(args.get("replay_of") or "")
        await self._new_run(held, url, bool(replay_of))
        wanted = {
            "url": url,
            "fresh": bool(args.get("fresh", True)),
            "width": args.get("width") or 1280,
            "height": args.get("height") or 800,
        }
        detail = {"action": "open", "target": url}
        if not wanted["fresh"]:
            detail["fresh"] = False
        if (wanted["width"], wanted["height"]) != DEFAULT_SIZE:
            detail |= {"width": wanted["width"], "height": wanted["height"]}
        if replay_of:
            detail["replay_of"] = replay_of
        return await self._do(held, "act", detail, "open", wanted)

    async def _do(
        self, held: OpenBrowser, kind: str, detail: dict, command: str, args: dict, *, typed: str = ""
    ) -> dict:
        """Send the command and keep it as a step, whatever comes of it.

        *typed* is kept only when it did not go into a password field.
        """
        started = time.monotonic()
        text, result = "", {}
        try:
            result = await self._command(held, held.machine, command, args) or {}
        except CommandFailed as exc:
            text = str(exc)
        except HostGone:
            self._keep(held, kind, {**detail, "error": "The connection ended."}, False, "", started)
            raise
        ok = not text and result.get("ok", True)
        if text:
            detail = {**detail, "error": text}
        elif "found" in result:
            detail = {**detail, "found": result["found"]}
            if result.get("no_target"):
                detail["no_target"] = True
        elif typed and not result.get("password"):
            detail = {**detail, "value": typed}
        if result.get("password"):
            detail = {**detail, "password": True}
        if result.get("password") or command == "type_secret" or (command == "request" and sent_logins(**_sent(args))):
            held.login_tried = True
        detail = {**detail, **{key: result[key] for key in _FOR_A_TEST if result.get(key)}}
        if self._open.get(held.session_id) is not held or held.run_id is None:
            raise Refused("The run was stopped.")
        step = self._keep(held, kind, detail, bool(ok), result.get("url") or "", started, result.get("elapsed_ms"))
        if not ok:
            if BROKEN_CONTROL in text:
                held.broken += 1
            elif not is_check(step):
                held.dead_ends += 1
            elif kind == "check":
                held.dead_ends += args in held.failed_checks
                held.failed_checks.append(args)
        if not ok or kind == "check":
            await self._picture(held, step)
        await self._tell(held.session_id, protocol.browser_updated(held.run_id or "", "running", self._shown(step)))
        return {**result, "error": text} if text else result

    def _keep(
        self, held: OpenBrowser, kind: str, detail: dict, ok: bool, url: str, started: float, elapsed: int | None = None
    ) -> dict:
        assert held.run_id is not None
        elapsed = round((time.monotonic() - started) * 1000) if elapsed is None else elapsed
        held.used = time.monotonic()
        return self.db.add_step(held.run_id, kind=kind, detail=detail, ok=ok, url=url, elapsed_ms=elapsed)

    async def _named_target(self, held: OpenBrowser, target: Any, *, gone: bool = False) -> Any:
        """A number says nothing in the list of steps, so the engine adds the name. An unknown one is refused."""
        target = numbered_target(target)
        if not isinstance(target, dict) or "ref" not in target:
            return target
        return await self._command(held, held.machine, "named", {"target": target, "gone": gone}) or target

    async def _act(self, held: OpenBrowser, args: dict) -> dict:
        action, value = str(args.get("action") or ""), str(args.get("value") or "")
        target = args.get("target") or ""
        if action not in ("goto", "back"):
            target = await self._named_target(held, target)
        wanted = {"action": action, "target": target, "value": value}
        expect = str(args.get("expect") or "")[:300]
        if action in ("fill", "select") and not expect:
            run = self.db.run(held.run_id or "")
            if run and is_next_case(run["steps"], target, value):
                raise Refused(
                    "Not done. This is the next case for this field. Repeat the step and say in expect what the page "
                    "has to show for it, in your own words, from what you know. Decide that before you see the result."
                )
        if action in _TOUCHING:
            wanted["host"] = await self._host(held)
            by_user = {"fill": typed_by_user, "upload": names_file}.get(action)
            wanted["by_user"] = bool(by_user and by_user(value, self._written(held.session_id)))
            wanted["no_reset"] = self._no_reset(held)
        detail = {key: wanted[key] for key in ("action", "target", "value") if wanted[key]}
        typed = ""
        if action == "fill":
            typed = detail.pop("value", "")
        if expect:
            detail["expect"] = expect
        result = await self._do(held, "act", detail, "act", wanted, typed=typed)
        return {**result, "expect": expect} if expect else result

    async def _host(self, held: OpenBrowser) -> str:
        now = await self._command(held, held.machine, "state", {})
        return urlsplit(now.get("url") or "").hostname or ""

    async def _check(self, held: OpenBrowser, args: dict) -> dict:
        wanted = _wanted(args)
        wanted["target"] = await self._named_target(held, wanted["target"], gone=wanted["kind"] == "hidden")
        detail = {key: value for key, value in wanted.items() if value}
        return await self._do(held, "check", detail, "check", wanted)

    async def _request(self, held: OpenBrowser, args: dict) -> dict:
        wanted = {
            "method": str(args.get("method") or "GET"),
            "url": str(args.get("url") or ""),
            "headers": args.get("headers") or {},
            "body": str(args.get("body") or ""),
            "expect_status": int(args.get("expect_status") or 0),
        }
        # Headers and body can hold a token.
        detail = {key: wanted[key] for key in ("method", "url", "expect_status") if wanted[key]}
        detail["sent"] = [key for key in ("headers", "body") if wanted[key]]
        return await self._do(held, "request", detail, "request", wanted)

    async def _read(self, held: OpenBrowser, args: dict) -> dict:
        try:
            text = await self._command(held, held.machine, "read", {"what": args.get("what") or "page"})
        except CommandFailed as exc:
            return {"error": str(exc)}
        return {"text": text}

    async def _secret(self, held: OpenBrowser, args: dict) -> dict:
        label = str(args.get("label") or "Password")[:80]
        target = await self._named_target(held, args.get("target") or "")
        now = urlsplit((await self._command(held, held.machine, "state", {})).get("url") or "")
        host, no_reset = now.hostname or "", self._no_reset(held)
        if no_reset and is_reset_address(now.geturl()):
            raise Refused(NO_RESET)
        try:
            await self._command(held, held.machine, "can_login", {"target": target})
        except CommandFailed as exc:
            return {"error": str(exc)}
        request_id = f"sr_{uuid4().hex[:8]}"
        asked = await self._to_chat(
            held.session_id, protocol.secret_request(request_id, "browser", f"{label} for {host} (@browser)")
        )
        if not asked:
            raise Refused("The chat is not open anywhere, so nobody could enter it.")
        held.wait()
        try:
            answer = await self._secret_answer(held, request_id)
        finally:
            held.go_on()
        if self._open.get(held.session_id) is not held or held.run_id is None:
            raise Refused("The run was stopped.")
        if not answer:
            return {"cancelled": True}
        detail = {"target": target, "label": label, "host": host, "value": "(secret)"}
        wanted = {"target": target, "value": answer, "host": host, "no_reset": no_reset}
        return await self._do(held, "secret", detail, "type_secret", wanted)

    async def _secret_answer(self, held: OpenBrowser, request_id: str) -> str:
        key = f"{held.session_id}:{request_id}"
        deadline = time.monotonic() + SECRET_SECONDS
        while time.monotonic() < deadline and held.run_id:
            answer = state.secret_responses.pop(key, None)
            if answer is not None:
                return "" if answer.get("cancelled") else str(answer.get("value") or "")
            await asyncio.sleep(0.2)
        return ""

    # -- Pictures ------------------------------------------------------------

    async def _picture(self, held: OpenBrowser, step: dict) -> None:
        try:
            picture = await self.hub.send(held.machine, "picture", {}, timeout=15, run_id=held.last_run_id)
        except (HostGone, CommandFailed):
            return
        path = self.pictures / step["run_id"] / f"{step['number']}.jpg"
        await asyncio.to_thread(_write, path, picture)
        step["picture"] = path.name
        self.db.set_picture(step["id"], path.name)

    def picture_path(self, session_id: str, step_id: str) -> Path | None:
        """Found through the step's row, so the address cannot name another file."""
        step = self.db.step(step_id)
        run = self.db.run(step["run_id"]) if step and step["picture"] else None
        if step is None or run is None or run["session_id"] != session_id:
            return None
        path = self.pictures / run["id"] / step["picture"]
        return path if path.is_file() else None

    # -- Replay --------------------------------------------------------------

    def _is_replay(self, run: dict) -> bool:
        return run["id"] in self._replays or any(step["detail"].get("replay_of") for step in run["steps"][:1])

    def done_run(self, session_id: str, run_id: str) -> dict:
        run = self.db.run(run_id)
        if run is None or run["session_id"] != session_id or run["status"] != "done":
            raise Refused("There is no such finished run.")
        return run

    async def replay(
        self, session_id: str, run_id: str, step_ids: list[str], passwords: dict, allowed: list[str], *, go: bool
    ) -> dict:
        """Do the ticked steps again in a fresh browser. Without *go* only say what it needs from the user."""
        run = self.done_run(session_id, run_id)
        if job_store.get_active_job(session_id):
            raise Refused("The agent is still working in this chat.")
        held = self._open.get(session_id)
        if held and (held.run_id or held.controlled or held.lock.locked()):
            raise Refused("The browser is still in use.")
        made = plan(run, step_ids)
        steps = [item for item in made.steps if item["do"] != "todo"]
        if not steps:
            raise Refused("No step is ticked.")
        machine = held.machine if held else self._pick(session_id)
        try:
            hosts = await self._hosts_of(machine, steps)
        except HostGone:
            raise Refused(f"The connection to {machine} ended.") from None
        missing = [item for item in made.passwords if not passwords.get(item["name"])]
        if not go:
            return {"machine": machine, "hosts": hosts, "passwords": made.passwords}
        if missing or any(host["host"] not in allowed for host in hosts):
            raise Refused("A password or a yes is missing.")
        start = run["steps"][0]["detail"]
        first = {
            "url": steps[0].get("url") or run["start_url"],
            "width": start.get("width"),
            "height": start.get("height"),
            "replay_of": run_id,
        }
        question = (await self.command(session_id, "start", dict(first), dry_run=True, replay=True))["question"]
        if question and question["host"] not in allowed:
            raise Refused(f"Not done. You have not allowed {question['host']}.")
        opened = await self.command(session_id, "start", {**first, "yes": question}, replay=True)
        held = self._open.get(session_id)
        if held is None or held.run_id is None:
            return {"ok": True}
        self._later(self._replay_steps(held, held.run_id, steps[1:], passwords, hosts, bool(opened.get("error"))))
        return {"ok": True}

    async def _hosts_of(self, machine: str, steps: list[dict]) -> list[dict]:
        """Every host that needs a yes, asked for before the first step."""
        asked: dict[str, dict] = {}
        for item in steps:
            kind = item["do"]
            if kind == "goto":
                name, args = "start", {"url": item["url"]}
            elif kind == "request":
                name, args = "request", {"url": item["url"], "method": item["step"]["detail"].get("method")}
            elif kind in _TOUCHING or kind == "password":
                # Answers for the page that the step was on.
                name, args = "request", {"url": item["page"], "method": "POST"}
            else:
                continue
            question = await self._question(None, machine, name, args) if args["url"] else None
            if question and not (asked.get(question["host"]) or {}).get("touches"):
                asked[question["host"]] = question
        return list(asked.values())

    async def _replay_steps(
        self, held: OpenBrowser, run_id: str, steps: list[dict], passwords: dict, hosts: list[dict], failed: bool
    ) -> None:
        try:
            async with held.lock:
                for host in hosts:
                    held.allowed.add((host["host"], host["private"]))
                    if host["private"]:
                        await self._command(held, held.machine, "approve", {"host": host["host"].rpartition(":")[0]})
            for item in steps:
                if failed:
                    break
                async with held.lock:
                    if held.controlled:
                        await self._until_handed_back(held)
                    # Stopped, closed, or a new prompt took over.
                    if self._open.get(held.session_id) is not held or held.run_id != run_id:
                        return
                    result = await self._again(held, item, passwords)
                # A failed check is a result. After a failed step the rest would test another page.
                failed = bool(result.get("error")) and not ("step" in item and is_check(item["step"]))
        except (Refused, CommandFailed, HostGone) as exc:
            logger.info("replay ended early: %s", exc)
            failed = True
            if held.run_id == run_id:
                step = self._keep(held, "act", {"action": "replay", "error": str(exc)}, False, "", time.monotonic(), 0)
                await self._tell(held.session_id, protocol.browser_updated(run_id, "running", self._shown(step)))
        if held.run_id == run_id:
            await self._finish(held, ended="failed" if failed else None)

    async def _again(self, held: OpenBrowser, item: dict, passwords: dict) -> dict:
        """One step of an earlier run."""
        kind = item["do"]
        if kind == "goto" and "step" not in item:
            detail: dict = {"action": "goto", "value": item["url"]}
            return await self._do(held, "act", detail, "act", {"action": "goto", "target": "", "value": item["url"]})
        step = item["step"]
        left_out = ("found", "error", "no_target", "password", "replay_of", *_FOR_A_TEST)
        detail = {key: value for key, value in step["detail"].items() if key not in left_out}
        target = {"stable": step["detail"]["stable"]} if step["detail"].get("stable") else target_of(step)
        if kind == "password":
            host = str(detail.get("host") or urlsplit(item["page"]).hostname or "")
            detail |= {"label": detail.get("label") or "Password", "host": host, "value": "(secret)"}
            wanted = {"target": target, "value": passwords[item["password"]], "host": host}
            result = await self._do(held, "secret", detail, "type_secret", wanted)
        elif kind == "request":
            wanted = {"method": detail.get("method") or "GET", "url": item["url"], "headers": {}, "body": ""}
            await self._no_question(held, "request", wanted)
            wanted["expect_status"] = int(detail.get("expect_status") or 0)
            result = await self._do(held, "request", detail, "request", wanted)
        elif step["kind"] == "check":
            result = await self._do(
                held, "check", detail, "check", {**_wanted(detail), "target": target, "again": True}
            )
        else:
            wanted = {"action": kind, "target": target, "value": str(detail.get("value") or "")}
            if kind == "goto":
                wanted |= {"target": "", "value": item["url"]}
            await self._no_question(held, "act", wanted)
            if kind in _TOUCHING:
                wanted |= {"host": await self._host(held), "by_user": True}
            result = await self._do(held, "act", detail, "act", wanted)
        return result

    async def _no_question(self, held: OpenBrowser, name: str, args: dict) -> None:
        question = await self._question(held, held.machine, name, args)
        if question:
            raise Refused(f"The page is now on {question['host']}, which you have not allowed for this.")

    # -- Ending --------------------------------------------------------------

    async def _finish(self, held: OpenBrowser, *, ended: str | None = None, summary: str = "") -> dict | None:
        # First, so that a step that is still under way is not added.
        run_id, held.run_id = held.run_id, None
        if run_id is None:
            return None
        held.go_on()
        if ended == "stopped":
            held.stopped_job = held.job_id
            await self._send(held.machine, "stop", {})
        if ended != "lost":
            before = self.db.run(run_id)
            if before and before["steps"] and not before["steps"][-1]["picture"]:
                await self._picture(held, before["steps"][-1])
        return await self._post(run_id, ended, summary)

    async def _post(self, run_id: str, ended: str | None, summary: str = "") -> dict | None:
        run = self.db.finish_run(run_id, ended=ended, summary=summary)
        if run is None:
            return None
        if self._is_replay(run):
            # The user started it in the panel and watches it there. In the chat it would be read as an answer.
            self._replays.discard(run_id)
            await self._tell(run["session_id"], protocol.browser_updated(run_id, "done"))
            return run
        outcome = self._outcome(run)
        seconds = (datetime.now(timezone.utc) - datetime.fromisoformat(run["created_at"])).total_seconds()
        message = protocol.browser_result(
            run, checks=outcome["checks"], failed=outcome["failed"], elapsed=round(seconds, 1)
        )
        self.chat.add_message(
            session_id=run["session_id"], role="assistant", msg_type="browser.result", content="", metadata=message
        )
        await self._tell(run["session_id"], message)
        await self._tell(run["session_id"], protocol.browser_updated(run_id, "done"))
        return run

    @staticmethod
    def _outcome(run: dict) -> dict:
        checks = counted_checks(run["steps"])
        failed = [describe(step) for step in checks if not step["ok"]]
        return {"verdict": run["verdict"], "checks": len(checks), "failed": failed}

    async def turn_ended(self, session_id: str, job_id: str | None, *, stopped: bool = False) -> None:
        """The agent is done, or was stopped. A job that ends late must not end the run of the next prompt."""
        held = self._open.get(session_id)
        if held is None or held.run_id is None or held.job_id != job_id:
            return
        if stopped:
            await self.stop(session_id)
        else:
            await self._finish(held)

    async def stop(self, session_id: str) -> None:
        """End the run. The browser stays open."""
        held = self._open.get(session_id)
        if held is None or held.run_id is None:
            return
        await self._finish(held, ended="stopped")

    async def close(self, session_id: str) -> None:
        held = self._open.pop(session_id, None)
        if held is None:
            return
        await self._finish(held, ended="stopped")
        await self._send(held.machine, "close", {})
        await self._closed(held)

    async def delete_chat(self, session_id: str) -> None:
        """Before the rows go away."""
        await self.close(session_id)
        self._preferred.pop(session_id, None)
        for run in self.db.runs(session_id):
            await asyncio.to_thread(shutil.rmtree, self.pictures / run["id"], True)

    def forget_chats(self, run_ids: list[str], session_ids: set[str] | None) -> None:
        """After the rows went away. Called from a worker thread."""
        for run_id in run_ids:
            shutil.rmtree(self.pictures / run_id, ignore_errors=True)
        if self._loop is None:
            return
        for session_id in list(self._open):
            if session_ids is None or session_id in session_ids:
                asyncio.run_coroutine_threadsafe(self.close(session_id), self._loop)

    async def sweep(self) -> None:
        settings = browser_settings()
        now = time.monotonic()
        for held in list(self._open.values()):
            if held.run_id:
                if held.running_for() > settings.max_run_seconds:
                    await self.stop(held.session_id)
                elif held.job_id and not self._works(held):
                    await self._finish(held)
            elif (
                not self.live.watched(held.session_id)
                and not held.lock.locked()
                and now - held.used > settings.idle_close_seconds
            ):
                await self.close(held.session_id)
        if now - self._born > ADOPT_SECONDS:
            running = {held.run_id for held in self._open.values()}
            for run in self.db.open_runs():
                if run["id"] not in running:
                    await self._post(run["id"], "lost")

    @staticmethod
    def _works(held: OpenBrowser) -> bool:
        job = job_store.get_active_job(held.session_id)
        return job is not None and job.job_id == held.job_id

    async def sweep_forever(self) -> None:
        self._loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            try:
                await self.sweep()
            except Exception:
                logger.exception("browser sweep failed")

    # -- For the web UI ------------------------------------------------------

    @staticmethod
    async def _to_chat(session_id: str, message: dict) -> bool:
        ws = state.active_ws.get(session_id)
        if ws is None:
            return False
        try:
            await ws.send_json(message)
        except Exception:  # noqa: BLE001 -- the socket is gone
            state.active_ws.pop(session_id, None)
            return False
        return True

    async def _tell(self, session_id: str, message: dict) -> None:
        """The chat, and everybody who watches."""
        await self._to_chat(session_id, message)
        await self.live.tell(session_id, message)

    @staticmethod
    def _shown(step: dict) -> dict:
        return {**step, "picture": bool(step["picture"])}

    def machines(self) -> list[dict]:
        return [{**machine, "busy": self.held_by(machine["name"]) is not None} for machine in self.hub.machines()]

    async def log(self, session_id: str, what: str) -> str:
        """The network or console log of the open page. Does not touch the run."""
        held = self._open.get(session_id)
        if held is None:
            return ""
        try:
            return str(await self.hub.send(held.machine, "read", {"what": what}, timeout=15))
        except (HostGone, CommandFailed) as exc:
            return str(exc)

    def snapshot(self, session_id: str) -> dict:
        held = self._open.get(session_id)
        runs = self.db.runs(session_id)
        for run in runs:
            run["usable"] = usable(run) if run["status"] == "done" else []
            run["steps"] = [self._shown(step) for step in run["steps"]]
        return {
            "runs": runs,
            "open": {"machine": held.machine, "run_id": held.run_id} if held and held.last_run_id else None,
            "machines": self.machines(),
        }


def describe(step: dict) -> str:
    """A check in a few words."""
    detail = step["detail"]
    if step["kind"] == "request":
        return f"{detail.get('method')} {detail.get('url')} answers {detail.get('expect_status')}"
    target = detail.get("target")
    what = json.dumps(target, ensure_ascii=False) if isinstance(target, dict) else str(target or "")
    return " ".join(part for part in (detail.get("kind"), what, detail.get("expected")) if part)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


_service: BrowserService | None = None


def init(service: BrowserService) -> None:
    global _service
    _service = service


def service() -> BrowserService:
    if _service is None:
        raise Refused("@browser is not ready yet.")
    return _service


def running() -> BrowserService | None:
    return _service
