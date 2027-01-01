"""One temporary Chrome: actions, checks, what the page shows, and pictures of it.

Everything that leaves this module as text goes through ``_clean``, which cuts out passwords
the user typed into a prompt.
"""

from __future__ import annotations

import asyncio
import base64
import html
import json
import logging
import os
import re
import time
from collections import deque
from collections.abc import Awaitable, Callable
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, get_args, get_type_hints
from urllib.parse import quote, quote_plus, urljoin, urlsplit

from playwright.async_api import Browser, BrowserContext, ElementHandle, Frame, Locator, Page, async_playwright
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout

from . import BROKEN_CONTROL, BrowserSettings
from .addresses import address, is_named
from .credentials import ASK_FOR_IT, NO_RESET, TWICE, is_reset, is_reset_address, sent_logins
from .hosts import classify, with_scheme
from .proxy import FilterProxy
from .targets import check_shape, frame_path, locate, numbered, short_numbers, stable_target

logger = logging.getLogger(__name__)

MAX_TEXT = 12_000
MAX_OUTLINE = 18_000  # the numbers take room
ACTION_SECONDS = 15
CHECK_SECONDS = 10
LOAD_SECONDS = 30
ACTIONS = ("goto", "click", "fill", "select", "upload", "check", "press", "scroll", "back")
CHECKS = ("url", "text", "visible", "hidden", "value", "changed", "status", "no_console_errors")
ROLES = frozenset(get_args(get_type_hints(Page.get_by_role)["role"]))
_TARGET_KEYS = {"role", "name", "label", "text", "css", "nth"}
_HIDDEN_HEADERS = {"cookie", "set-cookie", "authorization", "proxy-authorization"}
_SHOWN = 300
_ERROR_SHOWN = 1500
# Dev servers send an empty page first and the error a few seconds later.
_BLANK_SECONDS = 10
# Dev servers send the error a few seconds after the page, and sometimes before it listens. Then it never shows.
_RELOAD_SECONDS = 6
# innerText leaves out shadow roots, and that is where error overlays are.
# What a field holds. "shown" is what the user sees, and nothing for a password.
_HELD = """e => {
  if (e.type === 'checkbox' || e.type === 'radio') return {value: e.checked ? 'True' : 'False', shown: ''}
  if (e.tagName === 'SELECT') {
    const chosen = [...e.selectedOptions]
    return {value: chosen.map(o => o.value).join(), shown: chosen.map(o => o.label).join(', ')}
  }
  const value = e.value ?? e.innerText
  return {value, shown: e.type === 'password' ? '' : value}
}"""

# The same control after a reload, and when it is reached through its label or an option.
_WHICH = """e => {
  const c = e.control ?? e.closest('select') ?? e
  const at = [...c.ownerDocument.querySelectorAll(c.tagName)].indexOf(c)
  return [location.pathname, c.tagName, at, c.id, c.name].join('|')
}"""
_SITE_FAULT = "This is a fault of the site. You have one more try for it."
_BROKEN = (
    f"Not done. The site undid this twice, so {BROKEN_CONTROL}. That is a result, not a puzzle. "
    "Run the check that the user asked for once. Then go on with the next step that does not need this control, "
    "or call browser_finish when there is none."
)

_VISIBLE_TEXT = """() => {
  const parts = [document.body?.innerText ?? '']
  const look = root => {
    for (const host of root.querySelectorAll('*')) {
      if (!host.shadowRoot) continue
      for (const child of host.shadowRoot.children) {
        if (child.checkVisibility()) parts.push(child.innerText ?? '')
      }
      look(host.shadowRoot)
    }
  }
  look(document)
  return parts.join('\\n')
}"""


_HOST_NAME = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")
# Links and forms of a page, also inside shadow roots.
_OFFERED = """() => {
  const all = []
  const look = root => {
    for (const e of root.querySelectorAll('a[href], area[href]')) all.push(['GET', String(e.href)])
    for (const e of root.querySelectorAll('form')) {
      all.push([(e.getAttribute('method') || 'GET').toUpperCase(), new URL(e.getAttribute('action') || '', document.baseURI).href])
    }
    for (const e of root.querySelectorAll('*')) if (e.shadowRoot) look(e.shadowRoot)
  }
  look(document)
  return all.slice(0, 5000)
}"""


# "the headline of the active slide" is not what a page shows.
_DESCRIPTION = re.compile(r"(the|a|an|any|some)(\s+\S+){3,}", re.I)
# What fields hold, next to the text of the page. Passwords stay out.
_FIELD_TEXT = """() => [...document.querySelectorAll('input:not([type=password]), textarea, select')]
  .map(e => e.tagName === 'SELECT' ? (e.selectedOptions[0]?.label ?? '') : e.value).join('\\n')"""
_CONTROL = """e => e.type === 'password' ? 'password' : e.type === 'file' ? 'file' : e.tagName === 'SELECT' ? 'select'
  : ['INPUT', 'TEXTAREA'].includes(e.tagName) ? 'field' : 'text'"""


# A password field, or the user name next to it. A form with more fields is a registration, where only
# what is marked as a login counts.
_LOGIN_FIELD = """e => {
  const at = e.control ?? e
  if (!['INPUT', 'TEXTAREA'].includes(at.tagName)) return false
  if (at.type === 'password' || /username|password/.test(at.autocomplete || '')) return true
  const fields = [...(at.form ?? at.getRootNode()).querySelectorAll('input, textarea')].filter(field =>
    field.checkVisibility() && ['text', 'email', 'tel', 'password', 'number'].includes(field.type))
  return fields.includes(at) && fields.length <= 3 && fields.filter(field => field.type === 'password').length === 1
}"""
# The login that an element belongs to. Two password fields are a registration or a new password.
_LOGIN_OF = """e => {
  const at = e.closest('button, input, textarea') ?? e.control ?? e
  const form = at.form ?? at.closest('form')
  const fields = [...(form ?? at.getRootNode()).querySelectorAll('input')].filter(field => field.checkVisibility())
  const passwords = fields.filter(field => field.type === 'password')
  if (passwords.length !== 1) return null
  const user = fields.find(field => ['text', 'email', 'tel', 'number'].includes(field.type))
  return {user: user?.value ?? '', filled: !!passwords[0].value, password: at === passwords[0], is_user: at === user,
    button: !!form && ['BUTTON', 'INPUT'].includes(at.tagName) && ['submit', 'image'].includes(at.type)}
}"""
_ASKS_PASSWORD = (
    """() => [...document.querySelectorAll('input[type=password]')].some(field => field.checkVisibility())"""
)
MAX_LOGINS = 2
_SENT_BACK_AFTER = 1.5  # seconds, in which a page can still change the text
_IS_FILE = "e => { const at = e.control ?? e; return at.tagName === 'INPUT' && at.type === 'file' }"
USE_UPLOAD = (
    'Not done. This is a file field. Use browser_act with the action "upload" and the full path of the file in value.'
)
NOT_NAMED = (
    "Not done. Only a file whose full path the user wrote in the chat can be uploaded. Never pick or guess another "
    "one. Finish the run and ask for the path."
)
# What a control says about itself and where it leads.
_SAYS = """e => {
  const at = e.closest('a, button, [role=button], [role=link], input') ?? e
  const text = [at.innerText, at.type === 'password' ? '' : at.value, at.title, at.ariaLabel, at.id, at.name]
  const leads = [at.getAttribute('href'), at.getAttribute('formaction'), at.form?.getAttribute('action')]
  return {text: text.filter(Boolean).join('\\n').slice(0, 500), leads: leads.filter(Boolean)}
}"""


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


