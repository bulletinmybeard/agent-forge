"""A finished run as a Playwright test. Written from the saved steps, without the model."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

from agentforge.browser.hosts import with_scheme

from .database import counted_checks, is_check

LANGUAGES = {"python": "py", "javascript": "spec.js", "typescript": "spec.ts"}
DEFAULT_SIZE = (1280, 800)
# The address holds a login, or something that the browser already cut out.
_SECRET = re.compile(r"\(secret\)|%28secret%29|//[^/@\s]+:[^/@\s]+@", re.I)
_SECRET_QUERY = re.compile(r"[?&#][^=&\s]*(pass|pwd|token|secret|api_?key|session)[^=&\s]*=[^&\s]", re.I)


@dataclass
class Plan:
    """What a test does, before it is written in a language."""

    steps: list[dict] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    passwords: list[dict] = field(default_factory=list)


def target_of(step: dict) -> Any:
    target = step["detail"].get("target") or ""
    if isinstance(target, str) and target.strip().startswith("{"):
        try:
            target = json.loads(target)
        except ValueError:
            return target
    if isinstance(target, dict) and "ref" in target:
        # The number was only good for that moment.
        return {key: value for key, value in target.items() if key != "ref"} or ""
    return target


def usable(run: dict) -> list[str]:
    """Steps that can be part of a test: those that worked, and every check that counts."""
    counted = {step["id"] for step in counted_checks(run["steps"])}
    return [
        step["id"]
        for step in run["steps"]
        if step["id"] in counted or (step["ok"] and not is_check(step) and step["kind"] != "takeover")
    ]


def _is_password(step: dict) -> bool:
    detail = step["detail"]
    if step["kind"] == "secret" or detail.get("password"):
        return True
    # Runs from before this was saved.
    return detail.get("action") == "fill" and "value" not in detail and "pass" in json.dumps(target_of(step)).lower()


def _hides_secret(step: dict) -> bool:
    detail = step["detail"]
    texts = [str(detail.get(key) or "") for key in ("value", "expected", "url")] if step["kind"] != "secret" else []
    texts += [json.dumps(detail.get("stable") or target_of(step), ensure_ascii=False)]
    return any(_SECRET.search(text) or _SECRET_QUERY.search(text) for text in texts)


def plan(run: dict, step_ids: list[str]) -> Plan:
    """The ticked steps with full addresses, and what the test cannot do by itself."""
    made = Plan()
    able, page = set(usable(run)), run.get("start_url") or ""
    old = False
    names: dict[str, str] = {}

    def password(key: str, label: str) -> str:
        if key not in names:
            names[key] = f"TEST_PASSWORD_{len(names) + 1}" if names else "TEST_PASSWORD"
            made.passwords.append({"name": names[key], "label": label})
        return names[key]

    steps = run["steps"]
    opened = steps[0]["detail"] if steps and steps[0]["detail"].get("action") == "open" else None
    if steps and (opened is None or opened.get("fresh") is False):
        made.gaps.append(
            "The run went on in a browser that was already open. Earlier steps, such as a login, are missing."
        )
    for step in steps:
        detail = step["detail"]
        if step["kind"] == "takeover":
            made.steps.append({"do": "todo", "text": "You took over here. What you did by hand was not recorded."})
            if "You took over during the run. What you did by hand is missing." not in made.gaps:
                made.gaps.append("You took over during the run. What you did by hand is missing.")
        if step["id"] in able and step["id"] in step_ids:
            done = {"step": step, "page": page, "target": detail.get("stable") or target_of(step)}
            action = detail.get("action")
            if step["kind"] == "check" and detail.get("control") == "password":
                made.steps.append({"do": "todo", "text": f"Step {step['number']} checked a password field."})
                made.gaps.append(f"Step {step['number']} checks a password field, so it is left out.")
            elif _hides_secret(step):
                made.steps.append({"do": "todo", "text": f"Step {step['number']} holds a password or token."})
                made.gaps.append(f"Step {step['number']} holds a password or token, so it is left out.")
            else:
                if not made.steps or all(item["do"] == "todo" for item in made.steps):
                    if action not in ("open", "goto") and page and not _SECRET_QUERY.search(page):
                        made.steps.append({"do": "goto", "url": with_scheme(page)})
                if step["kind"] == "act" and not _is_password(step):
                    done["do"] = "goto" if action == "open" else action
                    if action == "upload":
                        made.gaps.append(f"The test needs the file {detail.get('value')} at this path.")
                    if action in ("open", "goto"):
                        url = str(detail.get("value") or detail.get("target") or "")
                        done["url"] = urljoin(with_scheme(page), url) if url.startswith("/") else with_scheme(url)
                elif step["kind"] in ("act", "secret"):
                    # The same question can have got two answers, but then the label says so.
                    key = f"label {detail['label']}" if step["kind"] == "secret" else step["id"]
                    label = detail.get("label") or "Password"
                    done |= {"do": "password", "password": password(key, label)}
                elif step["kind"] == "request":
                    url = str(detail.get("url") or "")
                    done |= {
                        "do": "request",
                        "url": urljoin(with_scheme(page), url) if url.startswith("/") else with_scheme(url),
                    }
                    method = str(detail.get("method") or "GET").upper()
                    if detail.get("sent") or ("sent" not in detail and method not in ("GET", "HEAD")):
                        done["todo"] = "This request was sent with a body or headers, which are not saved."
                        made.gaps.append(f"Step {step['number']} sent a body or headers, which are not saved.")
                else:
                    done["do"] = "verify"
                if (
                    done["target"]
                    and "stable" not in detail
                    and done["do"] in ("click", "fill", "select", "upload", "check")
                ):
                    old = old or step["kind"] != "check"
                made.steps.append(done)
        if step["kind"] != "request" and step["url"]:
            page = step["url"]
    if old:
        made.gaps.append("Some selectors are the ones the model used. They can mean another element after a click.")
    if not any(is_check(item["step"]) for item in made.steps if "step" in item):
        made.gaps.append("No check is ticked, so this test proves nothing.")
    return made


def _quoted(text: Any) -> str:
    """Valid in Python, JavaScript and TypeScript, whatever a page put into the text."""
    return json.dumps(str(text), ensure_ascii=False).replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def _line(text: Any) -> str:
    """For a comment. ``split`` also takes out the line breaks that only some languages know."""
    return " ".join(str(text).split())[:200]


def address_pattern(wanted: str) -> str:
    """The rule of the url check (``_same_path`` of the engine) as a regular expression."""
    if wanted.startswith("/"):
        start = "^[a-z]+://[^/?#]+"
    else:
        start = "^"
        if not wanted.startswith("*"):
            wanted = with_scheme(wanted)
    query = "?" in wanted
    escaped = re.sub(r"([.^$+?()\[\]{}|\\])", r"\\\1", wanted.rstrip("/"))
    return start + escaped.replace("*", ".*" if query else "[^?#]*") + ("/?(#.*)?$" if query else "/?([?#].*)?$")


def _snake(name: str) -> str:
    """``toHaveURL`` is ``to_have_url`` in Python."""
    return re.sub(r"(?<=[a-z])([A-Z])", r"_\1", name).lower()


def _status(expected: str) -> tuple[str, str, int]:
    """Method, address and status, as the engine reads them."""
    parts = expected.split()
    return (parts[0].upper() if len(parts) == 3 else "", parts[-2] if len(parts) > 1 else "", int(parts[-1]))


class _Python:
    comment = "#"

    def locator(self, target: dict, **more: Any) -> str:
        target = {**target, **more}
        text = "page" + "".join(f".frame_locator({_quoted(css)})" for css in target.get("frames") or [])
        exact = "" if target.get("loose") else ", exact=True"
        if "css" in target:
            text += f".locator({_quoted(target['css'])})"
        elif "testid" in target:
            text += f".get_by_test_id({_quoted(target['testid'])})"
        elif "role" in target:
            name = "" if target.get("name") is None else f", name={_quoted(target['name'])}{exact}"
            text += f".get_by_role({_quoted(target['role'])}{name})"
        else:
            kind = next(kind for kind in ("label", "placeholder", "text") if kind in target)
            text += f".get_by_{kind}({_quoted(target[kind])}{exact})"
        if target.get("visible"):
            text += ".filter(visible=True)"
        if target.get("first"):
            return text + ".first"
        return text + (f".nth({int(target['nth']) - 1})" if target.get("nth") else "")

    def act(self, item: dict) -> list[str]:
        detail = item["step"]["detail"] if "step" in item else {}
        do, value, target = item["do"], str(detail.get("value") or ""), item.get("target")
        if do == "goto":
            return [f"page.goto({_quoted(item['url'])})"]
        if do == "back":
            return ["page.go_back()"]
        if do == "scroll" and not target:
            return [f"page.mouse.wheel(0, {_distance(value)})"]
        if do == "upload" and detail.get("chooser"):
            click = f"    {self.locator(target)}.click()"
            return ["with page.expect_file_chooser() as chooser:", click, f"chooser.value.set_files({_quoted(value)})"]
        if do == "press" and not target:
            lines = [f"page.keyboard.press({_quoted(value)})"]
        else:
            call = {
                "click": "click()",
                "fill": f"fill({_quoted(value)})",
                "password": f"fill({item.get('password', '').lower()})",
                "select": f"select_option({_quoted(value)})",
                "upload": f"set_input_files({_quoted(value)})",
                "check": f"set_checked({value.lower() not in ('false', 'off', 'no')})",
                "press": f"press({_quoted(value)})",
                "scroll": "scroll_into_view_if_needed()",
            }[do]
            lines = [f"{self.locator(target)}.{call}"]
        if detail.get("tab") == "new":
            return ["with page.expect_popup() as popup:", *(f"    {line}" for line in lines), "page = popup.value"]
        if detail.get("tab") == "closed":
            return ["context = page.context", *lines, "page = context.pages[-1]"]
        return lines

    def request(self, item: dict) -> list[str]:
        detail = item["step"]["detail"]
        call = (
            f"page.request.fetch({_quoted(item['url'])}, method={_quoted(str(detail.get('method') or 'GET').upper())})"
        )
        status = detail.get("expect_status")
        return [f"assert {call}.status == {int(status)}" if status else call]

    def expect(self, what: str, call: str, *args: str, no: bool = False, **options: Any) -> str:
        name = _snake(call)
        given = [*args, *(f"{_snake(key)}=True" for key in options)]
        return f"expect({what}).{'not_' if no else ''}{name}({', '.join(given)})"

    def pattern(self, text: str) -> str:
        return f"re.compile({_quoted(text)})"

    def status(self, method: str, url: str, status: int) -> list[str]:
        return [f"expect_status(page, responses, {status}, {_quoted(method)}, {_quoted(url)})"]

    def quiet(self) -> list[str]:
        return ["page.wait_for_timeout(500)", "assert console_errors == []"]

    def file(self, name: str, about: dict, body: list[str]) -> str:
        code = "\n".join(body)
        statuses, console = "expect_status(" in code, "console_errors" in code
        imports = [
            *(["import os"] if about["passwords"] else []),
            *(["import re"] if "re.compile(" in code or statuses else []),
        ]
        lines = [
            f'"""{about["what"]}',
            "",
            "    pip install pytest pytest-playwright",
            "    playwright install chromium",
            f"    {''.join(item['name'] + '=... ' for item in about['passwords'])}pytest {name}",
            '"""',
            "",
            *imports,
            *([""] if imports else []),
            *(["import pytest"] if about["passwords"] else []),
            f"from playwright.sync_api import {'Page, Response, expect' if statuses else 'Page, expect'}",
            "",
            "expect.set_options(timeout=10_000)",
            "",
            "",
        ]
        if about["passwords"]:
            lines += [
                "def from_env(name: str) -> str:",
                "    value = os.environ.get(name)",
                "    if not value:",
                '        pytest.fail(f"Set {name} in the environment first.")',
                "    return value",
                "",
                "",
            ]
        if statuses:
            lines += _PY_STATUS.splitlines() + ["", ""]
        lines.append(f"def test_{about['slug']}(page: Page) -> None:")
        start = [
            f"{item['name'].lower()} = from_env({_quoted(item['name'])})  # {_line(item['label'])}"
            for item in about["passwords"]
        ]
        if statuses:
            start += ["responses: list[Response] = []", 'page.context.on("response", responses.append)']
        if console:
            start += [
                "console_errors: list[str] = []",
                "page.context.on(",
                '    "console",',
                "    lambda message: console_errors.append(message.text)",
                '    if message.type == "error" and not message.location["url"].endswith("/favicon.ico")',
                "    else None,",
                ")",
                'page.context.on("weberror", lambda error: console_errors.append(str(error.error)))',
            ]
        width, height = about["size"]
        start.append(f'page.set_viewport_size({{"width": {width}, "height": {height}}})')
        return "\n".join([*lines, *(f"    {line}" if line else "" for line in [*start, *body]), ""])


