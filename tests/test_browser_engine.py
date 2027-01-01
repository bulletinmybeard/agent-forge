"""The engine with real Chrome on a local site. Skipped where Chrome is not installed."""

from __future__ import annotations

import asyncio
import subprocess
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from agentforge.browser import BrowserSettings, engine
from agentforge.browser.engine import BadCall, BrowserEngine, StepFailed
from tests.browser_site import PASSWORD, site

SIGN_IN = {"role": "button", "name": "Sign in"}
LISTED = BrowserSettings(enabled=True, allowed_hosts=("localhost",))


@asynccontextmanager
async def browser(settings=LISTED):
    events = []
    made: Any = BrowserEngine(settings, lambda name, data: events.append((name, data)))
    made.events = events
    try:
        version = await made.probe()
    except StepFailed:
        pytest.skip("no Chrome here")
    assert version
    try:
        yield made
    finally:
        await made.close()


def run(steps, settings=LISTED):
    async def go():
        with site() as server:
            async with browser(settings) as b:
                await steps(b, server)

    asyncio.run(asyncio.wait_for(go(), 60))


async def sign_in(b, server):
    await b.open(f"{server.url}/login")
    await b.act("fill", {"label": "Email"}, "tester", by_user=True)
    await b.type_secret({"label": "Password"}, PASSWORD, "localhost")
    return await b.act("click", SIGN_IN)


pytestmark = pytest.mark.slow_browser


@pytest.fixture(autouse=True)
def short_waits(monkeypatch):
    monkeypatch.setattr(engine, "CHECK_SECONDS", 3)


def test_login_and_its_requests():
    async def steps(b, server):
        done = await sign_in(b, server)
        assert done["title"] == "Home" and done["elapsed_ms"] >= 0
        assert (await b.check("url", "", "/home"))["ok"]
        assert (await b.check("status", "", "POST /login 302"))["ok"]
        assert (await b.check("status", "", "200"))["ok"]
        answer = await b.request("GET", "/api/me", {}, "", 200)
        assert (answer["status"], answer["ok"]) == (200, True) and "tester" in answer["body"]
        await b.open(f"{server.url}/slow", fresh=False)
        assert (await b.request("GET", "/api/me", {}, "", 0))["status"] == 200
        await b.open(f"{server.url}/slow", fresh=True)
        answer = await b.request("GET", "/api/me", {}, "", 200)
        assert (answer["status"], answer["ok"]) == (401, False)

    run(steps)


def test_the_password_stays_inside():
    async def steps(b, server):
        done = await sign_in(b, server)
        echoed = await b.request("GET", "/api/echo", {}, "", 0)
        seen = [done, echoed, b.state(), await b.check("text", "", "not there"), await b.check("url", "", "/other")]
        seen += [await b.read(what) for what in ("page", "network", "console")]
        with pytest.raises(StepFailed) as failed:
            await b.act("select", {"text": "You typed"}, PASSWORD)
        seen.append(failed.value)
        text = repr([str(item) for item in seen])
        assert "correct-horse" not in text
        assert "You typed (secret)" in text and "/home?p=(secret)" in text
        network = await b.read("network")
        assert "POST" in network and "cookie" not in network.lower()
        assert "set-cookie" not in {name.lower() for name in echoed["headers"]} and echoed["headers"]["x-kept"] == "yes"

    run(steps)


def test_password_only_on_the_host_that_was_named():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        with pytest.raises(StepFailed, match="localhost"):
            await b.type_secret({"label": "Password"}, PASSWORD, "example.test")
        assert (await b.check("value", {"label": "Password"}, ""))["ok"]

    run(steps)


def test_targets():
    async def steps(b, server):
        await b.open(f"{server.url}/many")
        with pytest.raises(StepFailed, match=r"2 elements match") as failed:
            await b.act("click", {"role": "button", "name": "Save"})
        assert "Save draft" not in str(failed.value)
        assert b.state()["title"] == "Many"
        assert (await b.act("click", {"role": "button", "name": "Save", "nth": 2}))["title"] == "second"
        await b.act("select", {"label": "Colour"}, "Green")
        assert (await b.check("value", {"label": "Colour"}, "Green"))["ok"]
        await b.act("check", {"label": "Agree"})
        done = await b.act("click", {"role": "button", "name": "Warn"})
        assert any("Careful" in change for change in done["changes"])
        done = await b.act("click", {"role": "button", "name": "Break"})
        assert any("/broken" in change and "404" in change for change in done["changes"])
        done = await b.act("click", {"text": "Open tab"})
        assert done["title"] == "Tab" and any("new tab" in change.lower() for change in done["changes"])
        assert len(b.state()["tabs"]) == 2
        for bad in ({}, {"nonsense": "x"}, "[", {"role": "nonsense"}):
            with pytest.raises(BadCall):
                await b.act("click", bad)
        with pytest.raises(BadCall):
            await b.act("dance", {"text": "Open tab"})

    run(steps)


