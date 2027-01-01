"""The screenshot of a ``web_fetch_rendered`` call, scaled for a vision model."""

from __future__ import annotations

import base64
import io
from collections.abc import Callable

from chalkbox.logging.bridge import get_logger
from PIL import Image

from .web_render import _screenshot_filename, _screenshots_dir

logger = get_logger(__name__)

MARKED = "<!-- SCREENSHOT:/api/screenshots/{name} -->"
MAX_WIDTH = 1280
MAX_HEIGHT = 4000


def screenshot_name(url: str) -> str:
    """The file name ``web_fetch_rendered`` uses for *url*."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        url = f"https://{url}"
    return _screenshot_filename(url)


def marked_screenshot(url: str, output: str) -> str | None:
    """The file name, when *output* says this call saved one.

    Only the last line counts. Page text can hold a marker of its own, and a failed
    render must not pick up an older picture.
    """
    name = screenshot_name(url)
    return name if output.rstrip().endswith(MARKED.format(name=name)) else None


def load_screenshot(name: str, fetch: Callable[[str], bytes | None] | None = None) -> str | None:
    """Base64 PNG of screenshot *name*, or None. *fetch* covers a file saved on another host."""
    try:
        path = _screenshots_dir() / name
        data = path.read_bytes() if path.is_file() else (fetch(name) if fetch else None)
        if not data:
            return None
        image = Image.open(io.BytesIO(data))
        if image.width > MAX_WIDTH:
            image = image.resize((MAX_WIDTH, max(1, round(image.height * MAX_WIDTH / image.width))))
        if image.height > MAX_HEIGHT:
            image = image.crop((0, 0, image.width, MAX_HEIGHT))
        buffer = io.BytesIO()
        image.save(buffer, "PNG")
    except Exception as exc:  # noqa: BLE001 — a picture is never worth failing the run
        logger.warning("screenshot %s could not be loaded: %s", name, exc)
        return None
    return base64.b64encode(buffer.getvalue()).decode("ascii")