class _NoTarget(str):
    """What a check found when it did not name exactly one element."""


class StepFailed(Exception):
    """A step did not work. The text is for the model."""


class BadCall(StepFailed):
    """The step makes no sense as asked, so nothing was tried."""


def _first_line(exc: BaseException) -> str:
    text = str(exc).strip().split("\nCall log")[0].splitlines()
    return re.sub(r"^\w+(\.\w+)?: ", "", text[0]) if text else type(exc).__name__


def _cut(text: str, limit: int = MAX_TEXT) -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit].rsplit(chr(10), 1)[0]}\n[cut: {len(text) - limit} more characters]"


def _same_path(url: str, wanted: str) -> bool:
    """``/path``, a full address, or either with ``*``. The query only counts when *wanted* has one."""
    at = urlsplit(url)
    found = at.path or "/"
    if not wanted.startswith("/"):
        found = f"{at.scheme}://{at.netloc}{found}"
        # "*/login" already covers the scheme and the host.
        wanted = wanted if wanted.startswith("*") else with_scheme(wanted)
        if not wanted.startswith("*") and wanted.count("/") == 2:
            wanted += "/"
    if "?" in wanted:
        found += f"?{at.query}"
    # [ is common in addresses, and means something else to fnmatch.
    pattern = wanted.replace("[", "[[]").replace("?", "[?]")
    return fnmatchcase(found, pattern) or fnmatchcase(found.rstrip("/"), pattern.rstrip("/"))