def test_fields_in_a_frame():
    async def steps(b, server):
        await b.open(f"{server.url}/frame")
        await b.act("fill", {"label": "Email"}, "tester", by_user=True)
        assert (await b.check("value", {"label": "Email"}, "tester"))["ok"]
        assert "Password" in await b.read("page")

    run(steps)


def test_checks():
    async def steps(b, server):
        await b.open(f"{server.url}/slow")
        assert (await b.check("text", "", "Late"))["ok"]
        missing = await b.check("text", "", "Never")
        assert not missing["ok"] and "Late" in missing["found"]
        assert (await b.check("hidden", {"text": "Never"}, ""))["ok"]
        assert not (await b.check("visible", {"text": "Never"}, ""))["ok"]
        assert (await b.check("no_console_errors"))["ok"]
        await b.act("goto", f"{server.url}/noisy")
        noisy = await b.check("no_console_errors")
        assert not noisy["ok"] and "boom" in noisy["found"]
        await b.act("goto", f"{server.url}/login?next=/home")
        assert not (await b.check("url", "", "/home"))["ok"]
        assert (await b.check("url", "", "/log*"))["ok"]
        for kind, expected in (("text", ""), ("url", ""), ("status", "soon"), ("visible", ""), ("pretty", "x")):
            with pytest.raises(BadCall):
                await b.check(kind, "", expected)

    run(steps)


def test_private_hosts_need_a_yes():
    async def steps(b, server):
        with pytest.raises(StepFailed, match="localhost"):
            await b.open(f"{server.url}/login")
        assert server.paths == []
        b.approve("localhost")
        await b.open(f"{server.url}/login")
        elsewhere = server.url.replace("localhost", "127.0.0.1")
        with pytest.raises(StepFailed, match="127.0.0.1"):
            await b.act("goto", f"{server.url}/away?to={elsewhere}/home")
        with pytest.raises(StepFailed, match="127.0.0.1"):
            await b.request("GET", f"{elsewhere}/api/me", {}, "", 0)
        assert not any(path.startswith(("/home", "/api")) for path in server.paths)

    run(steps, BrowserSettings(enabled=True))


def test_long_pages_are_cut():
    async def steps(b, server):
        await b.open(f"{server.url}/long")
        outline = await b.read("page")
        assert len(outline) < engine.MAX_OUTLINE + 300 and "cut" in outline[-200:]

    run(steps)


def test_picture_hides_passwords():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        await b.type_secret({"label": "Password"}, "short", "localhost")
        short = await b.picture()
        await b.type_secret({"label": "Password"}, PASSWORD, "localhost")
        assert short[:2] == b"\xff\xd8"
        assert await b.picture() == short

    run(steps)


def test_close_and_crash():
    def running(url):
        # Without -ww, ps on Linux cuts the lines at $COLUMNS, which importing readline sets to 80.
        command = ["ps", "-axww", "-o", "command"]
        return url in subprocess.run(command, capture_output=True, text=True, check=True).stdout

    async def steps(b, server):
        await b.open(f"{server.url}/login")
        url = b.proxy_url
        assert running(url)
        await b.close()
        assert b.state() == {"open": False}
        assert not running(url)
        assert "crashed" not in dict(b.events)
        await b.open(f"{server.url}/login")
        crash = await b._browser.new_browser_cdp_session()
        sending = asyncio.create_task(crash.send("Browser.crash"))
        with pytest.raises(StepFailed):
            await b.act("goto", f"{server.url}/wait")
        await asyncio.gather(sending, return_exceptions=True)
        await asyncio.sleep(0.2)
        assert [name for name, _ in b.events].count("crashed") == 1
        assert (await b.open(f"{server.url}/login"))["title"] == "Sign in"

    run(steps)


def test_launch_options(monkeypatch):
    seen = {}

    async def launch(**options):
        seen.update(options)
        raise engine.PlaywrightError("Chrome is not installed\nCall log: long")

    monkeypatch.setenv("AGENTFORGE_BROWSER_CHANNEL", "chromium")
    made = BrowserEngine(BrowserSettings(enabled=True, show_window=True))

    async def go():
        with pytest.raises(StepFailed, match="not installed") as failed:
            await made._launch(SimpleNamespace(chromium=SimpleNamespace(launch=launch)))
        assert "Call log" not in str(failed.value)

    asyncio.run(go())
    assert (seen["channel"], seen["headless"]) == ("chromium", False)


