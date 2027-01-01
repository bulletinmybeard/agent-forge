"""Only logins that the user typed, and never a password reset after one was refused."""

from __future__ import annotations

import pytest

from agentforge.browser.credentials import asked_for_reset, is_reset, names_file, sent_logins, typed_by_user
from agentforge.browser.engine import BadCall
from tests.browser_site import PASSWORD
from tests.browser_world import SITE, allowed, build
from tests.test_browser_export import with_chrome
from web.server.browser.service import Refused
from web.server.queue.models import JobStatus


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("demo", "Sign in with demo / demo"),
        ("demo", "user: demo, password: demo"),
        ("tester", 'Log in as "tester" and look around'),
        ("problem_user", "Test https://shop.example.com as problem_user"),
        ("a@example.com", "Log in with a@example.com please"),
        ("Secret1!", "the password is Secret1!"),
    ],
)
def test_logins_from_the_prompt(value, text):
    assert typed_by_user(value, [text])


@pytest.mark.parametrize(
    ("value", "text"),
    [
        ("test", "Please test the login with a test account"),
        ("demo", "Explore https://demo.example.com/"),
        ("demo", "Explore demo.example.com"),
        ("admin", "Does the admin page work?"),
        ("user", "Log in as problem_user"),
        ("password123", "Test the login"),
        ("login", "Test the login"),
    ],
)
def test_made_up_logins(value, text):
    assert not typed_by_user(value, [text])


def test_password_resets():
    for text in (
        "Forgot password?", "Forgot your password?", "/account/reset-password", "/password_reset", "/forgot%20password",
        "Passwort vergessen?", "Passwort zurücksetzen", "Trouble signing in?", "Can't log in?", "Recover account",
    ):  # fmt: skip
        assert is_reset(text), text
    for text in ("Sign in", "Password", "/login", "Reset filter", "New account", "Show password", "Lost and found"):
        assert not is_reset(text), text
    assert asked_for_reset("Test the forgot password page")
    assert not asked_for_reset("Test the login, but never try a password reset")
    assert not asked_for_reset("Test the login")


def test_logins_in_requests():
    assert sent_logins(f"{SITE}/api?username=demo&password=local") == ["demo", "local"]
    assert sent_logins(SITE, {}, '{"user": {"email": "a@example.com", "password": "x1"}}') == ["a@example.com", "x1"]
    assert sent_logins(SITE, {"Authorization": "Basic ZGVtbzpsb2NhbA=="}) == ["demo", "local"]
    assert sent_logins("https://demo:local@example.com/") == ["demo", "local"]
    assert sent_logins(f"{SITE}/users?user=7") == []


@pytest.mark.asyncio
async def test_requests_with_made_up_logins_are_refused(tmp_path, monkeypatch):
    world = build(tmp_path, monkeypatch)
    await world.service.command("s1", "start", {"url": SITE})
    for name, args in (
        ("request", {"method": "GET", "url": "/api/session?username=demo&password=local"}),
        ("request", {"method": "POST", "url": "/api/session", "body": '{"user": "demo", "password": "local"}'}),
        ("act", {"action": "goto", "value": f"{SITE}/?user=demo&password=local"}),
    ):
        with pytest.raises(Refused, match="did not give"):
            await world.service.command("s1", name, args)
    monkeypatch.setattr(world.service, "_written", lambda _session: ["log in with demo / local"])
    await allowed(world, "s1", "request", {"method": "POST", "url": "/api/session?user=demo&password=local"})
    with pytest.raises(Refused, match="password reset"):
        await world.service.command("s1", "act", {"action": "goto", "value": f"{SITE}/reset-password"})

    world.chat.engine.dispose()


@pytest.mark.slow_browser
def test_a_refused_login_ends_there(tmp_path, monkeypatch):
    async def steps(world, server):
        async def do(name, **args):
            return await world.service.command("s1", name, args)

        async def answer(held, request_id):
            return "wrong-example"

        monkeypatch.setattr(world.service, "_secret_answer", answer)
        link, password = {"text": "Forgot your password?"}, {"label": "Password"}
        await do("start", url=f"{server.url}/login")
        # Looking at the page is fine as long as no login was tried.
        await do("act", action="click", target=link)
        await do("act", action="back")
        for target, value in (({"label": "Email"}, "admin"), (password, "password123")):
            with pytest.raises(Refused, match="browser_secret"):
                await do("act", action="fill", target=target, value=value)
        with pytest.raises(Refused, match="browser_secret"):
            await do("act", action="press", target=password, value="a")
        assert all(step["ok"] for step in world.db.runs("s1")[0]["steps"])
        monkeypatch.setattr(world.service, "_written", lambda _session: ["Log in as tester"])
        await do("act", action="fill", target={"label": "Email"}, value="tester")
        await do("secret", target=password, label="Password for tester")
        await do("act", action="click", target={"role": "button", "name": "Sign in"})
        assert (await do("check", kind="text", expected="Wrong password"))["ok"]
        for args in ({"action": "click", "target": link}, {"action": "goto", "value": f"{server.url}/forgot"}):
            with pytest.raises(Refused, match="password reset"):
                await do("act", **args)
        # A new start does not help.
        await do("start", url=f"{server.url}/login")
        with pytest.raises(Refused, match="password reset"):
            await do("act", action="click", target=link)
        assert server.paths.count("/forgot") == 1 and PASSWORD not in str(world.db.runs("s1"))
        # On a registration only the password is a login.
        monkeypatch.setattr(world.service, "_named", lambda _session: [f"{server.url}/sign-up"])
        await do("act", action="goto", value=f"{server.url}/sign-up")
        await do("act", action="fill", target={"label": "First name"}, value="Test")
        with pytest.raises(Refused, match="browser_secret"):
            await do("act", action="fill", target=password, value="Test1234")

    with_chrome(tmp_path, monkeypatch, steps)


