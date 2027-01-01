"""Selectors that still fit after a click, for tests made from a run.

A target such as ``.dot-not-selected`` names a state and means another element after each step.
"""

from __future__ import annotations

import json
import re
from typing import Any

from playwright.async_api import ElementHandle, Frame, FrameLocator, Locator
from playwright.async_api import Error as PlaywrightError

STABLE_KEYS = {"testid", "role", "name", "label", "placeholder", "text", "css", "nth", "visible", "loose", "frames"}
_KINDS = ("testid", "role", "label", "placeholder", "text", "css")
_SNAPSHOT = re.compile(r'(\w+) ("(?:[^"\\]|\\.)*")')

# One line of an outline: role, name, its number and the text behind it.
_LINE = re.compile(
    r"""^\s*- (?P<quote>')?(?P<role>\w+)(?: (?P<name>"(?:[^"\\]|\\.)*"))?(?P<more>(?: \[[^\]]*\])*)'?(?::(?: (?P<text>.+))?)?$"""
)
_NUMBER = re.compile(r"\[ref=((?:f\d+)?e\d+)\]")


def numbered(outline: str) -> dict[str, dict]:
    """Role, name and text of every numbered element of an outline."""
    found = {}
    for line in outline.split("\n"):
        match = _LINE.match(line)
        number = _NUMBER.search(match["more"]) if match else None
        if not match or not number:
            continue
        name = match["name"] or '""'
        try:
            name = json.loads(name.replace("''", "'") if match["quote"] else name)
        except ValueError:
            name = ""
        found[number[1]] = {"role": match["role"], "name": name, "text": (match["text"] or "").strip("\"'")}
    return found


def short_numbers(outline: str) -> str:
    return _NUMBER.sub(r"[\1]", outline)


# What could name this element, best first. The position starts at the nearest parent that is known by itself.
_OFFERS = r"""e => {
  const STATE = /(^|[-_])(active|selected|current|open|opened|closed|hover|focus|focused|visible|hidden|show|shown|disabled|enabled|checked|expanded|collapsed|loading|loaded|next|prev|previous|pressed|highlighted|not|on|off|is|has)([-_]|$)/i
  const MADE = /\d{3,}|[:[\]\/]|[a-z]\d+[a-z]|^(css|sc|jsx|svelte|ng|radix|headlessui|mui|ember)-|^-?[a-z]{1,3}-\d/i
  const root = e.getRootNode()
  const alone = css => root.querySelectorAll(css).length === 1
  const byId = at => at.id && !MADE.test(at.id) && alone('#' + CSS.escape(at.id)) ? '#' + CSS.escape(at.id) : ''
  const byClass = at => {
    // In a list of equals, a class that only one of them has is a state.
    const twins = [...(at.parentElement?.children ?? [])].filter(other => other !== at && other.tagName === at.tagName)
    if (twins.some(other => [...other.classList].some(name => at.classList.contains(name)))) return ''
    const name = [...at.classList].find(name => !STATE.test(name) && !MADE.test(name) && alone('.' + CSS.escape(name)))
    return name ? '.' + CSS.escape(name) : ''
  }
  const byRole = at => {
    const role = at.getAttribute('role')
    if (role && alone(`[role=${JSON.stringify(role)}]`)) return `[role=${JSON.stringify(role)}]`
    const tag = at.tagName.toLowerCase()
    return ['header', 'nav', 'main', 'footer', 'body', 'html'].includes(tag) && alone(tag) ? tag : ''
  }
  const step = at => {
    const tag = at.tagName.toLowerCase()
    const same = [...(at.parentElement?.children ?? [])].filter(other => other.tagName === at.tagName)
    return same.length > 1 ? `${CSS.escape(tag)}:nth-of-type(${same.indexOf(at) + 1})` : CSS.escape(tag)
  }
  let path = ''
  for (let at = e; at; at = at.parentElement) {
    const known = byId(at) || byRole(at) || byClass(at)
    path = [known || step(at), path].filter(Boolean).join(' > ')
    if (known) break
  }
  const tests = ['data-testid', 'data-test', 'data-test-id', 'data-cy', 'data-qa'].filter(name => e.getAttribute(name))
  return {
    test: tests[0] ? [tests[0], e.getAttribute(tests[0])] : null,
    label: (e.getAttribute('aria-label') || e.labels?.[0]?.innerText || '').trim().replace(/\s+/g, ' '),
    placeholder: e.getAttribute('placeholder') || '',
    id: byId(e),
    path,
  }
}"""


