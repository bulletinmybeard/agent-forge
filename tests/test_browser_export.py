"""A run as a Playwright test: what is written, and that it runs."""

from __future__ import annotations

import ast
import asyncio
import re
import shutil
import subprocess
import sys
import time

import pytest

from agentforge.browser import engine as engine_module
from agentforge.browser.engine import BadCall, BrowserEngine, StepFailed, _same_path
from tests.browser_site import PASSWORD, site
from tests.browser_world import SITE, FakeHub, build
from web.server.browser.export import address_pattern, export, usable
from web.server.browser.hub import CommandFailed
from web.server.browser.service import Refused
from web.server.queue.models import JobStatus

ALL = ("python", "javascript", "typescript")


def made_run(*steps, **values):
    rows = []
    for number, (kind, detail, *rest) in enumerate(steps, 1):
        ok = rest[0] if rest else True
        rows.append({"id": f"s{number}", "number": number, "kind": kind, "detail": detail, "ok": ok, "url": ""})
    return {"id": "r", "start_url": SITE, "created_at": "2027-01-01T10:00:00+00:00", "steps": rows, **values}


def opened(**detail):
    return ("act", {"action": "open", "target": SITE, **detail})


def written(run, language="python", ids=None):
    return export(run, usable(run) if ids is None else ids, language)


def every_kind():
    dot = {"css": ".dots > div:nth-of-type(2)"}
    return made_run(
        opened(),
        ("act", {"action": "fill", "target": {"label": "Email"}, "value": "a@example.com", "stable": {"label": "Email"}}),
        ("secret", {"target": {"label": "Password"}, "label": "Shop password", "host": "shop.example.com"}),
        ("act", {"action": "click", "target": {"css": ".dot"}, "error": "2 elements match"}, False),
        ("act", {"action": "click", "target": {"css": ".dot", "nth": 1}, "stable": dot}),
        ("act", {"action": "click", "target": {"text": "Help"}, "stable": {"testid": "help"}, "tab": "new"}),
        ("act", {"action": "select", "target": {"label": "Size"}, "value": "L", "stable": {"label": "Size"}}),
        ("act", {"action": "check", "target": {"css": "#a"}, "value": "false", "stable": {"css": "#a"}}),
        ("act", {"action": "press", "value": "Enter"}),
        ("act", {"action": "scroll", "value": "down"}),
        ("act", {"action": "back"}),
        ("check", {"kind": "url", "expected": "/cart"}),
        ("check", {"kind": "text", "expected": "Thank you"}),
        ("check", {"kind": "visible", "target": {"role": "button", "name": "Pay"}}),
        ("check", {"kind": "hidden", "target": {"css": ".error"}}),
        ("check", {"kind": "value", "target": {"css": "h1"}, "expected": "Right", "control": "text", "found": "Wrong"}, False),
        ("check", {"kind": "changed", "target": {"css": "h2"}, "expected": "Old", "control": "text"}),
        ("check", {"kind": "status", "expected": "POST /api/login 200"}),
        ("check", {"kind": "status", "expected": "200"}),
        ("check", {"kind": "no_console_errors"}),
        ("request", {"method": "GET", "url": "/api/me", "expect_status": 200, "sent": []}),
    )  # fmt: skip