def test_a_late_error_overlay_is_seen():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        broken = await b.act("goto", f"{server.url}/dev-error")
        assert broken["status"] == 500 and 'Cannot find module "useKeptt"' in broken["shows"]
        assert "not shown" not in broken["shows"] and "color" not in broken["shows"]
        assert (await b.check("text", "", "cannot find module"))["ok"]
        assert "useKeptt" in await b.read()
        assert "shows" not in await b.act("goto", f"{server.url}/login")
        assert (await b.act("goto", f"{server.url}/nothing"))["shows"] == "gone"

    run(steps)


def test_a_blank_error_page_is_loaded_once_more(monkeypatch):
    monkeypatch.setattr(engine, "_RELOAD_SECONDS", 0.5)
    monkeypatch.setattr(engine, "_BLANK_SECONDS", 0.5)

    async def steps(b, server):
        broken = await b.open(f"{server.url}/blank-first")
        assert "Cannot find module" in broken["shows"] and broken["status"] == 500
        assert any("once more" in change for change in broken["changes"])
        assert server.paths.count("/blank-first") == 2
        # What a form sent is never sent again.
        await b.open(f"{server.url}/login")
        await b._page.evaluate("document.body.innerHTML = '<form method=post action=/post-blank><button>Go</button>'")
        sent = await b.act("click", {"role": "button", "name": "Go"})
        assert "shows" not in sent and not any("once more" in change for change in sent["changes"])
        assert server.paths.count("POST /post-blank") == 1

    run(steps)


def test_the_address_follows_a_page_that_changes_without_loading():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        b.events.clear()
        await b._page.evaluate("history.pushState({}, '', '/checkout-complete.html')")
        for _ in range(30):
            if any(name == "state" for name, _ in b.events):
                break
            await asyncio.sleep(0.1)
        assert [data["url"] for name, data in b.events if name == "state"] == [f"{server.url}/checkout-complete.html"]

    run(steps)


def test_a_check_looks_at_the_element_that_nth_names(monkeypatch):
    monkeypatch.setattr(engine, "CHECK_SECONDS", 0.3)

    async def steps(b, server):
        await b.open(f"{server.url}/login")
        await b._page.evaluate("document.body.innerHTML = '<p class=n>Onesie</p><p class=n>Light</p>'")

        async def ok(kind, nth, expected=""):
            return (await b.check(kind, {"css": ".n", "nth": nth}, expected))["ok"]

        assert await ok("value", 1, "Onesie") and not await ok("value", 2, "Onesie")
        # Models send numbers as text.
        assert await ok("value", "1", "Onesie") and not await ok("value", "2", "Onesie")
        with pytest.raises(BadCall, match="counts from 1"):
            await ok("value", "first", "Onesie")
        assert await ok("visible", 2) and not await ok("visible", 3) and await ok("hidden", 3)

    run(steps)


INPUTS = """
<select id=kept><option>Name</option><option value=lo>Price</option></select>
<select id=undone onchange="this.value='Name'"><option>Name</option><option>Price</option></select>
<input id=dropped oninput="this.value=''"><input id=locked value=old oninput="this.value='old'">
<input id=phone oninput="this.value=this.value.replace(/(...)(.*)/, '($1) $2')"><input id=plain value=old>
<input id=secret type=password oninput="this.value=''">
<input id=box type=checkbox onchange="setTimeout(() => { this.checked = false })"><input id=fine type=checkbox>
"""


def test_input_that_the_page_undoes_is_a_step_that_failed():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        await b._page.evaluate("html => { document.body.innerHTML = html }", INPUTS)

        async def act(action, name, value=""):
            return await b.act(action, {"css": f"#{name}"}, value)

        for action, name, value, said in (
            ("select", "undone", "Price", 'set it back to "Name"'),
            ("fill", "dropped", "User", "empty"),
            ("fill", "locked", "new", 'set it back to "old"'),
            ("check", "box", "", "set it back"),
        ):
            with pytest.raises(StepFailed, match=said):
                await act(action, name, value)
        with pytest.raises(StepFailed) as refused:
            await act("fill", "secret", "test-password-1")
        assert "test-password-1" not in str(refused.value)
        # A page may format what was typed.
        for action, name, value in (
            ("select", "kept", "Price"),
            ("select", "kept", "lo"),
            ("fill", "phone", "5550100"),
            ("fill", "plain", "new"),
            ("fill", "plain", "new"),
            ("fill", "plain", ""),
            ("check", "fine", ""),
            ("check", "fine", "false"),
        ):
            await act(action, name, value)

    run(steps)


