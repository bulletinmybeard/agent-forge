"""Browser runs: machines, questions, verdicts and how runs end."""

from __future__ import annotations

import asyncio
import time

import pytest

from agentforge.browser import BROKEN_CONTROL
from tests.browser_world import SITE, allowed, build, failed
from web.server import state
from web.server.browser import service as service_module
from web.server.browser.hub import CommandFailed
from web.server.browser.service import Refused
from web.server.queue.models import JobStatus

CLICK = {"action": "click", "target": {"text": "Go"}}
SECRET = "correct-horse&1"


@pytest.fixture
def make(tmp_path, monkeypatch):
    made = []

    def make(*machines, **settings):
        made.append(build(tmp_path, monkeypatch, *machines, **settings))
        return made[-1]

    yield make
    for world in made:
        world.chat.engine.dispose()


def start(world, session_id="s1", **args):
    return world.service.command(session_id, "start", {"url": SITE, **args})


def check(world, expected="Hello", session_id="s1"):
    return world.service.command(session_id, "check", {"kind": "text", "expected": expected})


def test_a_run_stays_on_one_machine(make):
    world = make("b-desktop", "a-laptop")

    async def run():
        await start(world)
        await check(world)
        await world.service.command("s1", "finish", {})
        assert {name for name, _, _ in world.hub.calls} == {"a-laptop"}
        await world.service.close("s1")
        world.service.prefer_machine("s1", "b-desktop")
        await start(world)
        await world.service.close("s1")
        # The other chat has no choice of its own and gets the one used last.
        await start(world, "s2")
        assert world.service.open_browser("s2").machine == "b-desktop"

    asyncio.run(run())


def test_no_machine_and_busy_machine(make):
    world = make("laptop")

    async def run():
        await start(world)
        with pytest.raises(Refused, match="in use by another chat") as refused:
            await start(world, "s2")
        assert "s1" not in str(refused.value)
        await world.service.close("s1")
        await start(world, "s2")
        world.hub.names.clear()
        await world.service.close("s2")
        with pytest.raises(Refused, match="No machine with Chrome is online"):
            await start(world)

    asyncio.run(run())


def test_two_chats_at_once_do_not_share_a_browser(make):
    world = make("laptop")

    async def run():
        results = await asyncio.gather(start(world), start(world, "s2"), return_exceptions=True)
        assert [type(item) for item in results] == [dict, Refused]

    asyncio.run(run())


def test_without_a_start(make):
    world = make()

    async def run():
        with pytest.raises(Refused, match="browser_start"):
            await check(world)
        await start(world)
        await check(world)
        await world.service.turn_ended("s1", "job-s1")
        await check(world, "wrong")
        await world.service.turn_ended("s1", "job-s1")
        assert [run["verdict"] for run in world.db.runs("s1")] == ["passed", "failed"]
        # Reading alone opens no run.
        assert await world.service.command("s1", "read", {}) == {"text": "page text"}
        assert len(world.db.runs("s1")) == 2

    asyncio.run(run())


def test_two_starts_make_two_runs(make):
    world = make()

    async def run():
        await start(world)
        await check(world, "wrong")
        await start(world)
        await check(world)
        result = await world.service.command("s1", "finish", {"summary": "fine"})
        assert result == {"verdict": "passed", "checks": 1, "failed": [], "unchecked": []}
        assert [run["verdict"] for run in world.db.runs("s1")] == ["failed", "passed"]
        assert len(world.results()) == 2
        assert world.sockets["s1"].of("browser.result")[0]["failed"] == ["text wrong"]

    asyncio.run(run())


def test_ends_once(make):
    world = make()

    async def run():
        await start(world)
        await asyncio.gather(
            world.service.turn_ended("s1", "job-s1"),
            world.service.command("s1", "finish", {}),
            world.service.stop("s1"),
            return_exceptions=True,
        )
        assert len(world.results()) == 1
        await start(world)
        await world.service.turn_ended("s1", "an-older-job")
        assert world.service.open_browser("s1").run_id

    asyncio.run(run())