PYTHON = [
    'page.goto("https://shop.example.com")',
    'page.get_by_label("Email", exact=True).fill("a@example.com")',
    'page.get_by_label("Password", exact=True).fill(test_password)',
    'page.locator(".dots > div:nth-of-type(2)").click()',
    "with page.expect_popup() as popup:",
    "page = popup.value",
    'page.get_by_label("Size", exact=True).select_option("L")',
    'page.locator("#a").set_checked(False)',
    'page.keyboard.press("Enter")',
    "page.mouse.wheel(0, 600)",
    "page.go_back()",
    'expect(page).to_have_url(re.compile("^[a-z]+://[^/?#]+/cart/?([?#].*)?$"))',
    'expect(page.locator("body")).to_contain_text("Thank you", ignore_case=True, use_inner_text=True)',
    'expect(page.get_by_role("button", name="Pay").filter(visible=True).first).to_be_visible()',
    'expect(page.locator(".error").filter(visible=True)).to_have_count(0)',
    "# Failed in the run this comes from: Wrong",
    'expect(page.locator("h1").filter(visible=True)).to_have_text("Right", use_inner_text=True)',
    'expect(page.locator("h2").filter(visible=True)).not_to_contain_text("Old", ignore_case=True)',
    "assert console_errors == []",
    'assert page.request.fetch("https://shop.example.com/api/me", method="GET").status == 200',
]
SCRIPT = [
    'await page.goto("https://shop.example.com");',
    'await page.getByLabel("Password", { exact: true }).fill(test_password);',
    "page = await popup6;",
    'await page.getByLabel("Size", { exact: true }).selectOption("L");',
    'await expect(page.getByRole("button", { name: "Pay" }).filter({ visible: true }).first()).toBeVisible();',
    'await expect(page.locator("h2").filter({ visible: true })).not.toContainText("Old", { ignoreCase: true });',
    "expect(consoleErrors).toEqual([]);",
]


def test_every_kind_of_step():
    python = written(every_kind())
    lines = [line.strip() for line in python["text"].splitlines()]
    assert [line for line in PYTHON if line not in lines] == []
    assert '".dot"' not in python["text"]  # the try that did not work
    ast.parse(python["text"])
    assert python["name"] == "test_shop_example_com_2027_01_01.py"
    assert python["passwords"] == [{"name": "TEST_PASSWORD", "label": "Shop password"}] and python["gaps"] == []
    for language, name in (("javascript", "spec.js"), ("typescript", "spec.ts")):
        script = written(every_kind(), language)
        lines = [line.strip() for line in script["text"].splitlines()]
        assert [line for line in SCRIPT if line not in lines] == []
        assert script["name"] == f"shop-example-com-2027-01-01.{name}"


def test_what_can_be_ticked():
    run = every_kind()
    able = usable(run)
    assert "s4" not in able and "s16" in able and len(able) == 20
    only = written(run, ids=["s1", "s4"])
    assert ".dot" not in only["text"] and only["gaps"] == ["No check is ticked, so this test proves nothing."]
    # Without the first page the test opens the one the step was on.
    run["steps"][1]["url"] = f"{SITE}/login"
    assert f'page.goto("{SITE}/login")' in written(run, ids=["s5"])["text"]


def test_gaps_are_named():
    run = made_run(
        opened(fresh=False),
        ("takeover", {"pages": []}),
        ("act", {"action": "click", "target": {"css": ".a"}}),
        ("request", {"method": "POST", "url": "/api/x", "sent": ["body"]}),
        ("act", {"action": "goto", "value": f"{SITE}/?password=hunter-example"}),
        ("check", {"kind": "text", "expected": "You typed (secret)"}),
        ("check", {"kind": "value", "target": {"css": "#p"}, "expected": "hunter-example", "control": "password"}),
    )
    for language in ALL:
        made = written(run, language)
        gaps = " ".join(made["gaps"])
        for words in ("already open", "took over", "body or headers", "Step 5", "Step 6", "Step 7", "the model used"):
            assert words in gaps
        assert "hunter-example" not in made["text"] + gaps and made["text"].count("TODO") == 5


def test_text_from_a_page_stays_text(tmp_path):
    nasty = 'a"\'`${process.exit(3)}\\ {x}\n#\u2028*/ """ end'
    run = made_run(
        opened(),
        ("act", {"action": "click", "target": {"text": nasty}, "stable": {"text": nasty}, "expect": nasty}),
        ("check", {"kind": "text", "expected": nasty, "found": nasty}, False),
    )
    tree = ast.parse(written(run)["text"])
    texts = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)]
    assert texts.count(nasty) == 2
    node = shutil.which("node")
    if node:
        file = tmp_path / "a.mjs"
        file.write_text(written(run, "javascript")["text"])
        assert subprocess.run([node, "--check", file], capture_output=True).returncode == 0