def test_a_select_that_leaves_the_page_did_its_job():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        menu = "<select onchange=\"location.href='/login?next'\"><option>Go to</option><option>Login</option></select>"
        await b._page.evaluate("html => { document.body.innerHTML = html }", menu)
        assert "next" in (await b.act("select", {"css": "select"}, "Login"))["url"]

    run(steps)


def test_a_control_that_the_page_undoes_is_left_alone_after_two_tries():
    async def steps(b, server):
        page = f"{server.url}/login"

        async def show():
            await b._page.evaluate("html => { document.body.innerHTML = html }", INPUTS)

        async def refused(action, target, value, said):
            with pytest.raises(StepFailed, match=said):
                await b.act(action, target, value)

        await b.open(page)
        await show()
        await refused("select", {"css": "#undone"}, "Price", "set it back")
        # Another way to the same dropdown is the second try, and there is no third, also after a reload.
        await b.act("press", {"css": "select", "nth": 2}, "ArrowDown")
        await refused("click", {"css": "#undone"}, "", "is broken")
        await b.act("goto", value=page)
        await show()
        await refused("select", {"css": "#undone"}, "Price", "is broken")
        # Everything else still works, and so does other text for a field that refused some.
        await b.act("select", {"css": "#kept"}, "Price")
        for text in ("a", "b", "c"):
            await refused("fill", {"css": "#dropped"}, text, "empty")
        await refused("fill", {"css": "#dropped"}, "a", "is broken")
        await b.open(page, fresh=False)
        await show()
        await refused("select", {"css": "#undone"}, "Price", "is broken")
        # A new browser starts without this.
        await b.open(page)
        await show()
        await refused("select", {"css": "#undone"}, "Price", "set it back")

    run(steps)


def test_a_value_check_says_when_it_found_no_element():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        await b._page.evaluate("html => { document.body.innerHTML = html }", INPUTS)
        for css in ("#gone", "input"):
            with pytest.raises(BadCall, match="elements match"):
                await b.check("value", {"css": css}, "old")
        none, many = await asyncio.gather(
            b.check("value", {"css": "#gone"}, "old"), b.check("value", {"css": "input"}, "old")
        )
        assert none["no_target"] and none["found"] == "0 elements match"
        assert many["no_target"] and not many["ok"]
        wrong = await b.check("value", {"css": "#plain"}, "new")
        assert wrong["found"] == "old" and "no_target" not in wrong

    run(steps)


def test_a_password_that_is_part_of_the_host_leaves_the_address_alone():
    async def steps(b, server):
        await b.open(f"{server.url}/login")
        await b.act("fill", {"label": "Password"}, "local", "localhost", by_user=True)
        assert b.state()["url"] == f"{server.url}/login"
        assert server.url in await b.read("network")
        # Only the address is spared.
        await b._page.evaluate("document.body.append('local, localhost')")
        assert "(secret), localhost" in (await b.read()).replace("\n", " ")
        await b.act("click", SIGN_IN, host="localhost")
        # A host nobody opened could carry the password away.
        assert b._clean("https://local.example.com/") == "https://(secret).example.com/"

    run(steps)


def test_only_addresses_that_the_site_showed_are_known():
    async def steps(b, server):
        async def known(path, method="GET", named=(), fresh_start=False):
            return await b.known(method, path, list(named), fresh_start)

        await b.open(f"{server.url}/many")
        assert await known("/many") and await known(f"{server.url}/tab") and await known("/")
        assert not await known("/api/schema/") and not await known("https://other.example.com/")
        assert await known("/api/schema/", named=["/api/schema"])
        await b.act("click", {"text": "Break"})
        await b.check("status", "", "/broken 404")
        assert await known("/broken") and not await known("/broken", "POST")
        await b.act("goto", value="/login")
        assert await known("/login", "POST") and not await known("/login", "DELETE")
        # Links of an earlier page still count, also in a new window of the same browser.
        await b.open(f"{server.url}/login", fresh=True)
        assert await known("/tab")
        assert not await known(f"{server.url}/admin", fresh_start=True)
        assert await known("https://other.example.com/x", fresh_start=True)

    run(steps)