class BrowserEngine:
    def __init__(
        self,
        settings: BrowserSettings,
        on_event: Callable[[str, dict], Any] | None = None,
        on_picture: Callable[[bytes], Any] | None = None,
    ) -> None:
        self._settings = settings
        self._on_picture = on_picture or (lambda _picture: None)
        self._watched = False  # somebody looks at the live picture
        self._cast: Any = None  # the DevTools session that sends it
        self._cast_lock = asyncio.Lock()
        self._frame: int | None = None  # not acknowledged yet
        self._tasks: set[asyncio.Task] = set()
        self._controlled = False
        self._visited: list[str] = []
        self._refused_seen = 0
        self._allowed: tuple[str, ...] = settings.allowed_hosts
        self._approvals: list[str] = []
        self._on_event = on_event or (lambda _name, _data: None)
        self._playwright: Any = None
        self._browser: Browser | None = None
        self._context: BrowserContext | None = None
        self._page: Page | None = None
        self._proxy: FilterProxy | None = None
        self._size = (1280, 800)
        self._secrets: list[str] = []
        self._secret_targets: list[dict] = []
        self._open_hosts: set[str] = set()  # known without any password, so they stay readable
        self._seen: set[tuple[str, tuple[str, str]]] = set()  # method and address, from the site itself
        self._changes: list[str] = []
        self._network: deque[dict] = deque(maxlen=200)
        self._console: deque[str] = deque(maxlen=200)
        self._page_status: int | None = None
        self._reloaded: set[str] = set()
        self._before: deque[str] = deque(maxlen=20)  # what the page showed before each step
        self._described: set[tuple[str, str]] = set()  # checks that were sent back once
        self._refs: dict[str, tuple[ElementHandle, dict]] = {}  # the numbers of the outline
        self._level, self._found_in = 0, None  # how the last target was found
        self._used: dict | None = None  # a lasting name for the element of this step
        self._undone: dict[str, int] = {}  # controls that did not keep their input, and the tries
        # Per user name, over every fresh start: passwords typed and logins sent since the last one that worked.
        self._logins: dict[str, list[int]] = {}
        self._trying: str | None = None  # the user name of a login whose outcome is open

    # -- Life ----------------------------------------------------------------

    @property
    def proxy_url(self) -> str:
        return self._proxy.url if self._proxy else ""

    async def _launch(self, playwright: Any, **options) -> Browser:
        channel = os.environ.get("AGENTFORGE_BROWSER_CHANNEL", "").strip() or "chrome"
        try:
            return await playwright.chromium.launch(
                channel=channel,
                headless=not self._settings.show_window,
                # WebRTC would go around the proxy, and so would localhost.
                args=["--webrtc-ip-handling-policy=disable_non_proxied_udp", "--proxy-bypass-list=<-loopback>"],
                handle_sigint=False,
                handle_sigterm=False,
                handle_sighup=False,
                **options,
            )
        except PlaywrightError as exc:
            raise StepFailed(f"Chrome did not start: {_first_line(exc)}") from exc

    async def probe(self) -> str:
        """The version of Chrome on this machine. Raises ``StepFailed`` without one."""
        async with async_playwright() as playwright:
            browser = await self._launch(playwright)
            try:
                return browser.version
            finally:
                await browser.close()

    async def _start(self) -> None:
        if self._browser and self._browser.is_connected():
            return
        await self.close()
        self._proxy = FilterProxy(self._allowed)
        for host in self._approvals:
            self._proxy.approve(host)
        self._approvals = []
        server = await self._proxy.start()
        # Requests go through Node, which by itself does not know the local certificates that Chrome accepts.
        os.environ.setdefault("NODE_USE_SYSTEM_CA", "1")
        self._playwright = await async_playwright().start()
        login = {"server": server, "username": self._proxy.username, "password": self._proxy.password}
        browser = await self._launch(self._playwright, proxy=login)
        self._browser = browser
        browser.on("disconnected", lambda _browser: self._crashed(browser))

    def _crashed(self, browser: Browser) -> None:
        if self._browser is browser:
            self._on_event("crashed", {})

    def approve(self, host: str) -> None:
        """The user said yes to this private host. It holds until the browser closes."""
        if self._proxy:
            self._proxy.approve(host)
        else:
            self._approvals.append(host)

    async def classify(self, url: str, allowed: list[str]) -> dict:
        """Which kind of host this is. Asked here, since names can mean something else on the web app's machine."""
        self._allowed = tuple(allowed)
        if self._proxy:
            self._proxy.allowed = self._allowed
        try:
            rule = await classify(with_scheme(url), self._allowed)
        except ValueError as exc:
            raise StepFailed(self._clean(str(exc))) from None
        return {"host": rule.host, "port": rule.port, "listed": rule.listed, "private": rule.private}

    async def close(self) -> None:
        browser, self._browser = self._browser, None
        playwright, self._playwright = self._playwright, None
        proxy, self._proxy = self._proxy, None
        self._context = self._page = self._cast = self._frame = None
        self._controlled, self._visited = False, []
        self._reloaded.clear()
        self._undone.clear()
        self._secrets, self._secret_targets = [], []
        self._open_hosts.clear()
        self._seen.clear()
        self._clear_logs()
        for closing in (
            browser.close if browser else None,
            playwright.stop if playwright else None,
            proxy.stop if proxy else None,
        ):
            if closing:
                try:
                    await closing()
                except PlaywrightError as exc:
                    logger.info("closing the test browser: %s", _first_line(exc))

    def _clear_logs(self) -> None:
        self._changes = []
        self._network.clear()
        self._console.clear()

    def state(self) -> dict:
        if not self._page or self._page.is_closed():
            return {"open": False}
        tabs = [self._clean(page.url) for page in self._page.context.pages]
        return {"open": True, "url": self._clean(self._page.url), "title": self._title, "tabs": tabs}

    # -- What the page does --------------------------------------------------

    def _watch(self, page: Page) -> None:
        if self._page is not None:
            self._changes.append(f"A new tab opened: {page.url}")
        self._page = page
        page.on("close", lambda _page: self._tab_closed(page))
        page.on("dialog", lambda dialog: asyncio.ensure_future(self._dismiss(dialog)))
        page.on("console", self._logged)
        page.on("pageerror", lambda error: self._console.append(str(error)))
        page.on("response", self._answered)
        page.on("requestfailed", self._not_answered)
        page.on("framenavigated", self._moved)
        page.on("load", lambda _page: self._later(self._report(page)))
        self._later(self._start_cast())
        self._later(self._report(page))

    def _logged(self, message: Any) -> None:
        # Chrome asks for the icon by itself, a site without one has no error.
        if message.type == "error" and not str(message.location.get("url", "")).endswith("/favicon.ico"):
            self._console.append(message.text)

    def _tab_closed(self, page: Page) -> None:
        if self._page is page and self._context and self._context.pages:
            self._page = self._context.pages[-1]
            self._changes.append("The tab closed.")
            self._later(self._start_cast())
            self._later(self._report(self._page))

    def _later(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _moved(self, frame: Any) -> None:
        if not self._page or frame != self._page.main_frame:
            return
        # Shops and apps change the address without loading a page.
        self._later(self._report(self._page))
        if self._controlled:
            at = urlsplit(frame.url)
            # The query can hold what the user just typed into a form.
            page = f"{at.scheme}://{at.netloc}{at.path}"
            if at.scheme in ("http", "https") and self._visited[-1:] != [page]:
                self._visited.append(page)

    async def _report(self, page: Page) -> None:
        """Tell the viewers where the browser is."""
        try:
            title = await asyncio.wait_for(page.title(), 3)
        except (PlaywrightError, asyncio.TimeoutError):
            return
        if page is self._page:
            self._title = self._clean(title)
            self._on_event("state", self.state())

    async def _dismiss(self, dialog: Any) -> None:
        self._changes.append(f"The page showed a {dialog.type} dialog, which was dismissed: {dialog.message}")
        try:
            await dialog.dismiss()
        except PlaywrightError:
            pass

    def _answered(self, response: Any) -> None:
        self._report_refused()
        request = response.request
        if request.is_navigation_request() and self._page and request.frame == self._page.main_frame:
            self._page_status = response.status
        self._network.append({"method": request.method, "url": response.url, "status": response.status})
        self._seen.add((request.method, address(response.url)))
        if response.status >= 400 and not response.url.endswith("/favicon.ico"):
            self._changes.append(f"{request.method} {response.url} answered {response.status}")

    def _not_answered(self, request: Any) -> None:
        reason = request.failure or "failed"
        self._report_refused()
        # Chrome cancels requests of a page that is being left.
        if "ERR_ABORTED" in reason:
            return
        self._network.append({"method": request.method, "url": request.url, "status": reason})
        self._seen.add((request.method, address(request.url)))
        self._changes.append(f"{request.method} {request.url} failed: {reason}")

    def _report_refused(self) -> None:
        """The user has no other way to see why a page stays empty."""
        refused = self._proxy.refused if self._proxy else []
        if self._controlled and len(refused) > self._refused_seen:
            self._on_event("refused", {"host": refused[-1]})
        self._refused_seen = len(refused)

    # -- Live picture and the user's own input -------------------------------

    async def watch(self, on: bool) -> None:
        self._watched = on
        await self._start_cast()

    async def _start_cast(self) -> None:
        """From the current tab when somebody watches, else none."""
        async with self._cast_lock:
            old, self._cast, self._frame = self._cast, None, None
            try:
                if old:
                    await old.detach()
            except PlaywrightError:
                pass
            page, context = self._page, self._context
            if not self._watched or page is None or context is None or page.is_closed():
                return
            try:
                cast = await context.new_cdp_session(page)
                cast.on("Page.screencastFrame", lambda frame: self._framed(cast, frame))
                self._cast = cast
                await cast.send(
                    "Page.startScreencast", {"format": "jpeg", "quality": 60, "maxWidth": 1280, "maxHeight": 800}
                )
            except PlaywrightError as exc:
                logger.info("no live picture: %s", _first_line(exc))

    def _framed(self, cast: Any, frame: dict) -> None:
        if cast is self._cast:
            self._frame = frame["sessionId"]
            self._on_picture(base64.b64decode(frame["data"]))

    async def ack(self) -> None:
        """Chrome sends the next picture only after this."""
        frame, self._frame = self._frame, None
        if self._cast and frame is not None:
            try:
                await self._cast.send("Page.screencastFrameAck", {"sessionId": frame})
            except PlaywrightError:
                pass

    async def control(self, on: bool) -> dict:
        """The user takes over or hands back. Returns the pages that were visited in between."""
        if not on:
            await self._remember_passwords()
        visited, self._visited = self._visited, []
        self._controlled = on
        self._refused_seen = len(self._proxy.refused) if self._proxy else 0
        return {"visited": [self._clean(page) for page in visited[-50:]]}

    async def input(self, kind: str, **data: Any) -> None:
        """One movement, key or text of the user. *x* and *y* are parts of the page, from 0 to 1."""
        page = self._need_page()
        if not self._controlled:
            return
        size = page.viewport_size or {"width": self._size[0], "height": self._size[1]}
        x, y = (min(max(float(data.get(axis) or 0), 0.0), 1.0) for axis in ("x", "y"))
        x, y = x * size["width"], y * size["height"]
        action = data.get("action")
        if (kind, action) == ("mouse", "down") or (kind == "key" and data.get("key") == "Enter"):
            # This can submit a form, and the address or an error may then show what was typed.
            await self._remember_passwords()
        if kind == "mouse":
            await page.mouse.move(x, y)
            button = data.get("button") if data.get("button") in ("left", "middle", "right") else "left"
            clicks = min(max(int(data.get("clicks") or 1), 1), 3)
            if action == "down":
                await page.mouse.down(button=button, click_count=clicks)
            elif action == "up":
                await page.mouse.up(button=button, click_count=clicks)
        elif kind == "wheel":
            await page.mouse.move(x, y)
            await page.mouse.wheel(float(data.get("dx") or 0), float(data.get("dy") or 0))
        elif kind == "key":
            await page.keyboard.press(str(data.get("key") or ""))
        elif kind == "text":
            text = str(data.get("text") or "")
            # One by one the page also gets the key events. A pasted text goes in as a whole.
            await (page.keyboard.type(text) if len(text) == 1 else page.keyboard.insert_text(text))

    async def _remember_passwords(self) -> None:
        """What stands in password fields, whoever typed it, must not leave as text."""
        for frame in self._page.frames if self._page and not self._page.is_closed() else []:
            try:
                values = await frame.locator("input[type=password]").evaluate_all("all => all.map(e => e.value)")
            except PlaywrightError:
                continue
            for value in values:
                if len(value) > 3:
                    self._keep_secret(value)

    # -- Text that leaves ----------------------------------------------------

    def _keep_secret(self, value: str) -> None:
        if value not in self._secrets:
            self._secrets.append(value)
        for page in self._context.pages if self._context else []:
            self._open_hosts.update(urlsplit(frame.url).hostname or "" for frame in page.frames)

    def _is_open_host(self, name: str) -> bool:
        """A host the run was on before the password, or one below it. Other hosts could carry the password."""
        name = name.lower()
        return any(
            host and (name == host or name.endswith(f".{host.removeprefix('www.')}")) for host in self._open_hosts
        ) and not any(name in secret.lower() for secret in self._secrets)

    def _clean(self, text: str) -> str:
        """Without passwords. A host such as demo.example.com stays whole when the password is "demo"."""
        if not self._secrets:
            return text
        parts, end = [], 0
        for match in _HOST_NAME.finditer(text):
            if self._is_open_host(match[0]):
                parts += [self._without_secrets(text[end : match.start()]), match[0]]
                end = match.end()
        return "".join([*parts, self._without_secrets(text[end:])])

    def _without_secrets(self, text: str) -> str:
        for secret in self._secrets:
            component = quote(secret, safe="!*'()~-._")
            forms = {secret, html.escape(secret), json.dumps(secret)[1:-1], quote(secret), quote_plus(secret)}
            forms |= {component, quote(secret, safe="")}
            for form in sorted(forms, key=len, reverse=True):
                text = text.replace(form, "(secret)")
        return text

    def _failure(self, exc: BaseException) -> StepFailed:
        return (
            type(exc)(self._clean(str(exc)))
            if isinstance(exc, StepFailed)
            else StepFailed(self._clean(_first_line(exc)))
        )

    def _need_page(self) -> Page:
        if self._page is None or self._page.is_closed():
            raise StepFailed("No page is open.")
        return self._page

    async def _step(self, work: Callable[[], Awaitable[Any]]) -> dict:
        """Run *work* and report what it changed."""
        started = time.monotonic()
        self._changes, self._used = [], None
        before = self._page.url if self._page else ""
        refused = len(self._proxy.refused) if self._proxy else 0
        try:
            await work()
            await self._settle()
            if self._proxy and len(self._proxy.refused) > refused and self._blocked():
                raise PlaywrightError("blocked")
        except (PlaywrightError, StepFailed) as exc:
            blocked = self._proxy.refused[refused:] if self._proxy else []
            if blocked and not isinstance(exc, BadCall):
                raise StepFailed(
                    f"{blocked[-1]} is a private address that was not approved, so the browser did not connect to it."
                ) from None
            raise self._failure(exc) from None
        page = self._need_page()
        shows = await self._error_text()
        changes = list(dict.fromkeys(self._changes))
        if before and page.url != before:
            changes.insert(0, f"The address is now {page.url}")
        return {
            "url": self._clean(page.url),
            "title": self._title,
            "changes": [self._clean(change)[:_SHOWN] for change in changes[:12]],
            "elapsed_ms": round((time.monotonic() - started) * 1000),
            **({"status": self._page_status, "shows": shows} if shows else {}),
            **({"stable": self._used} if self._used else {}),
        }

    async def _text(self) -> str:
        """What the page and its frames show, in one line."""
        shown = []
        for frame in self._need_page().frames:
            try:
                shown.append(await asyncio.wait_for(frame.evaluate(_VISIBLE_TEXT), 3))
            except (PlaywrightError, asyncio.TimeoutError):
                continue
        return " ".join(" ".join(shown).split())

    async def _text_when_there(self, seconds: float | None = None) -> str:
        until = time.monotonic() + (_BLANK_SECONDS if seconds is None else seconds)
        while not (text := await self._text()) and time.monotonic() < until:
            await asyncio.sleep(0.2)
        return text

    async def _error_text(self) -> str:
        """The text of a page that the server answered with an error. Empty for every other page."""
        if (self._page_status or 0) < 400:
            return ""
        return self._clean(await self._text_when_there())[:_ERROR_SHOWN]

    def _blocked(self) -> bool:
        """The page itself was refused, not only something it loads."""
        return self._page_status == 403 or (self._page is not None and self._page.url.startswith("chrome-error:"))

    async def _settle(self) -> None:
        # A click returns before the page has reacted to it.
        await asyncio.sleep(0.3)
        page = self._need_page()
        try:
            await page.wait_for_load_state("load", timeout=5000)
        except PlaywrightError:
            pass
        try:
            self._title = self._clean(await asyncio.wait_for(page.title(), 3))
        except (PlaywrightError, asyncio.TimeoutError):
            self._title = ""

    _title = ""
    _typed_password = False
    _chooser = False  # the file went in through a dialog

    # -- Targets -------------------------------------------------------------

    @staticmethod
    def _parse(target: Any) -> dict:
        if isinstance(target, str) and target.strip():
            try:
                target = json.loads(target)
            except ValueError:
                raise BadCall('A target looks like {"role": "button", "name": "Sign in"}.') from None
        if isinstance(target, dict) and set(target) == {"stable"} and check_shape(target["stable"]):
            return target
        if isinstance(target, dict) and "ref" in target:
            return {"ref": str(target["ref"]).strip("[]")}
        if not isinstance(target, dict) or not target or set(target) - _TARGET_KEYS:
            raise BadCall(
                'A target needs "ref" with a number of browser_read, such as {"ref": "e12"}, or else one of "role" '
                '(with "name"), "label", "text" or "css".'
            )
        if sum(key in target for key in ("role", "label", "text", "css")) != 1:
            raise BadCall('Use exactly one of "role", "label", "text" or "css" in a target.')
        if "role" in target and target["role"] not in ROLES:
            raise BadCall(f"There is no role {target['role']!r}.")
        if "nth" not in target:
            return target
        nth = str(target["nth"])
        if not nth.isdecimal() or int(nth) < 1:
            raise BadCall('"nth" counts from 1.')
        return {**target, "nth": int(nth)}

    @staticmethod
    def _locators(frame: Frame, target: dict) -> list[Locator]:
        """Exact matches first, then looser ones."""
        if "stable" in target:
            return [locate(frame, target["stable"])]
        if "css" in target:
            return [frame.locator(str(target["css"]))]
        if "label" in target:
            return [frame.get_by_label(str(target["label"]), exact=exact) for exact in (True, False)]
        if "text" in target:
            return [frame.get_by_text(str(target["text"]), exact=exact) for exact in (True, False)]
        role: Any = str(target["role"])  # Playwright lists every role name as a type
        name = target.get("name")
        if name is None:
            return [frame.get_by_role(role)]
        return [frame.get_by_role(role, name=str(name), exact=exact) for exact in (True, False)]

    async def _matches(self, target: dict, files: bool = False) -> list[Locator]:
        """Visible elements, in the page or else in its frames."""
        page = self._need_page()
        if "ref" in target:
            handle = await self._pinned(target["ref"])
            if not await (handle.evaluate(_IS_FILE) if files else handle.is_visible()):
                return []
            place = await stable_target(handle, by_text=False)
            if place is None:
                raise BadCall(f"{target['ref']} cannot be used here. Name the element by role and name instead.")
            self._level, self._found_in = 0, page.main_frame
            return [locate(page.main_frame, place)]
        for level in range(2):
            # A saved target names its own frame.
            for frame in [page.main_frame] if "stable" in target else page.frames:
                try:
                    locators = self._locators(frame, target)
                    if level >= len(locators):
                        continue
                    items = (await locators[level].all())[:50]
                    found = [item for item in items if await (item.evaluate(_IS_FILE) if files else item.is_visible())]
                except PlaywrightError as exc:
                    if "Unknown engine" in str(exc) or "selector" in str(exc).lower():
                        raise BadCall(f"This target cannot be read: {_first_line(exc)}") from None
                    continue  # the frame is loading or gone
                if found:
                    self._level, self._found_in = level, frame
                    return found
        return []

    async def _outline(self) -> str:
        """Roles, names and a number for each element. The numbers are kept, since Playwright soon forgets them."""
        page = self._need_page()
        full = await page.locator("body").aria_snapshot(mode="ai", timeout=5000)
        seen = numbered(_cut(full, MAX_OUTLINE))
        handles = await asyncio.gather(
            *(page.query_selector(f"aria-ref={ref}") for ref in seen), return_exceptions=True
        )
        self._refs.update(
            (ref, (handle, seen[ref])) for ref, handle in zip(seen, handles) if isinstance(handle, ElementHandle)
        )
        return full

    async def _pinned(self, ref: str) -> ElementHandle:
        handle, _ = self._refs.get(ref) or (None, None)
        try:
            if handle and await handle.evaluate("e => e.isConnected"):
                return handle
        except PlaywrightError:
            pass  # the page has moved on
        raise BadCall(f"There is no {ref} on this page. Use browser_read and take a number from there.")

    async def named(self, target: Any, gone: bool = False) -> dict:
        """A numbered target with what the outline said about it, for the list of steps.

        *gone* is for checking that the element has left the page.
        """
        ref = self._parse(target).get("ref", "")
        if not gone or ref not in self._refs:
            await self._pinned(ref)
        about = self._refs[ref][1]
        name = self._clean(about["name"] or about["text"])[:80]
        if about["role"] in ROLES and about["name"] and len(about["name"]) <= 80:
            return {"ref": ref, "role": about["role"], "name": name}
        return {"ref": ref, **({"text": name} if name else {})}

    async def _where(self, text: str) -> str:
        """Which elements show this text, smallest first."""
        try:
            await self._outline()
        except PlaywrightError:
            return ""
        wanted, found = _plain(text), []
        for ref, (handle, about) in self._refs.items():
            shown = _plain(about["name"] or about["text"])
            if wanted and wanted in shown:
                try:
                    if await handle.evaluate("e => e.isConnected"):
                        found.append((len(shown), ref, about["role"]))
                except PlaywrightError:
                    continue
        if not found:
            return ""
        found.sort(key=lambda item: item[0])
        return "The text stands in " + " and ".join(f"{ref} ({role})" for _, ref, role in found[:3]) + "."

    async def _find(self, target: Any, files: bool = False) -> Locator:
        """With *files* also a hidden file field, which sites cover with their own button."""
        target = self._parse(target)
        deadline = time.monotonic() + CHECK_SECONDS
        while not (found := await self._matches(target) or (await self._matches(target, files=True) if files else [])):
            if time.monotonic() > deadline:
                raise StepFailed(
                    f"Nothing visible matches {json.dumps(target)}. browser_read shows the page with a number for each element."
                )
            await asyncio.sleep(0.15)
        if "nth" in target:
            if target["nth"] > len(found):
                raise StepFailed(f"Only {len(found)} elements match.")
            return found[target["nth"] - 1]
        if len(found) > 1:
            lines = [f"{i}. {await self._describe(item)}" for i, item in enumerate(found[:10], 1)]
            raise StepFailed(
                f'{len(found)} elements match. Use a more exact target, or add "nth" with a number:\n'
                + "\n".join(lines)
            )
        return found[0]

    @staticmethod
    async def _describe(item: Locator) -> str:
        try:
            text = await item.evaluate(
                "e => { const c = e.cloneNode(false); c.removeAttribute('value');"
                " return c.outerHTML.slice(0, 120) + ' ' + (e.innerText || '').slice(0, 60) }"
            )
        except PlaywrightError:
            return "(gone)"
        return " ".join(text.split())

    # -- Steps ---------------------------------------------------------------

    async def open(self, url: str = "", fresh: bool = True, width: int = 1280, height: int = 800) -> dict:
        await self._see_login(leaving=True)
        self._size = (min(max(int(width), 320), 2560), min(max(int(height), 240), 1600))
        await self._start()
        assert self._browser is not None
        if fresh or self._context is None:
            old, self._context, self._page = self._context, None, None
            self._secrets, self._secret_targets = [], []
            self._undone.clear()
            self._before.clear()
            self._described.clear()
            self._refs.clear()
            if old:
                await old.close()
            self._context = await self._browser.new_context(
                viewport={"width": self._size[0], "height": self._size[1]}, accept_downloads=False
            )
            self._context.set_default_timeout(ACTION_SECONDS * 1000)
            self._context.on("page", self._watch)
            await self._context.new_page()
        self._clear_logs()
        return await self._step(lambda: self._goto(url) if url else self._settle())

    async def _goto(self, url: str) -> None:
        self._page_status = None
        page = self._need_page()
        self._open_hosts.add(urlsplit(with_scheme(url)).hostname or "")
        response = await page.goto(with_scheme(url), timeout=LOAD_SECONDS * 1000)
        # Only for an address that was opened. A click or a form could do something twice.
        if response is None or response.status < 500 or page.url in self._reloaded:
            return
        if not await self._text_when_there(_RELOAD_SECONDS):
            self._reloaded.add(page.url)
            self._changes.append("The error page stayed blank, so it was loaded once more.")
            await page.reload(timeout=LOAD_SECONDS * 1000)

    async def act(
        self,
        action: str,
        target: Any = "",
        value: str = "",
        host: str = "",
        by_user: bool = False,
        no_reset: bool = False,
    ) -> dict:
        """*host* is the one the user allowed. A page that has moved on since then is not touched.

        *by_user* says that the user gave this value, as a login or as the path of a file. With *no_reset* no password reset is touched.
        """
        if action not in ACTIONS:
            raise BadCall(f"Unknown action. Use one of: {', '.join(ACTIONS)}.")
        self._need_page()
        self._typed_password = self._chooser = False
        await self._see_login(leaving=action in ("goto", "back"))
        await self._note_links()
        self._before.append(await self._everything())
        page = self._page
        result = await self._step(lambda: self._act(action, target, str(value), host, by_user, no_reset))
        if self._page is not page and page:
            result["tab"] = "closed" if page.is_closed() else "new"
        if self._chooser:
            result["chooser"] = True
        return {**result, "password": self._typed_password}

    async def _everything(self) -> str:
        """The text of the page and of its fields, for comparing."""
        parts = [await self._text()]
        for frame in self._need_page().frames:
            try:
                parts.append(await asyncio.wait_for(frame.evaluate(_FIELD_TEXT), 3))
            except (PlaywrightError, asyncio.TimeoutError):
                continue
        return _plain(" ".join(parts))

    async def _lasting(self, work: Awaitable[dict | None]) -> dict | None:
        """A saved target. None when there is none in time, or when it would hold a password."""
        try:
            target = await asyncio.wait_for(work, 3)
        except (PlaywrightError, asyncio.TimeoutError):
            return None
        text = json.dumps(target, ensure_ascii=False)
        return target if target and self._clean(text) == text else None

    async def _note_links(self) -> None:
        """What the page offers, before a step leaves it."""
        if not self._page or self._page.is_closed():
            return
        for frame in self._page.frames:
            self._seen.add(("GET", address(frame.url)))
            try:
                offered = await frame.evaluate(_OFFERED)
            except PlaywrightError:
                continue
            self._seen.update((method, address(url)) for method, url in offered)

    async def known(self, method: str, url: str, named: list[str], start: bool = False) -> bool:
        """Whether the site showed this address or used it, or the user named it. Otherwise it is a guess.

        A *start* may open a host that is new to this browser: the user can name a site without its address.
        """
        await self._note_links()
        method = method.upper()
        page = self._page.url if self._page and not self._page.is_closed() else ""
        wanted = address(urljoin(page, url) if url.startswith("/") else url)
        if is_named(wanted, named):
            return True
        reading = method in ("GET", "HEAD")
        known = {at for used, at in self._seen if reading or used == method}
        hosts = {host for _, (host, _) in self._seen}
        return (
            wanted in known or (reading and not wanted[1] and wanted[0] in hosts) or (start and wanted[0] not in hosts)
        )

    def _still_on(self, host: str) -> None:
        now = urlsplit(self._need_page().url).hostname
        if host and now != host:
            raise StepFailed(f"Nothing was done. The page has moved to {now} in the meantime.")

    async def _no_reset(self, element: Locator | None) -> None:
        """Neither the way to a password reset nor anything on its page."""
        page = self._need_page()
        texts, addresses = [await page.title()], [page.url]
        if element:
            said = await element.evaluate(_SAYS)
            texts.append(said["text"])
            addresses += said["leads"]
        if any(map(is_reset, texts)) or any(map(is_reset_address, addresses)):
            raise BadCall(NO_RESET)

    async def _act(
        self, action: str, target: Any, value: str, host: str, by_user: bool = False, no_reset: bool = False
    ) -> None:
        page = self._need_page()
        if action == "goto":
            url = value or (target if isinstance(target, str) else "")
            if not url:
                raise BadCall("goto needs an address.")
            await self._goto(urljoin(page.url, url) if url.startswith("/") else url)
        elif action == "back":
            await page.go_back(timeout=LOAD_SECONDS * 1000)
        elif action == "scroll" and not target:
            distance = {"up": -600, "top": -1_000_000, "bottom": 1_000_000}.get(value, 600)
            await page.mouse.wheel(0, distance)
        elif action == "press" and not target:
            if not value:
                raise BadCall("press needs a key in value, such as Enter.")
            self._still_on(host)
            if no_reset:
                await self._no_reset(None)
            focused = page.locator(":focus")
            if self._is_typing(value) and await focused.count() and await focused.first.evaluate(_LOGIN_FIELD):
                raise BadCall(ASK_FOR_IT)
            login = await self._login_of(focused.first) if value == "Enter" and await focused.count() else None
            sent = self._send_login(login)
            await page.keyboard.press(value)
            self._trying = sent if sent is not None else self._trying
        elif action == "upload":
            await self._upload(target, value, host, by_user, no_reset)
        else:
            element = await self._find(target)
            self._still_on(host)
            if action in ("click", "fill", "select") and await element.evaluate(_IS_FILE):
                raise BadCall(USE_UPLOAD)
            if no_reset and action != "scroll":
                await self._no_reset(element)
            typing = (action == "fill" and value and not by_user) or (action == "press" and self._is_typing(value))
            if typing and await element.evaluate(_LOGIN_FIELD):
                raise BadCall(ASK_FOR_IT)
            login, sent = await self._login_of(element), None
            if action == "fill" and value and login and login["password"]:
                self._may_login(login)
            elif (action == "click" and login and login["button"]) or (action == "press" and value == "Enter"):
                sent = self._send_login(login)
            # Before the step, which can change the element.
            self._used = await self._lasting(stable_target(element))
            # A field may refuse one text and take another.
            control = await element.evaluate(_WHICH) + (f"|{value}" if action == "fill" else "")
            if control in self._undone:
                if self._undone[control] > 1:
                    raise StepFailed(_BROKEN)
                self._undone[control] += 1
            if action == "click":
                if await element.evaluate("e => !!e.closest('a[href]')"):
                    self._trying = None  # a page behind a link says nothing about the login
                await element.click()
            elif action == "fill":
                if value and await element.evaluate("e => e.type === 'password'"):
                    self._typed_password = True
                    self._keep_secret(value)
                await self._put(element, control, lambda: element.fill(value), value)
                if value and login and login["password"]:
                    self._entered(login)
            elif action == "select":
                await self._put(element, control, lambda: element.select_option(value))
            elif action == "check":
                on = value.lower() not in ("false", "off", "no")
                await self._put(element, control, lambda: element.set_checked(on), str(on))
            elif action == "press":
                if not value:
                    raise BadCall("press needs a key in value, such as Enter.")
                await element.press(value)
            else:
                await element.scroll_into_view_if_needed()
            self._trying = sent if sent is not None else self._trying

    async def _upload(self, target: Any, path: str, host: str, by_user: bool, no_reset: bool) -> None:
        if not by_user:
            raise BadCall(NOT_NAMED)
        file = Path(path).expanduser()
        if not file.is_absolute() or not file.is_file():
            raise StepFailed(f"There is no file {path} on this machine.")
        element = await self._find(target, files=True)
        self._still_on(host)
        if no_reset:
            await self._no_reset(element)
        self._used = await self._lasting(stable_target(element))
        if await element.evaluate(_IS_FILE):
            await self._note_same_file(element, file)
            await element.set_input_files(file)
            return
        # A button that opens the file dialog of a field which is hidden or not even part of the page.
        try:
            async with self._need_page().expect_file_chooser(timeout=5000) as opened:
                await element.click()
            chooser = await opened.value
            await self._note_same_file(chooser.element, file)
            await chooser.set_files(file)
        except PlaywrightTimeout:
            raise StepFailed("This element opens no file dialog. Use the file field or its button.") from None
        self._chooser = True

    async def _note_same_file(self, field: Locator | ElementHandle, file: Path) -> None:
        if await field.evaluate("e => (e.control ?? e).files[0]?.name") == file.name:
            self._changes.append(
                "This file was already selected here, so the page does not notice it. That is no bug of the site. "
                "Open the page again to upload it once more."
            )

    # -- Logins --------------------------------------------------------------

    def forget_logins(self) -> None:
        """For a new prompt."""
        self._logins.clear()
        self._trying = None

    async def can_login(self, target: Any) -> None:
        """Before the user is asked for a login that would not be used."""
        if all(max(tries) < MAX_LOGINS for tries in self._logins.values()):
            return
        login = await self._login_of(await self._find(self._parse(target)))
        if login and (login["password"] or login["is_user"]):
            # Without a known user name this would be another try at the login that was refused.
            if login["is_user"] or not login["user"]:
                raise BadCall(TWICE)
            self._may_login(login)

    async def _login_of(self, element: Locator) -> dict | None:
        login = await element.evaluate(_LOGIN_OF)
        # What the user enters can differ each time, so all of it counts as one.
        if login and login["user"] in self._secrets:
            login["user"] = ""
        return login

    def _may_login(self, login: dict) -> None:
        if max(self._logins.get(login["user"], [0])) >= MAX_LOGINS:
            raise BadCall(TWICE)

    def _entered(self, login: dict) -> None:
        self._logins.setdefault(login["user"], [0, 0])[0] += 1
        self._trying = login["user"]

    def _send_login(self, login: dict | None) -> str | None:
        """Count a login that is about to be sent, and name its user. An empty form is none."""
        if not login or not login["filled"]:
            return None
        tries = self._logins.setdefault(login["user"], [0, 0])
        if tries[1] >= MAX_LOGINS:
            raise BadCall(TWICE)
        tries[1] += 1
        return login["user"]

    async def _see_login(self, leaving: bool = False) -> None:
        """A login worked when the page no longer asks for the password. Looked at before the next step leaves."""
        if self._trying is None or not self._page or self._page.is_closed():
            return
        try:
            asks = [await asyncio.wait_for(frame.evaluate(_ASKS_PASSWORD), 3) for frame in self._page.frames]
        except (PlaywrightError, asyncio.TimeoutError):
            asks = [True]
        if not any(asks):
            self._logins.pop(self._trying, None)
        if leaving or not any(asks):
            self._trying = None

    @staticmethod
    def _is_typing(key: str) -> bool:
        return len(key.removeprefix("Shift+")) == 1

    async def _put(
        self, element: Locator, control: str, work: Callable[[], Awaitable[Any]], typed: str | None = None
    ) -> None:
        """Change a field, and fail when the page undoes it. Otherwise "Done" is all that the model hears."""
        # The handle, not the locator: a name can contain the value that is about to change.
        handle = await element.element_handle()
        before = await handle.evaluate(_HELD)
        chosen = await work()
        # A select answers with the values it chose, before the page could react.
        wanted = ",".join(chosen) if typed is None else typed
        try:
            await asyncio.sleep(0.2)
            now = await handle.evaluate(_HELD)
        except PlaywrightError:
            return  # the page has moved on
        # Pages format what was typed. Only an empty field or the old value means that it was refused.
        if now["value"] == wanted or now["value"] not in ("", before["value"]):
            self._undone.pop(control, None)
            return
        if control in self._undone:
            raise StepFailed(_BROKEN)
        self._undone[control] = 1
        if not now["value"]:
            raise StepFailed(f"The page did not keep this. The field is empty again. {_SITE_FAULT}")
        back = f' to "{now["shown"][:80]}"' if now["shown"] else ""
        raise StepFailed(f"The page did not keep this. It set it back{back}. {_SITE_FAULT}")

    async def type_secret(self, target: Any, value: str, host: str, no_reset: bool = False) -> dict:
        """Type what the user entered, only on the host that the prompt named."""
        self._keep_secret(value)
        parsed = self._parse(target)
        if "ref" in parsed:
            # Pictures need a name that lasts to black the field out.
            place = await stable_target(await self._pinned(parsed["ref"]), by_text=False)
            if place is None:
                raise BadCall("This field cannot be used by its number. Name it by its label instead.")
            parsed = {"stable": place}
        self._secret_targets.append(parsed)

        async def work() -> None:
            element = await self._find(parsed)
            if no_reset:
                await self._no_reset(element)
            handle = await element.element_handle()
            frame = await handle.owner_frame() if handle else None
            for url in (self._need_page().url, frame.url if frame else ""):
                if urlsplit(url).hostname != host:
                    raise StepFailed(
                        f"Not typed. The field is on {urlsplit(url).hostname}, the user was asked for {host}."
                    )
            assert handle is not None
            self._used = await self._lasting(stable_target(element))
            login = await self._login_of(element)
            if login and login["password"]:
                self._may_login(login)
            # The handle, not the locator: the page may have moved on since the test above.
            await handle.fill(value)
            if login and login["password"]:
                self._entered(login)

        done = await self._step(work)
        return {"stable": done["stable"]} if "stable" in done else {}

    async def check(self, kind: str, target: Any = "", expected: str = "", again: bool = False) -> dict:
        """*again* is for a check of an earlier run, which was already questioned there."""
        self._need_page()
        await self._see_login()
        expected = str(expected).strip()
        if kind not in CHECKS:
            raise BadCall(f"Unknown check. Use one of: {', '.join(CHECKS)}.")
        if kind in ("url", "text", "status", "changed") and not expected:
            raise BadCall(f"The {kind} check needs a value in expected.")
        if kind in ("visible", "hidden", "value", "changed"):
            target = self._parse(target)
        if kind == "changed" and not any(_plain(expected) in text for text in self._before):
            raise BadCall(
                "expected needs the exact text that stood there before the last step. The page did not show this. "
                "Read the page, do the step, then check with the old text."
            )
        if kind in ("text", "value") and not again and _DESCRIPTION.match(expected):
            asked = (kind, expected)
            if asked not in self._described and _plain(expected) not in await self._everything():
                self._described.add(asked)
                raise BadCall(
                    "expected reads like a description, and the page does not show it. Give the exact text that has "
                    "to be there. To check that something is no longer what it was, use changed with the old text. "
                    "If the page really has to show these words, repeat the same check."
                )
        wanted = self._parse_status(expected) if kind == "status" else None
        started = time.monotonic()
        if kind == "no_console_errors":
            await asyncio.sleep(0.5)
        while True:
            try:
                if kind == "hidden" and "ref" in target and not await self._still_there(target["ref"]):
                    ok, found = True, "0 visible"
                else:
                    ok, found = await self._look(kind, target, expected, wanted)
            except PlaywrightError as exc:
                ok, found = False, _first_line(exc)
            except StepFailed as exc:
                raise self._failure(exc) from None
            waited = time.monotonic() - started
            if not ok and not again and waited > _SENT_BACK_AFTER:
                await self._send_back(kind, target, expected, found, waited > CHECK_SECONDS)
            if ok or kind == "no_console_errors" or waited > CHECK_SECONDS:
                result = {"ok": ok, "found": self._clean(found)[:_SHOWN], "elapsed_ms": round(waited * 1000)}
                if isinstance(found, _NoTarget):
                    return {**result, "no_target": True}
                return {**result, **await self._for_a_test(kind, target, expected, ok)}
            await asyncio.sleep(0.2)

    async def _still_there(self, ref: str) -> bool:
        if ref not in self._refs:
            await self._pinned(ref)
        try:
            return bool(await self._refs[ref][0].is_visible())
        except PlaywrightError:
            return False

    async def _send_back(self, kind: str, target: Any, expected: str, found: str, last: bool) -> None:
        """A check that most likely aims at the wrong element does not count the first time.

        It counts when it is repeated as it is, since the same can be the bug.
        """
        asked = (kind, json.dumps([target, expected], sort_keys=True))
        if kind not in ("value", "changed", "visible") or asked in self._described:
            return
        repeat = "If that is the bug, repeat the same check."
        if isinstance(found, _NoTarget):
            if not last and found.startswith("0 "):
                return
            where = await self._where(expected) if kind == "value" else ""
            text = f"{found}. {where or 'Read the page'} Use the number of one element as ref. {repeat}"
        elif kind == "visible" and last and "css" in target:
            text = f"Nothing visible matches this css. Read the page and use the number of the element as ref. {repeat}"
        elif kind != "value" or found == "(password)" or "stable" in target:
            return
        elif last and not found.strip():
            # A dot of a slider has no text, only a state.
            if await (await self._find(target)).evaluate(_CONTROL) != "text":
                return
            text = (
                "This element shows no text at all, and value compares its text. To check a state, use visible or "
                f'hidden with the class or attribute in the target, such as {{"css": ".tab.active"}}. {repeat}'
            )
        elif (
            expected
            and _plain(expected) != _plain(found)
            and re.search(rf"(?<!\w){re.escape(_plain(expected))}(?!\w)", _plain(found))
        ):
            if await (await self._find(target)).evaluate(_CONTROL) != "text":
                return
            text = (
                "This element holds the expected text and more, and value compares all of it. "
                f"{await self._where(expected)} Use the number of the smallest one as ref. {repeat}"
            )
        else:
            return
        self._described.add(asked)
        raise BadCall(text)

    async def _for_a_test(self, kind: str, target: Any, expected: str, ok: bool) -> dict:
        """How a test finds what was checked. The target keeps its meaning: an "active" slide is not the third one."""
        if kind == "text":
            place = await self._lasting(self._text_place(expected)) if ok else None
            return {"stable": place} if place else {}
        if kind not in ("visible", "value", "changed") or "stable" in target:
            return {}
        if "ref" in target:
            try:
                element = (await self._matches(target))[0]
                control = await element.evaluate(_CONTROL)
            except (PlaywrightError, StepFailed, IndexError):
                return {}
            # By its text it would be gone once that text is right.
            saved = await self._lasting(stable_target(element, by_text=kind == "visible"))
            return {**({"stable": saved} if saved else {}), **({} if kind == "visible" else {"control": control})}
        try:
            found = await self._matches(target)
            if "nth" in target:
                found = found[target["nth"] - 1 : target["nth"]]
            if not found:
                return {}
            control = await found[0].evaluate(_CONTROL)
        except PlaywrightError:
            return {}
        loose, frame = self._level > 0, self._found_in
        names_text = "text" in target or ("role" in target and "name" in target)
        if kind != "visible" and names_text and control == "text":
            # Found by the very text that is checked, it would be gone once that text is right.
            saved = await self._lasting(stable_target(found[0], by_text=False))
        else:
            saved = await self._lasting(self._as_found(target, frame, loose))
        return {**({"stable": saved} if saved else {}), **({} if kind == "visible" else {"control": control})}

    @staticmethod
    async def _as_found(target: dict, frame: Any, loose: bool) -> dict | None:
        frames = await frame_path(frame)
        if frames is None:
            return None
        return {
            **target,
            "visible": True,
            **({"loose": True} if loose else {}),
            **({"frames": frames} if frames else {}),
        }

    async def _text_place(self, expected: str) -> dict | None:
        """Where a text is, when it is not in the page itself but in a frame or a shadow root."""
        page = self._need_page()
        for frame in page.frames:
            if _plain(expected) in _plain(await frame.locator("body").inner_text(timeout=1000)):
                frames = await frame_path(frame)
                return {"css": "body", "frames": frames} if frames else None
        return {"text": expected, "loose": True, "visible": True}

    @staticmethod
    def _parse_status(expected: str) -> tuple[str, str, int]:
        parts = expected.split()
        if not parts[-1].isdigit() or len(parts) > 3:
            raise BadCall('The status check expects "200" or "POST /api/login 200".')
        url = parts[-2] if len(parts) > 1 else ""
        return (parts[0].upper() if len(parts) == 3 else "", url, int(parts[-1]))

    async def _look(self, kind: str, target: Any, expected: str, wanted: tuple | None) -> tuple[bool, str]:
        page = self._need_page()
        if kind == "url":
            return _same_path(page.url, expected), page.url
        if kind == "text":
            shown = await self._text()
            ok = " ".join(expected.split()).casefold() in shown.casefold()
            return ok, "on the page" if ok else f"The page shows: {self._clean(shown).strip()}"
        if kind == "no_console_errors":
            return not self._console, "; ".join(self._console) or "none"
        if wanted:
            method, url, status = wanted
            if not url:
                return self._page_status == status, str(self._page_status)
            for entry in reversed(self._network):
                if _same_path(entry["url"], url) and method in ("", entry["method"]):
                    return entry["status"] == status, str(entry["status"])
            return False, "no such request"
        found = await self._matches(target)
        if "nth" in target:
            found = found[target["nth"] - 1 : target["nth"]]
        if kind in ("value", "changed"):
            if len(found) != 1:
                return False, _NoTarget(f"{len(found)} elements match")
            if await found[0].evaluate("e => e.type === 'password'"):
                value = await found[0].input_value()
                return (value == expected) is (kind == "value"), "(password)"
            value = await found[0].evaluate(
                "e => e.tagName === 'SELECT' ? (e.selectedOptions[0]?.label ?? '')"
                # Buttons and list items have a value too, which nobody sees.
                " : ['BUTTON', 'LI'].includes(e.tagName) ? e.innerText : (e.value ?? e.innerText)"
            )
            if kind == "changed":
                # Empty is not new, it is missing.
                return bool(_plain(str(value))) and _plain(expected) not in _plain(str(value)), str(value)
            if await found[0].evaluate(_IS_FILE):
                # Chrome puts a made-up folder in front of the name.
                value = str(value).removeprefix("C:\\fakepath\\")
                expected = expected.removeprefix("C:\\fakepath\\")
            ok = str(value).strip() == expected
            if not ok and await found[0].evaluate(_CONTROL) == "text":
                # Where a text breaks its lines is layout. Playwright's own check sees it the same way.
                ok = str(value).split() == expected.split()
            return ok, str(value)
        count = f"{len(found)} visible"
        return (bool(found) if kind == "visible" else not found), count

    async def request(self, method: str, url: str, headers: dict, body: str, expect_status: int) -> dict:
        page = self._need_page()
        assert self._context is not None
        logins = sent_logins(url, headers, body)
        tries = self._logins.setdefault(logins[0], [0, 0]) if logins else [0, 0]
        if max(tries) >= MAX_LOGINS:
            raise BadCall(TWICE)
        started = time.monotonic()
        refused = len(self._proxy.refused) if self._proxy else 0
        try:
            response = await self._context.request.fetch(
                urljoin(page.url, url) if url.startswith("/") else with_scheme(url),
                method=method.upper(),
                headers={str(name): str(value) for name, value in (headers or {}).items()},
                data=body or None,
                timeout=LOAD_SECONDS * 1000,
            )
            if response.status == 403 and self._proxy and len(self._proxy.refused) > refused:
                raise PlaywrightError("blocked")
            text = await response.text()
        except (PlaywrightError, UnicodeDecodeError) as exc:
            blocked = self._proxy.refused[refused:] if self._proxy else []
            if blocked:
                raise StepFailed(f"{blocked[-1]} is a private address that was not approved.") from None
            raise self._failure(exc) from None
        tries[1] = tries[1] + 1 if response.status >= 400 else 0
        kept = {name: self._clean(value) for name, value in response.headers.items() if name not in _HIDDEN_HEADERS}
        return {
            "status": response.status,
            "ok": response.status == expect_status if expect_status else response.ok,
            "url": self._clean(response.url),
            "headers": kept,
            "body": _cut(self._clean(text)),
            "elapsed_ms": round((time.monotonic() - started) * 1000),
        }

    async def read(self, what: str = "page") -> str:
        page = self._need_page()
        if what == "network":
            lines = [f"{item['method']} {item['url']} {item['status']}" for item in self._network]
            return _cut(self._clean("\n".join(reversed(lines)))) or "No requests."
        if what == "console":
            return _cut(self._clean("\n".join(reversed(self._console)))) or "No errors."
        if what != "page":
            raise BadCall('Use "page", "network" or "console".')
        await self._see_login()
        await self._remember_passwords()
        await self._text_when_there()
        try:
            outline = await self._outline()
        except PlaywrightError as exc:
            outline = f"(not readable: {_first_line(exc)})"
        shown = _cut(self._clean(f"{page.url}\n{await page.title()}\n\n{outline}"), MAX_OUTLINE)
        return short_numbers(shown)

    async def picture(self) -> bytes:
        page = self._need_page()
        masks = [frame.locator("input[type=password]") for frame in page.frames]
        for frame in page.frames:
            masks += [locator for target in self._secret_targets for locator in self._locators(frame, target)]
            masks += [frame.get_by_text(secret) for secret in self._secrets if len(secret) > 3]
        try:
            return await page.screenshot(type="jpeg", quality=70, mask=masks, mask_color="#000000", timeout=10_000)
        except PlaywrightError as exc:
            raise self._failure(exc) from None