@pytest.mark.parametrize("wanted", ["/cart", "/", "*/cart", SITE, f"{SITE}/cart", "/cart?a=1", "/c*t", "/a[1]"])
def test_the_address_rule_is_the_same(wanted):
    pattern = re.compile(address_pattern(wanted))
    for path in ("", "/", "/cart", "/cart/", "/cart?a=1", "/cart?a=2", "/other", "/x/cart", "/a[1]", "/?next=/cart"):
        url = f"{SITE}{path}"
        assert bool(pattern.search(url)) == _same_path(url, wanted), (wanted, url)


# -- Replay ------------------------------------------------------------------


@pytest.fixture
def world(tmp_path, monkeypatch):
    made = build(tmp_path, monkeypatch)
    yield made
    made.chat.engine.dispose()


async def a_run(world):
    await world.service.command("s1", "start", {"url": SITE})
    await world.service.command("s1", "check", {"kind": "text", "expected": "Hello"})
    await world.service.command("s1", "finish", {})
    return world.db.runs("s1")[0]


async def until_done(world):
    for _ in range(100):
        await asyncio.sleep(0.01)
        runs = world.db.runs("s1")
        if len(runs) > 1 and runs[-1]["status"] == "done":
            return runs[-1]
    raise AssertionError("the replay did not end")


def test_a_replay_is_a_run_without_a_message_in_the_chat(world):
    async def run():
        first = await a_run(world)
        with pytest.raises(Refused, match="still working"):
            await world.service.replay("s1", first["id"], usable(first), {}, [], go=True)
        world.jobs.update_status("job-s1", JobStatus.DONE)
        with pytest.raises(Refused, match="no such"):
            await world.service.replay("s2", first["id"], usable(first), {}, [], go=True)
        before = len(world.results())
        plan = await world.service.replay("s1", first["id"], usable(first), {}, [], go=False)
        assert plan == {"machine": "laptop", "hosts": [], "passwords": []} and len(world.db.runs("s1")) == 1
        await world.service.replay("s1", first["id"], usable(first), {}, [], go=True)
        again = await until_done(world)
        assert again["verdict"] == "passed" and len(again["steps"]) == 2
        assert again["steps"][0]["detail"]["replay_of"] == first["id"]
        assert len(world.results()) == before

    asyncio.run(run())


def test_a_replay_asks_first_and_stops_at_a_failed_step(world):
    async def run():
        await world.service.command("s1", "start", {"url": SITE})
        question = {"host": "shop.example.com", "private": False}
        click = {"action": "click", "target": {"text": "Go"}, "yes": question}
        await world.service.command("s1", "act", click)
        await world.service.command("s1", "check", {"kind": "text", "expected": "Hello"})
        await world.service.command("s1", "finish", {})
        world.jobs.update_status("job-s1", JobStatus.DONE)
        first = world.db.runs("s1")[0]
        plan = await world.service.replay("s1", first["id"], usable(first), {}, [], go=False)
        assert [host["host"] for host in plan["hosts"]] == ["shop.example.com"]
        with pytest.raises(Refused, match="missing"):
            await world.service.replay("s1", first["id"], usable(first), {}, [], go=True)
        world.hub.answers["act"] = CommandFailed("no such button", False)
        await world.service.replay("s1", first["id"], usable(first), {}, ["shop.example.com"], go=True)
        again = await until_done(world)
        # The check after it would pass, and prove nothing.
        assert again["verdict"] == "failed" and len(again["steps"]) == 2

    asyncio.run(run())


# -- With Chrome ---------------------------------------------------------------


class EngineHub(FakeHub):
    def __init__(self, engine):
        super().__init__("laptop")
        self.engine = engine

    async def send(self, name, command, args, *, timeout=60, run_id=None):
        if command == "stop":
            return None
        try:
            result = getattr(self.engine, command)(**args)
            return await result if asyncio.iscoroutine(result) else result
        except StepFailed as exc:
            raise CommandFailed(str(exc), isinstance(exc, BadCall)) from None


CONFTEST = """
import pytest
from playwright.sync_api import sync_playwright

@pytest.fixture
def page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        yield browser.new_page()
        browser.close()
"""