_PY_STATUS = '''\
def expect_status(page: Page, responses: list[Response], status: int, method: str, url: str) -> None:
    """Wait for the latest answer that fits. Without an address it is the one for the page."""
    found = None
    for _ in range(100):
        fitting = [
            response
            for response in responses
            if (
                re.search(url, response.url) and method in ("", response.request.method)
                if url
                else response.request.is_navigation_request() and response.frame == page.main_frame
            )
        ]
        found = fitting[-1].status if fitting else None
        if found == status:
            return
        page.wait_for_timeout(100)
    raise AssertionError(f"{method} {url or 'the page'} answered {found}, not {status}")'''


class _Script:
    comment = "//"

    def __init__(self, typed: bool) -> None:
        self.typed = typed

    def locator(self, target: dict, **more: Any) -> str:
        target = {**target, **more}
        text = "page" + "".join(f".frameLocator({_quoted(css)})" for css in target.get("frames") or [])
        exact = "" if target.get("loose") else "exact: true"
        if "css" in target:
            text += f".locator({_quoted(target['css'])})"
        elif "testid" in target:
            text += f".getByTestId({_quoted(target['testid'])})"
        elif "role" in target:
            named = [] if target.get("name") is None else [f"name: {_quoted(target['name'])}", exact]
            options = ", ".join(part for part in named if part)
            text += f".getByRole({_quoted(target['role'])}{f', {{ {options} }}' if options else ''})"
        else:
            kind = next(kind for kind in ("label", "placeholder", "text") if kind in target)
            text += f".getBy{kind.capitalize()}({_quoted(target[kind])}{f', {{ {exact} }}' if exact else ''})"
        if target.get("visible"):
            text += ".filter({ visible: true })"
        if target.get("first"):
            return text + ".first()"
        return text + (f".nth({int(target['nth']) - 1})" if target.get("nth") else "")

    def act(self, item: dict) -> list[str]:
        detail = item["step"]["detail"] if "step" in item else {}
        do, value, target = item["do"], str(detail.get("value") or ""), item.get("target")
        if do == "goto":
            return [f"await page.goto({_quoted(item['url'])});"]
        if do == "back":
            return ["await page.goBack();"]
        if do == "scroll" and not target:
            return [f"await page.mouse.wheel(0, {_distance(value)});"]
        if do == "upload" and detail.get("chooser"):
            name = f"chooser{item['step']['number']}"
            return [
                f'const {name} = page.waitForEvent("filechooser");',
                f"await {self.locator(target)}.click();",
                f"await (await {name}).setFiles({_quoted(value)});",
            ]
        if do == "press" and not target:
            line = f"await page.keyboard.press({_quoted(value)});"
        else:
            on = "true" if value.lower() not in ("false", "off", "no") else "false"
            call = {
                "click": "click()",
                "fill": f"fill({_quoted(value)})",
                "password": f"fill({item.get('password', '').lower()})",
                "select": f"selectOption({_quoted(value)})",
                "upload": f"setInputFiles({_quoted(value)})",
                "check": f"setChecked({on})",
                "press": f"press({_quoted(value)})",
                "scroll": "scrollIntoViewIfNeeded()",
            }[do]
            line = f"await {self.locator(target)}.{call};"
        if detail.get("tab") == "new":
            number = item["step"]["number"]
            return [f'const popup{number} = page.waitForEvent("popup");', line, f"page = await popup{number};"]
        if detail.get("tab") == "closed":
            return [line, f"page = context.pages().at(-1){'!' if self.typed else ''};"]
        return [line]

    def request(self, item: dict) -> list[str]:
        detail = item["step"]["detail"]
        method = _quoted(str(detail.get("method") or "GET").upper())
        call = f"await page.request.fetch({_quoted(item['url'])}, {{ method: {method} }})"
        status = detail.get("expect_status")
        return [f"expect(({call}).status()).toBe({int(status)});" if status else f"{call};"]

    def expect(self, what: str, call: str, *args: str, no: bool = False, **options: Any) -> str:
        given = [*args, *([f"{{ {', '.join(f'{key}: true' for key in options)} }}"] if options else [])]
        return f"await expect({what}).{'not.' if no else ''}{call}({', '.join(given)});"

    def pattern(self, text: str) -> str:
        return f"new RegExp({_quoted(text)})"

    def status(self, method: str, url: str, status: int) -> list[str]:
        if url:
            fits = f"new RegExp({_quoted(url)}).test(response.url())"
            fits += f" && response.request().method() === {_quoted(method)}" if method else ""
        else:
            fits = "response.request().isNavigationRequest() && response.frame() === page.mainFrame()"
        return [
            "await expect",
            f"  .poll(() => responses.filter((response) => {fits}).at(-1)?.status())",
            f"  .toBe({status});",
        ]

    def quiet(self) -> list[str]:
        return ["await page.waitForTimeout(500);", "expect(consoleErrors).toEqual([]);"]

    def file(self, name: str, about: dict, body: list[str]) -> str:
        code = "\n".join(body)
        statuses, console = "responses.filter(" in code, "consoleErrors" in code
        moves = re.search(r"^page = ", code, re.M)
        context = statuses or console or "context.pages()" in code
        names = ["page: firstPage" if moves else "page", *(["context"] if context else [])]
        width, height = about["size"]
        response = "import { type Response, expect as baseExpect, test }" if statuses and self.typed else ""
        lines = [
            f"// {about['what']}",
            "//",
            f"//   npm install --save-dev @playwright/test{' @types/node' if self.typed else ''}",
            "//   npx playwright install chromium",
            f"//   {''.join(item['name'] + '=... ' for item in about['passwords'])}npx playwright test {name}",
            "",
            f'{response or "import { expect as baseExpect, test }"} from "@playwright/test";',
            "",
            "const expect = baseExpect.configure({ timeout: 10_000 });",
            "",
            f"test.use({{ viewport: {{ width: {width}, height: {height} }} }});",
            "test.setTimeout(120_000);",
            "",
        ]
        if about["passwords"]:
            lines += [
                f"const fromEnv = (name{': string' if self.typed else ''}) => {{",
                "  const value = process.env[name];",
                "  if (!value) throw new Error(`Set ${name} in the environment first.`);",
                "  return value;",
                "};",
                "",
            ]
        lines.append(f"test({_quoted(about['title'])}, async ({{ {', '.join(names)} }}) => {{")
        start = ["let page = firstPage;"] if moves else []
        start += [
            f"const {item['name'].lower()} = fromEnv({_quoted(item['name'])}); // {_line(item['label'])}"
            for item in about["passwords"]
        ]
        if statuses:
            start += [
                f"const responses{': Response[]' if self.typed else ''} = [];",
                'context.on("response", (response) => responses.push(response));',
            ]
        if console:
            start += [
                f"const consoleErrors{': string[]' if self.typed else ''} = [];",
                'context.on("console", (message) => {',
                '  const icon = message.location().url.endsWith("/favicon.ico");',
                '  if (message.type() === "error" && !icon) consoleErrors.push(message.text());',
                "});",
                'context.on("weberror", (error) => consoleErrors.push(String(error.error())));',
            ]
        return "\n".join([*lines, *(f"  {line}" if line else "" for line in [*start, *body]), "});", ""])


