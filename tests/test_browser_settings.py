"""The ``browser`` block of framework-config.yaml."""

from __future__ import annotations

from dataclasses import fields
from pathlib import Path

import yaml

from agentforge import browser
from agentforge.browser import BrowserSettings, browser_settings

DEFAULTS = BrowserSettings(False, (), 600, 900, False)


def read(monkeypatch, **values):
    class Config:
        def get(self, path, default=None):
            return values.get(path.removeprefix("browser."), default)

    monkeypatch.setattr(browser, "get_config", lambda: Config())
    return browser_settings()


def test_defaults_without_a_section(monkeypatch):
    assert read(monkeypatch) == DEFAULTS


def test_wrong_values_fall_back(monkeypatch):
    found = read(monkeypatch, enabled="yes", allowed_hosts="localhost", idle_close_seconds="x", max_run_seconds=-1)
    assert found == DEFAULTS


def test_hosts_are_cleaned(monkeypatch):
    assert read(monkeypatch, allowed_hosts=[" Localhost ", "", None, "*.Example.test"]).allowed_hosts == (
        "localhost",
        "*.example.test",
    )


def test_the_example_file_matches_the_defaults(monkeypatch):
    example = Path(__file__).parent.parent / "framework-config.example.yaml"
    block = yaml.safe_load(example.read_text())["browser"]
    assert set(block) == {field.name for field in fields(BrowserSettings)}
    assert read(monkeypatch, **block) == DEFAULTS