def with_chrome(tmp_path, monkeypatch, steps):
    monkeypatch.setattr(engine_module, "CHECK_SECONDS", 2)

    async def go():
        world = build(tmp_path, monkeypatch, allowed_hosts=("localhost",))
        engine = BrowserEngine(world.settings)
        try:
            await engine.probe()
        except StepFailed:
            pytest.skip("no Chrome here")
        world.service.hub = world.hub = EngineHub(engine)
        try:
            with site() as server:
                await steps(world, server)
        finally:
            await engine.close()
            world.chat.engine.dispose()

    asyncio.run(asyncio.wait_for(go(), 100))


async def run_file(tmp_path, made, **env):
    folder = tmp_path / "exported"
    folder.mkdir(exist_ok=True)
    (folder / "conftest.py").write_text(CONFTEST)
    (folder / made["name"]).write_text(made["text"])
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", "/dev/null", str(folder / made["name"]),
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), **env}, stdout=-1, stderr=-2, cwd=folder,
    )  # fmt: skip
    output, _ = await process.communicate()
    return process.returncode, output.decode()


@pytest.mark.slow_browser
def test_a_slider_is_exported_replayed_and_run(tmp_path, monkeypatch):
    async def steps(world, server):
        async def do(name, **args):
            return await world.service.command("s1", name, args)

        await do("start", url=f"{server.url}/slider")
        await do("act", action="click", target={"css": ".dot-not-selected", "nth": 2})
        await do("check", kind="changed", target={"css": ".headline"}, expected="First slide")
        # The same target now means the first dot.
        await do("act", action="click", target={"css": ".dot-not-selected", "nth": 1})
        await do("act", action="click", target={"css": ".dot-not-selected", "nth": 1})
        await do("check", kind="value", target={"text": "Second slide"}, expected="Second slide")
        await do("act", action="click", target={"role": "button", "name": "Same", "nth": 2})
        await do("act", action="click", target={"text": "Inside"})
        await do("check", kind="text", expected="Done")
        await do("finish")
        run = world.db.runs("s1")[0]
        assert run["verdict"] == "passed"
        saved = [step["detail"].get("stable") for step in run["steps"]]
        assert saved[1] == {"css": ".dots > div:nth-of-type(3)"}
        assert saved[3] == {"css": ".dots > div:nth-of-type(1)"} and saved[4] == {"css": ".dots > div:nth-of-type(2)"}
        assert "text" not in saved[5]
        assert saved[6] == {"css": "#second > button"} and saved[7] == {"role": "button", "name": "Inside"}

        made = written(run)
        code, output = await run_file(tmp_path, made)
        assert code == 0, output
        world.jobs.update_status("job-s1", JobStatus.DONE)
        await world.service.replay("s1", run["id"], usable(run), {}, [], go=True)
        for _ in range(300):
            await asyncio.sleep(0.1)
            if (again := world.db.runs("s1")[-1])["id"] != run["id"] and again["status"] == "done":
                break
        assert again["verdict"] == "passed" and [step["ok"] for step in again["steps"]] == [True] * len(run["steps"])

    with_chrome(tmp_path, monkeypatch, steps)


@pytest.mark.slow_browser
def test_a_login_keeps_its_password_out_and_a_bug_stays_red(tmp_path, monkeypatch):
    async def steps(world, server):
        async def do(name, **args):
            return await world.service.command("s1", name, args)

        async def answer(held, request_id):
            return PASSWORD

        monkeypatch.setattr(world.service, "_secret_answer", answer)
        monkeypatch.setattr(world.service, "_named", lambda _session: [f"{server.url}/api/me", f"{server.url}/slider"])
        monkeypatch.setattr(world.service, "_written", lambda _session: ["Log in as tester"])
        await do("start", url=f"{server.url}/frame")
        await do("act", action="fill", target={"label": "Email"}, value="tester")
        await do("secret", target={"label": "Password"}, label="Password for tester")
        await do("act", action="click", target={"role": "button", "name": "Sign in"})
        await do("check", kind="visible", target={"text": "Welcome"})
        await do("check", kind="text", expected="Welcome")
        await do("check", kind="status", expected="POST /login 302")
        await do("request", method="GET", url="/api/me", expect_status=200)
        await do("finish")
        good = world.db.runs("s1")[0]
        assert good["verdict"] == "passed"
        for language in ALL:
            assert PASSWORD not in written(good, language)["text"]
        code, output = await run_file(tmp_path, written(good), TEST_PASSWORD=PASSWORD)
        assert code == 0, output
        code, output = await run_file(tmp_path, written(good))
        assert code == 1 and "Set TEST_PASSWORD" in output

        await do("start", url=f"{server.url}/slider")
        await do("check", kind="value", target={"text": "First slide"}, expected="Welcome back")
        await do("finish")
        code, output = await run_file(tmp_path, written(world.db.runs("s1")[1]).copy())
        assert code == 1 and "Welcome back" in output and "First slide" in output

    with_chrome(tmp_path, monkeypatch, steps)