def test_stop_keeps_chrome_open(make):
    world = make()

    async def run():
        await start(world)
        await check(world)
        waiting = asyncio.Event()

        async def slow(_args):
            waiting.set()
            await asyncio.sleep(5)

        world.hub.answers["check"] = slow
        step = asyncio.create_task(check(world))
        await waiting.wait()
        await world.service.stop("s1")
        step.cancel()
        assert world.db.runs("s1")[0]["verdict"] == "stopped"
        assert world.hub.of("stop") and not world.hub.of("close")
        # The model may not simply go on in the same prompt.
        with pytest.raises(Refused, match="stopped"):
            await start(world)
        world.jobs.update_status("job-s1", JobStatus.CANCELLED)
        world.jobs.create_job(job_id="job-2", session_id="s1", query="q", mode="custom:browser")
        await start(world)
        await world.service.close("s1")
        assert world.hub.of("close") and world.service.open_browser("s1") is None

    asyncio.run(run())


def test_deleting_the_chat(make):
    world = make("laptop", "desktop")

    async def run():
        for session_id in ("s1", "s2"):
            await start(world, session_id)
            await check(world, session_id=session_id)
        mine, other = world.db.runs("s1")[0]["id"], world.db.runs("s2")[0]["id"]
        assert (world.pictures / mine / "2.jpg").is_file()
        await world.service.delete_chat("s1")
        assert not (world.pictures / mine).exists() and (world.pictures / other).exists()
        assert world.service.open_browser("s1") is None and world.service.open_browser("s2")

    asyncio.run(run())


def test_time_limits(make, monkeypatch):
    world = make(max_run_seconds=100, idle_close_seconds=50)
    now = [time.monotonic()]
    monkeypatch.setattr(service_module.time, "monotonic", lambda: now[0])

    async def run():
        await start(world)
        now[0] += 90
        # A question to the user is open.
        assert (await world.service.command("s1", "act", dict(CLICK), dry_run=True))["question"]
        now[0] += 500
        await world.service.sweep()
        assert world.service.open_browser("s1").run_id
        await allowed(world, "s1", "act", CLICK)
        now[0] += 20
        await world.service.sweep()
        assert world.db.runs("s1")[0]["verdict"] == "stopped"
        watched = [True]
        monkeypatch.setattr(world.service.live, "watched", lambda _session_id: watched[0])
        now[0] += 60
        await world.service.sweep()
        assert world.service.open_browser("s1")
        watched[0] = False
        await world.service.sweep()
        assert world.service.open_browser("s1") is None

    asyncio.run(run())


def test_the_job_went_away(make):
    world = make()

    async def run():
        await start(world)
        world.jobs.update_status("job-s1", JobStatus.ERROR)
        await world.service.sweep()
        assert world.db.runs("s1")[0]["verdict"] == "not checked"

    asyncio.run(run())


@pytest.mark.parametrize("how", ["crash", "lost"])
def test_machine_or_chrome_gone(make, how):
    world = make()

    async def run():
        await start(world)
        await check(world)
        world.hub.on_event("laptop", "crashed", {}) if how == "crash" else world.hub.on_lost("laptop")
        await asyncio.sleep(0.05)
        assert world.db.runs("s1")[0]["verdict"] == "lost" and world.service.open_browser("s1") is None
        await start(world)

    asyncio.run(run())


def test_connection_ends_during_a_step(make):
    world = make()

    async def run():
        await start(world)
        world.hub.gone.add("check")
        with pytest.raises(Refused, match="not known whether"):
            await check(world)
        assert world.db.runs("s1")[0]["steps"][-1]["ok"] is False

    asyncio.run(run())


def test_restart_of_the_web_app(make, monkeypatch):
    world = make("laptop", "desktop")
    here = world.db.create_run("s1", "laptop", SITE)["id"]
    away = world.db.create_run("s2", "desktop", SITE)["id"]
    monkeypatch.setattr(service_module, "ADOPT_SECONDS", 0)

    async def run():
        world.hub.urls["laptop"] = SITE
        world.hub.on_hello("laptop", here)
        await world.service.sweep()
        assert (world.db.run(here)["status"], world.db.run(away)["verdict"]) == ("running", "lost")
        await check(world)
        # What was allowed before is forgotten.
        assert (await world.service.command("s1", "act", dict(CLICK), dry_run=True))["question"]
        # Its browser is gone when the machine comes back without one.
        world.hub.on_hello("laptop", None)
        await asyncio.sleep(0.05)
        assert world.db.run(here)["verdict"] == "lost"

    asyncio.run(run())


