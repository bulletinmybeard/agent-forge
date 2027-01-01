"""Accept or reject the HTML of a ``@design`` page.

This keeps pages inside the theme and gives the model a reason it can act on.
It is not the security boundary: the web UI renders pages, inline scripts included,
in a sandboxed iframe without an origin and without network requests.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Iterator
from html.parser import HTMLParser
from typing import Any

from bs4 import BeautifulSoup
from bs4.element import NavigableString, Tag

MAX_PAGE_BYTES = 102_400
MAX_ERRORS = 20

FORBIDDEN_TAGS = ("iframe", "object", "embed", "link", "meta", "base")
COLOUR_ATTRIBUTES = ("fill", "stroke", "stop-color", "flood-color", "lighting-color", "color", "bgcolor")

VOID_TAGS = frozenset("area br col embed hr img input link meta source track wbr base param".split())

# An unclosed comment runs to the end, as in a browser. Without that the search is quadratic.
_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
_CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.S)
_CSS_STRING = re.compile(r'"(?:\\.|[^"\\\n])*"|\'(?:\\.|[^\'\\\n])*\'')
# Only the name goes. A fallback such as var(--tl-x, red) is still a literal.
_VAR_NAME = re.compile(r"var\(\s*--[\w-]+")
# A page that declares a theme may use any colour. The panel then shows it in that theme only.
THEME_ATTRIBUTE = "data-page-theme"
THEMES = ("dark", "light")
_DECLARE = f' Or declare {THEME_ATTRIBUTE}="dark" on the outermost element.'
_COLOUR_LITERAL = re.compile(
    r"#[0-9a-f]{3,8}\b|(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\([^)]*\)?", re.I
)
_COLOUR_PROPERTY = re.compile(
    r"--.*|(?:-webkit-)?(?:color|fill|stroke|background.*|border.*|outline.*|text-decoration.*|column-rule.*"
    r"|mask.*|filter|backdrop-filter|.*-color|.*shadow)"
)
_WORD = re.compile(r"(?<![\w-])[a-z]+(?![\w-])", re.I)
_FONT_VALUE = re.compile(r"var\(\s*--tl-font(?:-mono)?\s*\)(?:\s*,\s*(?:sans-serif|serif|monospace))*$")
_FONT_KEYWORDS = frozenset({"inherit", "initial", "unset", "revert", "revert-layer"})
_PARENTHESES = re.compile(r"\([^()]*\)")
_BLANKS = re.compile(r"[\x00-\x20]+")

NAMED_COLOURS = frozenset(
    """
    aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood
    cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod darkgray
    darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon darkseagreen
    darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue dimgray dimgrey dodgerblue
    firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod gray green greenyellow grey honeydew
    hotpink indianred indigo ivory khaki lavender lavenderblush lawngreen lemonchiffon lightblue lightcoral lightcyan
    lightgoldenrodyellow lightgray lightgreen lightgrey lightpink lightsalmon lightseagreen lightskyblue lightslategray
    lightslategrey lightsteelblue lightyellow lime limegreen linen magenta maroon mediumaquamarine mediumblue
    mediumorchid mediumpurple mediumseagreen mediumslateblue mediumspringgreen mediumturquoise mediumvioletred
    midnightblue mintcream mistyrose moccasin navajowhite navy oldlace olive olivedrab orange orangered orchid
    palegoldenrod palegreen paleturquoise palevioletred papayawhip peachpuff peru pink plum powderblue purple
    rebeccapurple red rosybrown royalblue saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue
    slateblue slategray slategrey snow springgreen steelblue tan teal thistle tomato turquoise violet wheat white
    whitesmoke yellow yellowgreen
    """.split()
)


def _colour_literal(value: str, *, named: bool) -> str | None:
    value = _VAR_NAME.sub("(", value)
    match = _COLOUR_LITERAL.search(value)
    if match:
        return match.group(0)
    if named:
        return next((word for word in _WORD.findall(value) if word.lower() in NAMED_COLOURS), None)
    return None


def _fixed_font(value: str, *, family_only: bool) -> bool:
    """True when a font value names anything but a theme font."""
    if value.lower() in _FONT_KEYWORDS:
        return False
    match = _FONT_VALUE.search(value)
    if not match:
        return True
    before = value[: match.start()].strip()
    if family_only:
        return bool(before)
    # Size and weight come before the family. A comma or a quote there means another family.
    while (shorter := _PARENTHESES.sub("", before)) != before:
        before = shorter
    return any(char in before for char in ",\"'")


def _declarations(css: str, *, inline: bool) -> Iterator[tuple[str, str]]:
    depth = 1 if inline else 0
    start = 0
    for index, char in enumerate(css + (";" if inline else "")):
        if char not in "{};":
            continue
        if char != "{" and depth > 0:
            name, colon, value = css[start:index].partition(":")
            if colon:
                yield name.strip().lower(), value.replace("!important", "").strip()
        if char == "{":
            depth += 1
        elif char == "}":
            depth = max(0, depth - 1)
        start = index + 1


def _check_css(css: str, *, inline: bool, any_colour: bool) -> Iterator[str]:
    css = _CSS_STRING.sub('""', _CSS_COMMENT.sub(" ", css))
    if "\\" in css:
        yield "CSS: a backslash is only allowed inside a quoted string."
        return
    lowered = css.lower()
    if "@import" in lowered:
        yield "CSS: @import is not allowed."
    if re.search(r"url\((?!\s*[\"']?#)|image-set\(", lowered):
        yield "CSS: url() is not allowed. Show images with <img> and an https address."
    for name, value in _declarations(css, inline=inline):
        literal = None if any_colour else _colour_literal(value, named=bool(_COLOUR_PROPERTY.fullmatch(name)))
        if literal:
            yield f'CSS: "{name}" uses the colour {literal}. Use a theme colour such as var(--tl-accent).{_DECLARE}'
        if name.startswith("--tl-font"):
            yield f'CSS: "{name}" is a theme variable. It cannot be changed.'
        if name in ("font", "font-family") and _fixed_font(value, family_only=name == "font-family"):
            yield f'CSS: "{name}" must use var(--tl-font) or var(--tl-font-mono).'


def _check_value(value: Any, spec: dict[str, Any], path: str) -> Iterator[str]:
    kind = spec["type"]
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if kind == "string":
        if not isinstance(value, str) and not number:
            yield f"{path} must be text"
            return
        text = str(value)
        if spec.get("min") and not text.strip():
            yield f"{path} must not be empty"
        elif "max" in spec and len(text) > spec["max"]:
            yield f"{path} may have at most {spec['max']} characters"
    elif kind == "number":
        if not number:
            yield f"{path} must be a number"
    elif kind == "boolean":
        if not isinstance(value, bool):
            yield f"{path} must be a boolean, true or false"
    elif kind == "enum":
        if value not in spec["values"]:
            yield f"{path} must be one of: {', '.join(spec['values'])}"
    elif kind == "array":
        if not isinstance(value, list):
            yield f"{path} must be a list"
            return
        if len(value) < spec.get("min", 0):
            yield f"{path} must not be empty"
        if "max" in spec and len(value) > spec["max"]:
            yield f"{path} may have at most {spec['max']} entries"
        if key := spec.get("unique"):
            ids = [str(item[key]).strip() for item in value if isinstance(item, dict) and key in item]
            if len(set(ids)) < len(ids):
                yield f"{path}: every entry needs a different {key}"
        for index, item in enumerate(value):
            yield from _check_value(item, spec["items"], f"{path}[{index}]")
    elif not isinstance(value, dict):
        yield f"{path} must be an object"
    elif "props" in spec:
        yield from _check_props(value, spec["props"], f"{path}.")
    elif "each" in spec:
        for key, item in value.items():
            yield from _check_value(item, spec["each"], f"{path}.{key}")


def _check_props(props: dict[str, Any], specs: dict[str, dict], prefix: str = "") -> Iterator[str]:
    for key, value in props.items():
        if key in specs:
            yield from _check_value(value, specs[key], f"{prefix}{key}")
        else:
            yield f"{prefix}{key} does not exist. Props: {', '.join(specs)}"
    for key, spec in specs.items():
        if spec.get("required") and key not in props:
            yield f"{prefix}{key} is required"


def _check_content(element: Tag, name: str, entry: dict, props: dict) -> Iterator[str]:
    """What stands inside a component is only shown when it belongs to a tab."""
    children = [child for child in element.children if isinstance(child, Tag)]
    loose = any(type(child) is NavigableString and child.strip() for child in element.children)
    if "body" not in entry:
        if children or loose:
            yield f"{name} shows no content of its own. Move what is inside the tag out of it."
        return
    tabs = props.get("tabs")
    if not isinstance(tabs, list) or not all(isinstance(tab, dict) for tab in tabs):
        return
    if loose or any(not child.get("data-tab") for child in children):
        yield f'{name}: everything inside the tag must be in an element with data-tab="<id>".'
    panels = Counter(str(child.get("data-tab")) for child in children if child.get("data-tab"))
    wanted = {str(tab.get("id")): bool(tab.get("disabled")) for tab in tabs}
    for tab, disabled in wanted.items():
        if panels[tab] != 1 and not (disabled and panels[tab] == 0):
            yield f'{name}: put exactly one element with data-tab="{tab}" inside the tag.'
    for tab in panels:
        if tab not in wanted:
            yield f'{name}: data-tab="{tab}" has no entry in tabs.'


def _check_component(element: Tag, catalogue: dict[str, dict], drafts: set[str]) -> Iterator[str]:
    name = str(element.get("name") or "")
    raw_props = str(element.get("props") or "")
    if name not in catalogue and name not in drafts:
        yield f'There is no component "{name}". Available: {", ".join(catalogue)}.'
        return
    try:
        props = json.loads(raw_props or "{}")
    except (ValueError, RecursionError):
        yield f"{name}: props is not valid JSON. Write an apostrophe inside a value as &#39;."
        return
    if not isinstance(props, dict):
        yield f"{name}: props must be a JSON object."
        return
    if name not in catalogue:
        return
    entry = catalogue[name]
    if name in drafts:
        # A changed component may take props the list does not know yet.
        props = {key: value for key, value in props.items() if key in entry["props"]}
    for problem in _check_props(props, entry["props"]):
        yield f"{name}: {problem}."
    needs = entry.get("needs") or []
    if needs and not any(props.get(key) for key in needs):
        yield f"{name}: give it {' or '.join(needs)}."
    yield from _check_content(element, name, entry, props)


class _SelfClosed(HTMLParser):
    """Finds "/>" where a browser ignores it, so that the rest of the page ends up inside the tag."""

    def __init__(self) -> None:
        super().__init__()
        self.found: dict[str, None] = {}
        self._drawing = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in ("svg", "math"):
            self._drawing += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in ("svg", "math"):
            self._drawing = max(0, self._drawing - 1)

    def handle_startendtag(self, tag: str, attrs: list) -> None:
        if not self._drawing and tag not in VOID_TAGS and tag not in ("svg", "math", "tinker-component"):
            self.found[tag] = None


def _problems(html: str, catalogue: dict[str, dict], drafts: set[str]) -> Iterator[str]:
    source = _COMMENT.sub("", html).lower()
    if len(re.findall(r"<tinker-component[\s/>]", source)) != source.count("</tinker-component>"):
        yield 'Every <tinker-component> needs its own </tinker-component>. "/>" does not close it.'

    self_closed = _SelfClosed()
    self_closed.feed(source)
    for tag in self_closed.found:
        yield f'"/>" does not close <{tag}>. Write </{tag}>.'

    soup = BeautifulSoup(html, "html.parser")
    declared = {str(element[THEME_ATTRIBUTE]) for element in soup.find_all(attrs={THEME_ATTRIBUTE: True})}
    fixed = len(declared) == 1 and declared <= set(THEMES)
    if declared and not fixed:
        yield f'{THEME_ATTRIBUTE} must be "dark" or "light", the same everywhere.'
    for element in soup.find_all(True):
        tag = element.name.lower()
        if tag in FORBIDDEN_TAGS:
            yield f"<{tag}> is not allowed."
            continue
        if tag == "script" and element.attrs:
            yield "<script> takes no attributes. Write the code inside the tag."
        if tag == "style":
            yield from _check_css(element.get_text(), inline=False, any_colour=fixed)
        if tag == "tinker-component":
            yield from _check_component(element, catalogue, drafts)
        for attribute, value in element.attrs.items():
            name = attribute.lower()
            text = " ".join(value) if isinstance(value, list) else str(value or "")
            if name.startswith("on"):
                yield f"The attribute {name} is not allowed. Use addEventListener in a <script>."
            elif _BLANKS.sub("", text).lower().startswith("javascript:"):
                yield f"{name}: javascript: addresses are not allowed."
            elif name == "style":
                yield from _check_css(text, inline=True, any_colour=fixed)
            elif name == "face" or (name == "font-family" and _fixed_font(text, family_only=True)):
                yield f"The attribute {name} is not allowed. Use font-family: var(--tl-font) in CSS."
            elif name in COLOUR_ATTRIBUTES and not fixed:
                literal = _colour_literal(re.sub(r"url\(\s*#[^)]*\)", "", text), named=True)
                if literal:
                    yield f'{name}="{literal}" is a fixed colour. Use a theme colour such as var(--tl-accent).{_DECLARE}'


def check_page(html: str, catalogue: dict[str, dict], drafts: set[str] | None = None) -> list[str]:
    """Everything wrong with a page, as sentences for the model. Empty means accepted."""
    if not html.strip():
        return ["The page is empty."]
    if len(html.encode()) > MAX_PAGE_BYTES:
        return ["The page is over the 100 KB limit."]
    return list(dict.fromkeys(_problems(html, catalogue, drafts or set())))[:MAX_ERRORS]