@pytest.mark.slow_browser
def test_checks_need_real_text(tmp_path, monkeypatch):
    async def steps(world, server):
        async def check(**args):
            return await world.service.command("s1", "check", args)

        await world.service.command("s1", "start", {"url": f"{server.url}/slider"})
        described = {"kind": "value", "target": {"css": ".headline"}, "expected": "the headline of the active slide"}
        with pytest.raises(Refused, match="description"):
            await check(**described)
        assert len(world.db.runs("s1")[0]["steps"]) == 1
        assert (await check(**described))["ok"] is False
        # A dot has a state and no text. When the text is what is missing, the second try counts.
        dot_text = {"kind": "value", "target": {"css": ".dot-selected"}, "expected": "First slide"}
        with pytest.raises(Refused, match="no text at all"):
            await check(**dot_text)
        assert (await check(**dot_text))["ok"] is False
        with pytest.raises(Refused, match="did not show"):
            await check(kind="changed", target={"css": ".headline"}, expected="Some other text")
        dot = {"action": "click", "target": {"css": ".dot-selected"}}
        await world.service.command("s1", "act", dot)
        # The first dot was already selected, so nothing moved.
        assert (await check(kind="changed", target={"css": ".headline"}, expected="First slide"))["ok"] is False

    with_chrome(tmp_path, monkeypatch, steps)


@pytest.mark.slow_browser
def test_a_named_file_is_uploaded_and_exported(tmp_path, monkeypatch):
    plan = tmp_path / "plan one.csv"
    plan.write_text("port,42\nlabel,Test A")
    other = tmp_path / "other.csv"
    other.write_text("not for the site")

    async def steps(world, server):
        async def upload(target, path):
            return await world.service.command("s1", "act", {"action": "upload", "target": target, "value": str(path)})

        monkeypatch.setattr(world.service, "_written", lambda _session: [f"Import {plan}, please"])
        field, button = {"label": "Plan"}, {"role": "button", "name": "Pick a file"}
        await world.service.command("s1", "start", {"url": f"{server.url}/upload"})
        with pytest.raises(Refused, match="full path the user wrote"):
            await upload(field, other)
        for action in ("click", "fill"):
            with pytest.raises(Refused, match='"upload"'):
                await world.service.command("s1", "act", {"action": action, "target": field, "value": str(plan)})
        for target, shown in (
            (field, "plain: port,42"),
            (button, "covered: port,42"),
            ({"css": "#covered"}, "covered"),
        ):
            assert not (await upload(target, plan)).get("error")
            assert (await world.service.command("s1", "check", {"kind": "text", "expected": shown}))["ok"]
        for name in ("plan one.csv", "C:\\fakepath\\plan one.csv"):
            named = {"kind": "value", "target": field, "expected": name}
            assert (await world.service.command("s1", "check", named))["ok"]
        # A paragraph shows the line break as a space.
        lines = {"kind": "value", "target": {"css": "#out"}, "expected": "covered: port,42\nlabel,Test A"}
        assert (await world.service.command("s1", "check", lines))["ok"]
        for target in ({"css": "#covered"}, button):
            assert "already selected" in str((await upload(target, plan))["changes"])
        await world.service.command("s1", "finish", {})
        run = world.db.runs("s1")[0]
        assert run["verdict"] == "passed"
        assert "chooser" in written(run, "javascript")["text"] and "setInputFiles" in written(run, "typescript")["text"]
        code, output = await run_file(tmp_path, written(run))
        assert code == 0, output
        world.jobs.update_status("job-s1", JobStatus.DONE)
        await world.service.replay("s1", run["id"], usable(run), {}, [], go=True)
        for _ in range(300):
            await asyncio.sleep(0.1)
            if (again := world.db.runs("s1")[-1])["id"] != run["id"] and again["status"] == "done":
                break
        assert again["verdict"] == "passed"

    with_chrome(tmp_path, monkeypatch, steps)


