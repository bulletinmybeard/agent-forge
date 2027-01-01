"""Screenshots of web_fetch_rendered, loaded for the model."""

from __future__ import annotations

import base64
import io

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from PIL import Image

from agentforge.tools import screenshots
from agentforge.tools.screenshots import MARKED, load_screenshot, marked_screenshot, screenshot_name
from web.server import api

URL = "https://example.com/"


def _png(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height)).save(buffer, "PNG")
    return buffer.getvalue()


def _size(b64: str | None) -> tuple[int, int]:
    assert b64
    return Image.open(io.BytesIO(base64.b64decode(b64))).size


@pytest.fixture
def shots(tmp_path, monkeypatch):
    folder = tmp_path / "screenshots"
    folder.mkdir()
    monkeypatch.setattr(screenshots, "_screenshots_dir", lambda: folder)
    return folder


def test_marker_must_match_the_called_url():
    name = screenshot_name(URL)
    assert marked_screenshot(URL, f"text\n{MARKED.format(name=name)}\n") == name
    other = MARKED.format(name=screenshot_name("https://other.example/"))
    assert marked_screenshot(URL, f"text\n{other}") is None
    assert marked_screenshot(URL, f"{MARKED.format(name=name)}\nmore page text") is None
    assert marked_screenshot(URL, "Error rendering page: boom") is None


def test_name_matches_the_renderer_clean_up():
    assert screenshot_name(" example.com/ ") == screenshot_name(URL)


def test_large_image_is_scaled_then_cut(shots):
    (shots / "a.png").write_bytes(_png(2560, 12000))
    assert _size(load_screenshot("a.png")) == (1280, 4000)


def test_small_image_keeps_its_size(shots):
    (shots / "a.png").write_bytes(_png(800, 600))
    assert _size(load_screenshot("a.png")) == (800, 600)


def test_fetch_used_when_file_is_missing(shots):
    assert _size(load_screenshot("a.png", lambda name: _png(10, 20))) == (10, 20)


def test_unreadable_image_gives_none(shots):
    (shots / "a.png").write_bytes(b"not a png")
    assert load_screenshot("a.png") is None
    assert load_screenshot("missing.png") is None


def test_internal_route(tmp_path, monkeypatch):
    (tmp_path / "screenshots").mkdir()
    (tmp_path / "screenshots" / "a.png").write_bytes(b"bytes")
    (tmp_path / "secret.txt").write_text("no")
    monkeypatch.setattr(api, "_upload_base", tmp_path)
    app = FastAPI()
    app.include_router(api.internal)
    client = TestClient(app)
    assert client.get("/internal/screenshots/a.png").content == b"bytes"
    assert client.get("/internal/screenshots/missing.png").status_code == 404
    assert client.get("/internal/screenshots/..%2Fsecret.txt").status_code in (403, 404)
