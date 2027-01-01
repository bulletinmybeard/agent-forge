"""What a @design page may contain."""

from __future__ import annotations

import time

import pytest

from agentforge.design.drafts import draft_exports
from agentforge.design.page_check import check_page

CAT = {
    "TextArea": {
        "use": "Multi-line text.",
        "props": {
            "name": {"type": "string", "required": True},
            "label": {"type": "string", "required": True},
            "tall": {"type": "boolean"},
        },
        "example": {"name": "message", "label": "Message"},
    },
    "Button": {
        "use": "A button.",
        "props": {
            "label": {"type": "string", "required": True},
            "type": {"type": "enum", "values": ["button", "submit", "reset"]},
            "variant": {"type": "enum", "values": ["default", "primary"]},
        },
        "example": {"label": "Send"},
    },
    "Stats": {
        "use": "Figures.",
        "props": {
            "items": {
                "type": "array",
                "required": True,
                "max": 2,
                "items": {"type": "object", "props": {"value": {"type": "string", "required": True}}},
            }
        },
        "example": {"items": [{"value": "12"}]},
    },
    "Table": {
        "use": "Rows.",
        "props": {
            "caption": {"type": "string", "min": 1, "max": 10},
            "columns": {
                "type": "array",
                "min": 1,
                "unique": "id",
                "items": {"type": "object", "props": {"id": {"type": "string"}}},
            },
            "cells": {"type": "object", "each": {"type": "string"}},
        },
        "example": {"caption": "Plans"},
        "needs": ["caption", "columns"],
    },
    "Tabs": {
        "use": "Sections.",
        "props": {
            "tabs": {
                "type": "array",
                "required": True,
                "items": {
                    "type": "object",
                    "props": {"id": {"type": "string", "required": True}, "disabled": {"type": "boolean"}},
                },
            }
        },
        "example": {"tabs": [{"id": "a"}]},
        "body": '<div data-tab="a">A</div>',
    },
}

OK_PAGE = """
<main class="tl-stack tl-gap-5" style="max-width: 640px; margin: 0 auto; padding: var(--tl-space-6)">
  <h1>Contact us</h1>
  <form class="tl-card tl-stack tl-gap-4">
    <tinker-component name="TextArea" props='{"name":"message","label":"Message","tall":true}'></tinker-component>
    <div class="tl-row tl-gap-2">
      <tinker-component name="Button" props='{"label":"Clear","type":"reset"}'></tinker-component>
      <tinker-component name="Button" props='{"label":"Submit","type":"submit","variant":"primary"}'></tinker-component>
    </div>
  </form>
</main>
"""


TWO_TABS = '{"tabs":[{"id":"a"},{"id":"b"}]}'


def component(name: str, props: str, body: str = "") -> str:
    return f"<tinker-component name=\"{name}\" props='{props}'>{body}</tinker-component>"


def test_spec_page_passes():
    assert check_page(OK_PAGE, CAT) == []