def _distance(value: str) -> int:
    return {"up": -600, "top": -1_000_000, "bottom": 1_000_000}.get(value, 600)


def _check(language: Any, item: dict) -> list[str]:
    """The same question as ``_look`` of the engine."""
    detail, target = item["step"]["detail"], item["target"]
    kind, expected = detail.get("kind"), str(detail.get("expected") or "")
    text, stable = _quoted(expected), detail.get("stable")
    if kind == "url":
        return [language.expect("page", "toHaveURL", language.pattern(address_pattern(expected)))]
    if kind == "status":
        method, url, status = _status(expected)
        return language.status(method, address_pattern(url) if url else "", status)
    if kind == "no_console_errors":
        return language.quiet()
    if kind == "text":
        place = stable or {"css": "body"}
        if "text" in place:
            return [language.expect(language.locator(place, first=True), "toBeVisible")]
        return [language.expect(language.locator(place), "toContainText", text, ignoreCase=True, useInnerText=True)]
    if not isinstance(target, dict):
        return [f"{language.comment} TODO: step {item['step']['number']} has no readable target."]
    # Old runs did not save how the element was found.
    found = target if stable else {**target, "visible": True}
    if kind == "visible":
        found = found if stable else {**found, "loose": True}
        return [language.expect(language.locator(found, first=not found.get("nth")), "toBeVisible")]
    if kind == "hidden":
        return [language.expect(language.locator({**found, "loose": True, "visible": True}), "toHaveCount", "0")]
    place, control = language.locator(found), detail.get("control")
    if control is None and ("label" in found or found.get("role") in ("textbox", "searchbox", "spinbutton")):
        control = "field"
    if control == "select":
        place += '.locator("option:checked")'
    if kind == "changed":
        if control == "field":
            return [language.expect(place, "toHaveValue", text, no=True)]
        return [
            language.expect(place, "toContainText", text, no=True, ignoreCase=True),
            language.expect(place, "toBeEmpty", no=True),
        ]
    if control == "file":
        name = expected.removeprefix("C:\\fakepath\\")
        ending = re.sub(r"([.^$+?*()\[\]{}|\\])", r"\\\1", name)
        return [language.expect(place, "toHaveValue", language.pattern(rf"(^|\\){ending}$"))]
    if control == "field":
        return [language.expect(place, "toHaveValue", text)]
    options = {} if control == "select" else {"useInnerText": True}
    return [language.expect(place, "toHaveText", text, **options)]