@pytest.mark.slow_browser
def test_numbered_elements(tmp_path, monkeypatch):
    async def steps(world, server):
        async def do(name, **args):
            return await world.service.command("s1", name, args)

        async def check(kind, target, expected=""):
            return await do("check", kind=kind, target=target, expected=expected)

        def number(outline, text):
            line = next(line for line in outline.split("\n") if text in line)
            found = re.search(r"\[((?:f\d+)?e\d+)\]", line)
            assert found
            return found[1]

        await do("start", url=f"{server.url}/table")
        page = (await do("read", what="page"))["text"]
        cell, row = number(page, "Port 1: A Free"), number(page, "row ")
        second = number([line for line in page.split("\n") if "Show details" in line][1], "Show details")
        count, frame = number(page, "2 rows"), number(page, "In frame")
        remove = number(page, "Remove first")

        # Nothing of this is a step, and nothing waits for 10 seconds.
        started = time.monotonic()
        for target in ({"ref": "e999"}, "e999", '{"ref": "e999"}'):
            with pytest.raises(Refused, match="no e999"):
                await do("act", action="click", target=target)
        with pytest.raises(Refused, match=rf"and more.* {cell} \(cell\)"):
            await check("value", {"ref": row}, "Port 1: A Free")
        with pytest.raises(Refused, match=rf"^2 elements match.* {cell} \(cell\)"):
            await check("value", {"css": "tr"}, "Port 1: A Free")
        assert time.monotonic() - started < 6
        for kind, target in (("value", {"css": "tbody td.port"}), ("visible", {"css": ".made-up"})):
            with pytest.raises(Refused, match="repeat the same check"):
                await check(kind, target, "Port 2" if kind == "value" else "")
        assert len(world.db.runs("s1")[0]["steps"]) == 1

        assert (await check("value", {"ref": cell}, "Port 1: A Free"))["ok"]
        assert (await check("visible", {"ref": second}))["ok"]
        await do("act", action="click", target={"ref": frame})
        # A step that reads names itself does not end the numbers.
        await do("act", action="click", target=f"[{remove}]")
        assert (await check("changed", {"ref": count}, "2 rows"))["ok"]
        assert (await check("value", {"ref": count}, "1 row"))["ok"]
        assert (await check("hidden", {"ref": cell}))["ok"]
        with pytest.raises(Refused, match=f"no {cell}"):
            await do("act", action="click", target={"ref": cell})
        await do("finish")
        run = world.db.runs("s1")[0]
        assert run["verdict"] == "passed"
        assert run["steps"][1]["detail"]["target"] == {"ref": cell, "role": "cell", "name": "Port 1: A Free"}
        for language in ALL:
            assert not re.search(r"TODO|ref", written(run, language)["text"])
        code, output = await run_file(tmp_path, written(run))
        assert code == 0, output
        world.jobs.update_status("job-s1", JobStatus.DONE)
        await world.service.replay("s1", run["id"], usable(run), {}, [], go=True)
        for _ in range(300):
            await asyncio.sleep(0.1)
            if (again := world.db.runs("s1")[-1])["id"] != run["id"] and again["status"] == "done":
                break
        assert again["verdict"] == "passed"

        # A new page has new numbers. What is wrong there still counts, at the second try.
        await do("start", url=f"{server.url}/table")
        with pytest.raises(Refused, match="Use browser_read"):
            await do("act", action="click", target={"ref": count})
        with pytest.raises(Refused, match="repeat the same check"):
            await check("visible", {"css": ".missing"})
        assert not (await check("visible", {"css": ".missing"}))["ok"]

    with_chrome(tmp_path, monkeypatch, steps)