@pytest.mark.parametrize(
    ("html", "reason"),
    [
        ("  ", "empty"),
        ("x" * 102401, "100 KB"),
        ("é" * 60000, "100 KB"),
        ("<script src=\"x.js\"></script>", "<script>"),
        ("<script type=\"module\">1</script>", "<script>"),
        ('<svg><script href="x"></script></svg>', "<script>"),
        ('<iframe src="https://example.com"></iframe>', "<iframe>"),
        ('<img src="x" onerror="1">', "onerror"),
        ('<a href=" java\nscript:1">x</a>', "javascript:"),
        ('<p style="color:#ff0000">x</p>', "--tl-"),
        ("<style>.a{background:rebeccapurple}</style>", "--tl-"),
        ("<style>.a{color:rgb(1,2,3)}</style>", "--tl-"),
        ("<style>.a{color:var(--tl-missing, red)}</style>", "--tl-"),
        ("<style>:root{--tl-accent:#f00}</style>", "--tl-"),
        ("<style>@media (min-width:1px){.a{color:red}}</style>", "--tl-"),
        ('<svg><path fill="red"/></svg>', "--tl-"),
        ("<style>.a{font-family:Arial}</style>", "font"),
        ('<p style="font:12px Arial">x</p>', "font"),
        ("<style>@import 'x.css';</style>", "@import"),
        ("<style>.a{background:url(https://example.com/x.png)}</style>", "url("),
        ("<style>.a{background:u\\72l(x)}</style>", "backslash"),
        (component("Nope", "{}"), "Nope"),
        (component("Button", '{"label":"Don\'t"}'), "&#39;"),
        (component("Button", "[]"), "JSON object"),
        (component("Button", "{}"), "label"),
        (component("Button", '{"label":"x","glow":true}'), "glow"),
        (component("Button", '{"label":"x","variant":"loud"}'), "primary"),
        (component("TextArea", '{"name":"a","label":"b","tall":"yes"}'), "boolean"),
        (component("Stats", '{"items":[{"value":[]}]}'), "items[0].value"),
        (component("Stats", '{"items":[{"value":"1"},{"value":"1"},{"value":"1"}]}'), "at most 2"),
        ('<tinker-component name="Button" props=\'{"label":"x"}\' /><p>gone</p>', "</tinker-component>"),
        ('<textarea name="x" /><p>gone</p>', "</textarea>"),
        ("<div class='a>b' /><p>inside</p>", "</div>"),
        ("<style>.a{font-family:Arial, var(--tl-font)}</style>", "font"),
        ("<style>.a{font:1rem 'Comic Sans MS', var(--tl-font)}</style>", "font"),
        ("<style>.a{font:1rem Arial, var(--tl-font)}</style>", "font"),
        ("<style>:root{--tl-font:Arial}</style>", "--tl-font"),
        ('<font face="Arial">x</font>', "face"),
        ('<svg><text font-family="Arial">x</text></svg>', "font"),
        (component("Table", '{"caption":" "}'), "caption must not be empty"),
        (component("Table", '{"caption":"12345678901"}'), "at most 10 characters"),
        (component("Table", '{"columns":[]}'), "columns must not be empty"),
        (component("Table", '{"columns":[{"id":"a"},{"id":"a"}]}'), "different id"),
        (component("Table", '{"caption":"x","cells":{"a":true}}'), "cells.a must be text"),
        (component("Table", "{}"), "caption or columns"),
        (component("Tabs", TWO_TABS, '<p data-tab="a">A</p>'), 'data-tab="b"'),
        (
            component("Tabs", TWO_TABS, '<p data-tab="a">A</p><p data-tab="b">B</p><p data-tab="c">C</p>'),
            'data-tab="c"',
        ),
        (component("Tabs", '{"tabs":[{"id":"a"}]}', '<p data-tab="a">A</p><p>lost</p>'), "data-tab"),
        (component("Tabs", '{"tabs":[{"id":"a"}]}', '<p data-tab="a">A</p>lost'), "data-tab"),
        (component("Button", '{"label":"x"}', "<b>lost</b>"), "Button"),
    ],
)
def test_rejects(html, reason):
    errors = check_page(html, CAT)
    assert errors and any(reason in error for error in errors), errors


@pytest.mark.parametrize(
    "css",
    [
        "color:var(--tl-danger)",
        "background:color-mix(in srgb, var(--tl-accent) 20%, transparent)",
        "color:inherit;border-color:currentColor",
        "font-family:var(--tl-font-mono)",
        "font:inherit",
        "font: 600 14px var(--tl-font)",
        "font: 600 clamp(1rem, 2vw, 2rem)/1.4 var(--tl-font), sans-serif",
        "grid-area:tan",
        "box-shadow:var(--tl-shadow) !important",
        "content:'\\2192 red'",
    ],
)
def test_allows_theme_values(css):
    assert check_page(f"<style>#add .red {{ {css} }}</style>", CAT) == []


@pytest.mark.parametrize(
    "html",
    [
        '<br/><img src="https://example.com/a.png"/><input name="x" />',
        '<svg><g><path d="M0 0"/></g><circle r="1" /></svg><p>x</p>',
        component("Tabs", '{"tabs":[{"id":"a"},{"id":"b","disabled":true}]}', '\n<p data-tab="a">A</p>\n'),
        component("Table", '{"caption":"Plans","cells":{"a":"x","b":2}}'),
    ],
)
def test_allows_markup(html):
    assert check_page(html, CAT) == []


