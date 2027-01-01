"""Live picture and the user's own input with a real Chrome."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import pytest

from agentforge.browser import BrowserSettings
from agentforge.browser.engine import BrowserEngine
from tests.browser_site import PASSWORD, site

pytestmark = pytest.mark.slow_browser


class Seen:
    def __init__(self):
        self.pictures, self.events = [], []

    def picture(self, data):
        self.pictures.append(data)

    def event(self, name, data):
        self.events.append((name, data))

    async def until(self, true, seconds=8):
        async with asyncio.timeout(seconds):
            while not true():
                await asyncio.sleep(0.02)


def play(work, allowed=("localhost",)):
    async def run():
        with site() as server:
            seen = Seen()
            browser = BrowserEngine(BrowserSettings(enabled=True, allowed_hosts=allowed), seen.event, seen.picture)
            try:
                await work(browser, server, seen)
            finally:
                await browser.close()

    asyncio.run(run())


async def middle(browser, css):
    """The middle of an element as parts of the page."""
    box = await browser._page.locator(css).first.bounding_box()
    return {"x": (box["x"] + box["width"] / 2) / 1280, "y": (box["y"] + box["height"] / 2) / 800}


async def click(browser, css):
    at = await middle(browser, css)
    await browser.input("mouse", action="down", **at)
    await browser.input("mouse", action="up", **at)


def test_pictures():
    async def work(browser, server, seen):
        await browser.watch(True)
        await browser.open(f"{server.url}/moving")
        await seen.until(lambda: seen.pictures)
        assert seen.pictures[0][:2] == b"\xff\xd8"
        # None without an acknowledgement, even though the page moves.
        await asyncio.sleep(0.5)
        waiting = len(seen.pictures)
        await asyncio.sleep(0.5)
        assert len(seen.pictures) == waiting
        for _ in range(5):
            before = len(seen.pictures)
            await browser.ack()
            await seen.until(lambda before=before: len(seen.pictures) > before)
        # A new tab is followed.
        await browser.open(f"{server.url}/tab")
        await seen.until(lambda: seen.events and seen.events[-1][1]["url"].endswith("/tab"))
        before = len(seen.pictures)
        await browser._page.context.new_page()
        await seen.until(lambda: len(seen.pictures) > before)
        await browser.watch(False)
        await asyncio.sleep(0.2)
        before = len(seen.pictures)
        await browser.open(f"{server.url}/moving")
        await asyncio.sleep(0.5)
        assert len(seen.pictures) == before

    play(work)


def test_signing_in_by_hand(caplog):
    async def work(browser, server, seen):
        await browser.open(f"{server.url}/login")
        await browser.input("text", text="nothing")
        await browser.control(True)
        await click(browser, "input:not([type=password])")
        for letter in "üser":
            await browser.input("text", text=letter)
        await browser.input("text", text=" from the clipboard")
        name = await browser._page.locator("input:not([type=password])").first.input_value()
        assert name == "üser from the clipboard"
        await browser.input("key", key="ControlOrMeta+A")
        await browser.input("key", key="Backspace")
        assert await browser._page.locator("input:not([type=password])").first.input_value() == ""
        await browser.input("text", text="sample")
        await click(browser, "input[type=password]")
        await browser.input("text", text=PASSWORD)
        outline = await browser.read()
        assert PASSWORD not in outline
        await browser.input("key", key="Enter")
        await seen.until(lambda: urlsplit(browser.state()["url"]).path == "/home")
        await asyncio.sleep(0.3)
        visited = (await browser.control(False))["visited"]
        assert visited[-1].endswith("/home") and "?" not in "".join(visited)
        texts = [await browser.read(what) for what in ("page", "network", "console")]
        assert PASSWORD not in "".join(texts) + str(visited) + str(seen.events)
        await browser.input("text", text="ignored without control")

    with caplog.at_level(logging.DEBUG, logger="agentforge"):
        play(work)
    assert PASSWORD not in caplog.text


def test_private_hosts_stay_closed():
    async def work(browser, server, seen):
        await browser.open(f"{server.url}/login")
        await browser.control(True)
        port = urlsplit(server.url).port
        await browser._page.evaluate(f"location.href = 'http://127.0.0.1:{port}/home'")
        await seen.until(lambda: any(name == "refused" for name, _ in seen.events))
        assert "/home" not in server.paths

    play(work)


def test_wheel_and_double_click():
    async def work(browser, server, _seen):
        await browser.open(f"{server.url}/long")
        await browser.control(True)
        await browser.input("wheel", x=0.5, y=0.5, dx=0, dy=300)
        await asyncio.sleep(0.4)
        assert await browser._page.evaluate("scrollY") > 0
        await browser._page.evaluate("ondblclick = () => { document.title = 'twice' }")
        for clicks in (1, 2):
            await browser.input("mouse", action="down", x=0.5, y=0.5, clicks=clicks)
            await browser.input("mouse", action="up", x=0.5, y=0.5, clicks=clicks)
        assert await browser._page.title() == "twice"

    play(work)