def test_pictures(make):
    world = make()

    async def run():
        await start(world)
        await world.service.command("s1", "act", {"action": "scroll"})
        await check(world)
        world.hub.answers["act"] = failed()
        result = await world.service.command("s1", "act", {"action": "back"})
        assert result["error"] == "no such button"
        world.hub.answers.clear()
        await world.service.command("s1", "act", {"action": "scroll"})
        await world.service.turn_ended("s1", "job-s1")
        steps = world.db.runs("s1")[0]["steps"]
        assert [bool(step["picture"]) for step in steps] == [False, False, True, True, True]
        assert world.db.runs("s1")[0]["verdict"] == "passed"
        assert world.service.picture_path("s1", steps[2]["id"]).read_bytes() == b"\xff\xd8jpeg"
        assert world.service.picture_path("s2", steps[2]["id"]) is None
        assert world.service.picture_path("s1", "../../chat.db") is None

    asyncio.run(run())


def test_a_bad_call_is_no_check(make):
    world = make()

    async def run():
        await start(world)
        world.hub.answers["check"] = failed("needs a value", bad_call=True)
        with pytest.raises(Refused, match="needs a value"):
            await check(world)
        assert [step["kind"] for step in world.db.runs("s1")[0]["steps"]] == ["act"]

    asyncio.run(run())


# -- Questions ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "listed", "opening", "clicking"),
    [
        (SITE, [], False, True),
        (SITE, ["shop.example.com"], False, False),
        ("http://localhost:3000", ["localhost"], False, False),
        ("http://localhost:3000", [], True, False),
    ],
)
def test_who_is_asked(make, url, listed, opening, clicking):
    world = make(allowed_hosts=tuple(listed))

    async def run():
        first = await world.service.command("s1", "start", {"url": url}, dry_run=True)
        assert bool(first["question"]) == opening
        assert world.service.open_browser("s1") is None
        if opening:
            assert first["question"]["private"]
            with pytest.raises(Refused, match="not allowed"):
                await world.service.command("s1", "start", {"url": url})
            assert not world.hub.of("open")
        await allowed(world, "s1", "start", {"url": url})
        assert bool(world.hub.of("approve")) == opening
        for args in ({"action": "scroll"}, {"action": "goto", "value": f"{url}/x"}):
            assert not (await world.service.command("s1", "act", args, dry_run=True))["question"]
        second = await world.service.command("s1", "act", dict(CLICK), dry_run=True)
        assert bool(second["question"]) == clicking
        if clicking:
            with pytest.raises(Refused, match="not allowed"):
                await world.service.command("s1", "act", dict(CLICK))
            assert not world.hub.of("act")
        await allowed(world, "s1", "act", CLICK)
        for name, args in (("act", CLICK), ("request", {"method": "POST", "url": "/api"}), ("secret", {})):
            assert not (await world.service.command("s1", name, dict(args), dry_run=True))["question"]

    asyncio.run(run())


def test_another_host_asks_again(make):
    world = make()

    async def run():
        await start(world)
        await allowed(world, "s1", "act", CLICK)
        assert world.hub.of("act")[-1]["host"] == "shop.example.com"
        world.hub.urls["laptop"] = "https://pay.example.com/"
        question = (await world.service.command("s1", "act", dict(CLICK), dry_run=True))["question"]
        assert question["host"] == "pay.example.com"
        # An answer for one host does not count for another.
        with pytest.raises(Refused):
            await world.service.command("s1", "act", {**CLICK, "yes": {"host": "shop.example.com", "private": False}})
        # The same name now leads into the network.
        world.hub.urls["laptop"] = SITE
        world.hub.private.add("shop.example.com")
        assert (await world.service.command("s1", "act", dict(CLICK), dry_run=True))["question"]["private"]
        # A new browser starts from zero.
        await world.service.close("s1")
        world.hub.private.clear()
        await start(world)
        assert (await world.service.command("s1", "act", dict(CLICK), dry_run=True))["question"]

    asyncio.run(run())


