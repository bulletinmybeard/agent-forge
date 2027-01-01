"""The component catalogue the web UI sends with a @design prompt."""

from __future__ import annotations

import pytest

from agentforge.design.catalogue import parse_catalogue, render_catalogue
from agentforge.design.page_check import check_page
from tests.test_design_page_check import CAT


def test_valid_catalogue_round_trips():
    assert parse_catalogue(CAT) == CAT


def nested(depth: int) -> dict:
    spec: dict = {"type": "string"}
    for _ in range(depth):
        spec = {"type": "array", "items": spec}
    return spec


@pytest.mark.parametrize(
    "raw",
    [
        None,
        [],
        {},
        {"Button": {"use": "x", "example": {}}},
        {"Button": {"use": "x", "props": {"on": {"type": "function"}}, "example": {}}},
        {"Button": {"use": "x", "props": {"v": {"type": "enum"}}, "example": {}}},
        {"Button": {"use": "x", "props": {"v": {"type": "array"}}, "example": {}}},
        {"Button": {"use": "x", "props": {"v": nested(2000)}, "example": {}}},
        {'"><script>': {"use": "x", "props": {}, "example": {}}},
        {"Button": {"use": "x" * 65536, "props": {}, "example": {}}},
    ],
)
def test_invalid_catalogue(raw):
    with pytest.raises(ValueError):
        parse_catalogue(raw)


def test_render_lists_props_and_a_working_example():
    text = render_catalogue(CAT)
    assert "TextArea" in text
    assert "label (string, required)" in text
    start = text.index('<tinker-component name="TextArea"')
    end = text.index("</tinker-component>", start) + len("</tinker-component>")
    assert check_page(text[start:end], CAT) == []


def test_example_with_an_apostrophe_stays_valid():
    entry = {**CAT["Button"], "example": {"label": "Don't <b> & go"}}
    tag = render_catalogue({"Button": entry}).splitlines()[-1]
    assert check_page(tag, CAT) == []


def test_render_names_the_limits():
    text = render_catalogue(CAT)
    assert "caption (string, 1 to 10 characters)" in text
    assert "cells (object of string)" in text