@pytest.mark.slow_browser
def test_a_third_login_is_refused(tmp_path, monkeypatch):
    async def steps(world, server):
        async def do(name, **args):
            return await world.service.command("s1", name, args)

        typed, asked = ["wrong-example"], []

        async def answer(held, request_id):
            asked.append(request_id)
            return typed[0]

        monkeypatch.setattr(world.service, "_secret_answer", answer)
        monkeypatch.setattr(world.service, "_written", lambda _session: ["Log in as tester, then as second_user"])
        email, password = {"label": "Email"}, {"label": "Password"}
        submit = {"role": "button", "name": "Sign in"}

        async def login(user="tester"):
            await do("act", action="fill", target=email, value=user, expect="it takes the name")
            await do("secret", target=password, label="Password")
            await do("act", action="click", target=submit)

        def sent():
            return server.paths.count("POST /login")

        # Logins that work are never too many.
        typed[0] = PASSWORD
        for _ in range(3):
            await do("start", url=f"{server.url}/login")
            await login()
        assert (await do("check", kind="text", expected="Welcome"))["ok"] and sent() == 3

        typed[0] = "wrong-example"
        await do("start", url=f"{server.url}/login")
        await do("act", action="click", target=submit)  # empty, so no login
        await login()
        await do("start", url=f"{server.url}/login")
        await login()
        assert sent() == 6 and len(asked) == 5
        await do("start", url=f"{server.url}/login")
        for target in (email, password):
            with pytest.raises(Refused, match="refused twice"):
                await do("secret", target=target, label="Final attempt")
        await do("act", action="fill", target=email, value="tester", expect="it takes the name")
        with pytest.raises(Refused, match="refused twice"):
            await do("secret", target=password, label="Final attempt")
        assert len(asked) == 5 and sent() == 6

        # Another account of the prompt has its own tries, and sending the same login again is one.
        await login("second_user")
        await do("act", action="fill", target=email, value="second_user", expect="it takes the name")
        await do("secret", target=password, label="Password")
        await do("act", action="press", target=password, value="Enter")
        assert sent() == 8
        await do("act", action="fill", target=email, value="second_user", expect="it takes the name")
        with pytest.raises(Refused, match="refused twice"):
            await do("secret", target=password, label="Password")

        # A new prompt starts over.
        world.jobs.update_status("job-s1", JobStatus.DONE)
        world.jobs.create_job(job_id="job-2", session_id="s1", query="again", mode="custom:browser")
        await do("start", url=f"{server.url}/login")
        await login()
        assert sent() == 9

    with_chrome(tmp_path, monkeypatch, steps)


@pytest.mark.slow_browser
def test_the_same_password_is_not_sent_a_third_time(tmp_path, monkeypatch):
    async def steps(world, server):
        engine = world.service.hub.engine
        await engine.open(f"{server.url}/login")
        page = engine._page
        # A page that keeps its fields after a refused login.
        await page.evaluate(
            "document.forms[0].onsubmit = event => { event.preventDefault(); window.sent = (window.sent || 0) + 1 }; 0"
        )
        await engine.act("fill", {"label": "Email"}, "tester", by_user=True)
        await engine.act("fill", {"label": "Password"}, "wrong-example", "localhost", by_user=True)
        button = {"role": "button", "name": "Sign in"}
        await engine.act("click", button, host="localhost")
        await engine.act("press", {"label": "Password"}, "Enter", "localhost")
        for args in (("click", button, ""), ("press", {"label": "Password"}, "Enter"), ("press", "", "Enter")):
            with pytest.raises(BadCall, match="refused twice"):
                await engine.act(*args, "localhost")
        assert await page.evaluate("window.sent") == 2
        for _ in range(2):
            await engine.request("POST", f"{server.url}/login", {}, "user=a&password=b", 0)
        with pytest.raises(BadCall, match="refused twice"):
            await engine.request("POST", f"{server.url}/login", {}, "user=a&password=b", 0)

    with_chrome(tmp_path, monkeypatch, steps)


def test_only_named_files():
    text = ["Use /data/plan.csv, then `/data/my plan.csv`.", "and ~/notes.txt."]
    for path in ("/data/plan.csv", "/data/my plan.csv", "~/notes.txt"):
        assert names_file(path, text), path
    for path in ("plan.csv", "/data", "/data/plan", "/plan.csv", "/etc/hosts", "", "/data/plan.csv.bak"):
        assert not names_file(path, text), path