def check_shape(target: Any) -> bool:
    return isinstance(target, dict) and not set(target) - STABLE_KEYS and sum(kind in target for kind in _KINDS) == 1


def locate(start: Frame | FrameLocator, target: dict) -> Locator:
    """The Playwright selector of a saved target. ``web/server/browser/export.py`` writes the same as code."""
    for css in target.get("frames") or []:
        start = start.frame_locator(css)
    exact = not target.get("loose")
    if "css" in target:
        found = start.locator(str(target["css"]))
    elif "testid" in target:
        found = start.get_by_test_id(str(target["testid"]))
    elif "label" in target:
        found = start.get_by_label(str(target["label"]), exact=exact)
    elif "placeholder" in target:
        found = start.get_by_placeholder(str(target["placeholder"]), exact=exact)
    elif "text" in target:
        found = start.get_by_text(str(target["text"]), exact=exact)
    elif target.get("name") is None:
        found = start.get_by_role(target["role"])
    else:
        found = start.get_by_role(target["role"], name=str(target["name"]), exact=exact)
    if target.get("visible"):
        found = found.filter(visible=True)
    return found.nth(target["nth"] - 1) if target.get("nth") else found


async def _role(element: Locator) -> dict | None:
    """Role and name as Playwright sees them."""
    line = (await element.aria_snapshot(timeout=1000)).split("\n", 1)[0].removeprefix("- ")
    if line.startswith("'"):
        line = line[1:].replace("''", "'")
    match = _SNAPSHOT.match(line)
    name = json.loads(match[2]) if match else ""
    return {"role": match[1], "name": name} if match and name else None


async def _only(frame: Frame, target: dict, wanted: ElementHandle) -> dict | None:
    """*target*, when it means this one element and no other."""
    found = await locate(frame, target).all()
    shown = found if len(found) == 1 else [item for item in found[:50] if await item.is_visible()]
    if len(shown) != 1 or not await shown[0].evaluate("(e, wanted) => e === wanted", wanted):
        return None
    return target if len(found) == 1 else {**target, "visible": True}


async def frame_path(frame: Frame) -> list[str] | None:
    """The iframes around *frame*, from the page inwards. None when one of them cannot be named."""
    path: list[str] = []
    while (parent := frame.parent_frame) is not None:
        element = await frame.frame_element()
        css = (await element.evaluate(_OFFERS))["path"]
        if await _only(parent, {"css": css}, element) is None:
            return None
        path.insert(0, css)
        frame = parent
    return path


async def stable_target(element: Locator | ElementHandle, *, by_text: bool = True) -> dict | None:
    """The best name for *element*. Without *by_text* none that holds the text a check is about."""
    handle = element if isinstance(element, ElementHandle) else await element.element_handle()
    frame = await handle.owner_frame()
    if frame is None or (frames := await frame_path(frame)) is None:
        return None
    offers = await handle.evaluate(_OFFERS)
    targets: list[dict | None] = []
    if offers["test"]:
        attribute, value = offers["test"]
        css = f"[{attribute}={json.dumps(value, ensure_ascii=False)}]"
        targets.append({"testid": value} if attribute == "data-testid" else {"css": css})
    if by_text and isinstance(element, Locator):
        try:
            targets.append(await _role(element))
        except (PlaywrightError, ValueError):
            pass
    targets += [{key: offers[key]} for key in ("label", "placeholder") if offers[key]]
    targets += [{"css": offers[key]} for key in ("id", "path") if offers[key]]
    for target in targets:
        try:
            if target and (found := await _only(frame, target, handle)):
                return {**found, **({"frames": frames} if frames else {})}
        except PlaywrightError:
            continue
    return None