def _slug(text: str, between: str) -> str:
    return re.sub(r"[^a-z0-9]+", between, text.lower()).strip(between) or "site"


def export(run: dict, step_ids: list[str], language: str) -> dict:
    """The file for the ticked steps, its gaps, and the passwords it asks for."""
    made = plan(run, step_ids)
    writer: Any = _Python() if language == "python" else _Script(typed=language == "typescript")
    body: list[str] = []
    for item in made.steps:
        if item["do"] == "todo":
            body += ["", f"{writer.comment} TODO: {item['text']}"]
            continue
        detail = item["step"]["detail"] if "step" in item else {}
        is_step_check = "step" in item and is_check(item["step"])
        if is_step_check and not item["step"]["ok"]:
            found = f": {_line(detail['found'])}" if detail.get("found") else ""
            body.append(f"{writer.comment} Failed in the run this comes from{found}")
        if detail.get("expect"):
            body.append(f"{writer.comment} Expected: {_line(detail['expect'])}")
        if item.get("todo"):
            body.append(f"{writer.comment} TODO: {item['todo']}")
        if item["do"] == "request":
            body += writer.request(item)
        elif is_step_check:
            body += _check(writer, item)
        elif item["do"] in ("goto", "back") or item.get("target") or item["do"] in ("scroll", "press"):
            body += writer.act(item)
    if language == "python" and not any(line and not line.startswith("#") for line in body):
        body.append("pass")
    url = next((item["url"] for item in made.steps if item.get("url")), run.get("start_url") or "")
    host, day = urlsplit(with_scheme(url)).hostname or "site", run["created_at"][:10]
    first = run["steps"][0]["detail"] if run["steps"] else {}
    about = {
        "what": f"Test of {host}, made by AgentForge from a browser run on {day}.",
        "title": _line(host),
        "slug": _slug(host, "_"),
        "size": (int(first.get("width") or DEFAULT_SIZE[0]), int(first.get("height") or DEFAULT_SIZE[1])),
        "passwords": made.passwords,
    }
    between = "_" if language == "python" else "-"
    name = f"{'test_' if language == 'python' else ''}{_slug(host, between)}{between}{day.replace('-', between)}"
    name = f"{name}.{LANGUAGES[language]}"
    return {"name": name, "text": writer.file(name, about, body), "gaps": made.gaps, "passwords": made.passwords}