def test_requests(make):
    world = make()

    async def run():
        await start(world)

        async def asks(method, url):
            args = {"method": method, "url": url}
            return (await world.service.command("s1", "request", args, dry_run=True))["question"]

        assert not await asks("GET", "/api/me")
        assert await asks("DELETE", "/api/me")
        assert (await asks("GET", "http://router.example.com/"))["private"]
        await world.service.command(
            "s1", "request", {"url": "/api/me", "headers": {"Authorization": SECRET}, "expect_status": 200}
        )
        assert SECRET not in str(world.db.runs("s1"))
        assert (await world.service.command("s1", "finish", {}))["verdict"] == "passed"

    asyncio.run(run())


# -- Passwords ---------------------------------------------------------------


def test_secret(make):
    world = make(allowed_hosts=("shop.example.com",))
    target = {"label": "Password"}

    async def answer(value):
        while not (asked := world.sockets["s1"].of("secret.request")):
            await asyncio.sleep(0.01)
        world.sockets["s1"].sent.clear()
        state.secret_responses[f"s1:{asked[0]['request_id']}"] = value
        return asked[0]

    async def run():
        await start(world)
        secret = {"target": target, "label": "Shop password"}
        result, asked = await asyncio.gather(
            world.service.command("s1", "secret", dict(secret)), answer({"value": SECRET})
        )
        assert "Shop password" in asked["prompt"] and "shop.example.com" in asked["prompt"]
        typed = {"target": target, "value": SECRET, "host": "shop.example.com", "no_reset": False}
        assert world.hub.of("type_secret") == [typed]
        result2, _ = await asyncio.gather(
            world.service.command("s1", "secret", dict(secret)), answer({"cancelled": True})
        )
        assert result2 == {"cancelled": True} and len(world.hub.of("type_secret")) == 1
        world.sockets.pop("s1")
        with pytest.raises(Refused, match="nobody"):
            await world.service.command("s1", "secret", dict(secret))
        assert SECRET not in str(result) + str(world.db.runs("s1"))
        assert not state.secret_responses

    asyncio.run(run())


def test_typed_passwords_are_not_kept(make):
    world = make(allowed_hosts=("shop.example.com",))

    async def run():
        await start(world)
        fill = {"action": "fill", "target": {"label": "x"}, "value": SECRET}
        world.hub.answers["act"] = {"url": SITE, "password": True}
        await world.service.command("s1", "act", dict(fill))
        world.hub.answers["act"] = failed()
        await world.service.command("s1", "act", dict(fill))
        assert SECRET not in str(world.db.runs("s1"))
        world.hub.answers["act"] = {"url": SITE, "password": False}
        await world.service.command("s1", "act", dict(fill))
        assert SECRET in str(world.db.runs("s1"))

    asyncio.run(run())


def test_a_finished_browser_gives_way_to_another_chat(make):
    world = make("laptop")

    async def run():
        await start(world)
        await world.service.command("s1", "finish", {})
        # Asking which question to put to the user must not close anything.
        await world.service.command("s2", "start", {"url": SITE}, dry_run=True)
        assert world.service.open_browser("s1")
        await start(world, "s2")
        assert world.service.open_browser("s1") is None
        assert world.service.open_browser("s2").machine == "laptop"
        # Closed for the first chat before the second one opened its page.
        names = [command for _, command, _ in world.hub.calls]
        assert names.index("close") < len(names) - 1 - names[::-1].index("open")
        assert world.db.runs("s1")[0]["status"] == "done" and world.db.runs("s1")[0]["verdict"] != "stopped"
        # The second one is running now, so it stays.
        with pytest.raises(Refused, match="in use by another chat"):
            await start(world)

    asyncio.run(run())


def test_a_free_machine_comes_before_a_finished_one(make):
    world = make("a-laptop", "b-desktop")

    async def run():
        await start(world)
        first = world.service.open_browser("s1").machine
        await world.service.command("s1", "finish", {})
        await start(world, "s2")
        assert world.service.open_browser("s1").machine == first != world.service.open_browser("s2").machine

    asyncio.run(run())