def test_an_svg_may_use_its_own_gradient():
    assert check_page('<svg><path fill="url(#fade)"/><path fill="none"/></svg>', CAT) == []


def test_a_number_is_accepted_where_text_is_expected():
    assert check_page(component("Stats", '{"items":[{"value":12}]}'), CAT) == []


def test_reports_every_problem_at_once():
    assert len(check_page('<iframe></iframe><p style="color:red">x</p>', CAT)) == 2


def test_deep_nesting_is_an_error_not_a_crash():
    assert check_page(component("Stats", '{"items":' + "[" * 50000 + "}"), CAT)
    assert isinstance(check_page("<div>" * 20000, CAT), list)


def test_unclosed_comments_stay_fast():
    started = time.perf_counter()
    check_page("<!--" * 25000, CAT)
    check_page("<style>" + "/*" * 50000, CAT)
    assert time.perf_counter() - started < 1


DARK = '<main data-page-theme="dark">{}</main>'
COLOURS = [
    '<p style="color:#ff0000">x</p>',
    "<style>.a{background:linear-gradient(red, rgb(1,2,3))}</style>",
    "<style>:root[data-theme]{--tl-accent:#7c3aed}</style>",
    '<svg><rect fill="tomato"/></svg>',
]


@pytest.mark.parametrize("html", COLOURS)
def test_declared_theme_allows_colours(html):
    assert check_page(DARK.format(html), CAT) == []
    errors = check_page(html, CAT)
    assert errors and "data-page-theme" in errors[0]


@pytest.mark.parametrize("value", ["Dark", "", "both"])
def test_bad_theme_value(value):
    errors = check_page(f'<main data-page-theme="{value}">x</main>', CAT)
    assert errors == ['data-page-theme must be "dark" or "light", the same everywhere.']


def test_two_themes_rejected():
    errors = check_page(DARK.format('<p data-page-theme="light">x</p>'), CAT)
    assert errors == ['data-page-theme must be "dark" or "light", the same everywhere.']


def test_theme_in_text_or_comment_declares_nothing():
    html = '<!-- data-page-theme="dark" --><p style="color:red">data-page-theme="dark"</p>'
    assert check_page(html, CAT)


@pytest.mark.parametrize(
    "html",
    [
        "<style>@import 'x.css';</style>",
        "<style>.a{font-family:Arial}</style>",
        "<style>.a{background:url(https://x.example/a.png)}</style>",
        "<iframe></iframe>",
    ],
)
def test_declared_theme_lifts_only_colours(html):
    assert check_page(DARK.format(html), CAT)


@pytest.mark.parametrize("html", ["<script>document.title = 'a';</script>", '<script>const s = "#ff0000";</script>'])
def test_allows_inline_scripts(html):
    assert check_page(html, CAT) == []


def tag(name: str, props: str = "{}") -> str:
    return f"<tinker-component name=\"{name}\" props='{props}'></tinker-component>"


def test_accepts_a_draft_component():
    assert check_page(tag("Rating", '{"stars": 4}'), CAT, {"Rating"}) == []


def test_changed_component_takes_new_props():
    name = next(iter(CAT))
    errors = check_page(tag(name, '{"brandNew": 1}'), CAT, {name})
    assert not any("brandNew" in error for error in errors)


def test_unknown_component_is_still_rejected():
    assert any("Gauge" in error for error in check_page(tag("Gauge"), CAT, {"Rating"}))


def test_draft_exports():
    tsx = "export function Rating() {}\nexport const Star = 1\nexport { Half, helper, Full as Whole }\nfunction Hidden() {}"
    assert draft_exports({"rating": {"tsx": tsx, "css": ""}}) == {"Rating", "Star", "Half", "Whole"}


def test_the_showcase_offers_no_component():
    assert draft_exports({"Sheet": {"tsx": "export function ComponentSheet() {}", "css": ""}}) == set()