def test_a_browser_somebody_controls_or_owns_stays(make, monkeypatch):
    world = make("laptop")

    async def run():
        await start(world)
        await world.service.command("s1", "finish", {})
        await world.service.control("s1", True)
        with pytest.raises(Refused, match="in use by another chat"):
            await start(world, "s2")
        await world.service.control("s1", False)
        monkeypatch.setattr(world.chat, "get_session_owner", lambda session_id: f"user-of-{session_id}")
        with pytest.raises(Refused, match="in use by another chat"):
            await start(world, "s2")
        assert world.service.open_browser("s1")

    asyncio.run(run())


def test_a_run_that_only_finds_dead_ends_is_ended(make):
    world = make("laptop")

    async def run():
        await start(world)
        request = {"method": "GET", "url": "/a"}
        world.hub.answers["request"] = {"ok": False, "status": 404, "url": "", "body": ""}
        for _ in range(service_module.MAX_DEAD_ENDS):
            await world.service.command("s1", "request", dict(request))
        # Checks are what the run is for. They do not count and still work.
        with pytest.raises(Refused, match="Do not look any further"):
            await world.service.command("s1", "request", dict(request))
        with pytest.raises(Refused, match="Do not look any further"):
            await start(world)
        await check(world)
        await world.service.command("s1", "finish", {})
        # The next prompt starts from zero.
        world.jobs.update_status("job-s1", JobStatus.DONE)
        world.jobs.create_job(job_id="job-2", session_id="s1", query="q", mode="custom:browser")
        await start(world)

    asyncio.run(run())


def test_repeating_a_failed_check_is_a_dead_end(make):
    world = make("laptop")

    async def run():
        await start(world)
        world.hub.answers["check"] = {"ok": False, "found": "nothing"}
        for number in range(12):
            await check(world, f"text {number}")
        for _ in range(service_module.MAX_DEAD_ENDS):
            await check(world, "text 0")
        with pytest.raises(Refused, match="Do not look any further"):
            await check(world, "text 0")
        assert (await check(world, "something new"))["ok"] is False

    asyncio.run(run())


def test_a_yes_to_a_private_host_counts_for_one_port(make):
    world = make("laptop")

    async def asks(name, args):
        return (await world.service.command("s1", name, dict(args), dry_run=True))["question"]

    async def run():
        first = (await world.service.command("s1", "start", {"url": "http://localhost:4321/"}, dry_run=True))[
            "question"
        ]
        assert first["host"] == "localhost:4321"
        await allowed(world, "s1", "start", {"url": "http://localhost:4321/"})
        # The page itself may still talk to its API on another port.
        assert world.hub.of("approve") == [{"host": "localhost"}]
        assert not await asks("request", {"method": "GET", "url": "http://localhost:4321/a"})
        assert not await asks("act", CLICK)
        other = {"method": "GET", "url": "http://localhost:8200/"}
        assert (await asks("request", other))["host"] == "localhost:8200"
        assert (await asks("act", {"action": "goto", "value": "localhost:3000"}))["host"] == "localhost:3000"
        with pytest.raises(Refused, match="localhost:8200"):
            await world.service.command("s1", "request", dict(other))
        await allowed(world, "s1", "request", other)
        assert not await asks("request", other)

    asyncio.run(run())


def test_tries_at_a_broken_control_do_not_use_up_the_run(make):
    world = make("laptop")

    async def run():
        await start(world)
        await allowed(world, "s1", "act", CLICK)
        world.hub.answers["act"] = CommandFailed(f"Not done, {BROKEN_CONTROL}.")
        for _ in range(service_module.MAX_DEAD_ENDS - 1):
            await world.service.command("s1", "act", dict(CLICK))
        world.hub.answers["act"] = CommandFailed("Nothing visible matches.")
        await world.service.command("s1", "act", dict(CLICK))
        world.hub.answers["act"] = {"changes": []}
        assert "error" not in await world.service.command("s1", "act", dict(CLICK))
        # But they do not go on forever.
        world.hub.answers["act"] = CommandFailed(f"Not done, {BROKEN_CONTROL}.")
        await world.service.command("s1", "act", dict(CLICK))
        with pytest.raises(Refused, match="Do not look any further"):
            await world.service.command("s1", "act", dict(CLICK))

    asyncio.run(run())


def test_finish_asks_once_about_values_that_were_never_checked(make):
    world = make("laptop")
    field = {"label": "Expression"}

    def fill(value, target=field):
        return allowed(world, "s1", "act", {"action": "fill", "target": target, "value": value, "expect": "x"})

    async def run():
        await start(world)
        await fill("first")
        await check(world)
        await fill("second")
        await fill("third")
        await fill("third")
        await fill("Test", {"label": "Name"})
        result = await world.service.command("s1", "finish", {"summary": "x"})
        assert result == {"unchecked": ['Expression: "second"', 'Expression: "third"', 'Name: "Test"']}
        assert world.db.runs("s1")[0]["status"] == "running"
        await check(world)
        result = await world.service.command("s1", "finish", {"summary": "x"})
        assert result["verdict"] == "passed" and result["unchecked"] == ['Expression: "second"']

    asyncio.run(run())


def test_finish_does_not_ask_when_all_was_checked_or_nothing_more_can_be(make):
    world = make("laptop")

    async def run():
        await start(world)
        await allowed(world, "s1", "act", {"action": "fill", "target": {"label": "Name"}, "value": "Test"})
        await check(world)
        assert (await world.service.command("s1", "finish", {}))["unchecked"] == []

    asyncio.run(run())


def test_a_check_without_an_element_does_not_count_once_it_is_repeated(make):
    world = make("laptop")
    wanted = {"kind": "value", "target": {"css": "#wrong"}, "expected": "2"}

    async def run():
        await start(world)
        world.hub.answers["check"] = {"ok": False, "found": "0 elements match", "no_target": True}
        assert (await world.service.command("s1", "check", dict(wanted)))["no_target"]
        world.hub.answers["check"] = {"ok": True, "found": "2"}
        await world.service.command("s1", "check", {**wanted, "target": {"css": ".badge"}})
        result = await world.service.command("s1", "finish", {})
        assert (result["verdict"], result["checks"], result["failed"]) == ("passed", 1, [])

    asyncio.run(run())


def test_the_next_case_in_a_field_needs_an_expectation(make):
    world = make("laptop")

    def fill(value, **more):
        args = {"action": "fill", "target": {"label": "Expression"}, "value": value, **more}
        return allowed(world, "s1", "act", args)

    async def run():
        await start(world)
        await fill("@hourly")
        await fill("@hourly")
        # A correction. Nothing was checked yet.
        await fill("@daily")
        await check(world)
        with pytest.raises(Refused, match="expect"):
            await fill("@weekly")
        result = await fill("@weekly", expect="Sunday at 00:00")
        assert result["expect"] == "Sunday at 00:00"
        step = world.db.runs("s1")[0]["steps"][-1]
        assert step["detail"]["expect"] == "Sunday at 00:00" and "expect" not in world.hub.of("act")[-1]
        await allowed(world, "s1", "act", {"action": "fill", "target": {"label": "Other"}, "value": "a"})

    asyncio.run(run())


def test_made_up_addresses_are_refused(make):
    world = make("laptop")
    guesses = [
        ("request", {"method": "POST", "url": f"{SITE}/api/login"}),
        ("act", {"action": "goto", "value": f"{SITE}/admin"}),
        ("start", {"url": f"{SITE}/admin"}),
    ]

    async def run():
        world.chat.add_message(session_id="s1", role="user", msg_type="query", content="Try /cart first")
        # The first page is the model's reading of the task, and there is nothing to compare it with.
        await start(world)
        assert not world.hub.of("known")
        await world.service.command("s1", "act", {"action": "goto", "value": f"{SITE}/a"})
        assert world.hub.of("known")[-1] == {"method": "GET", "url": f"{SITE}/a", "named": ["/cart"], "start": False}
        world.hub.answers["known"] = False
        for name, args in guesses:
            with pytest.raises(Refused, match="made up"):
                await world.service.command("s1", name, dict(args), dry_run=True)
            with pytest.raises(Refused, match="made up"):
                await world.service.command("s1", name, dict(args))
        assert not world.hub.of("request") and len(world.hub.of("open")) == 1
        await allowed(world, "s1", "act", CLICK)
        # A refusal does not use up the run.
        assert world.service._open["s1"].dead_ends == 0

    asyncio.run(run())
