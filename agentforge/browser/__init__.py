"""Live browser tests (``@browser``): the ``browser`` block of framework-config.yaml."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agentforge.config import get_config

# In the answer to a step on a control that the site undoes. The run goes on without that control.
BROKEN_CONTROL = "this control is broken"


@dataclass(frozen=True)
class BrowserSettings:
    enabled: bool = False
    allowed_hosts: tuple[str, ...] = ()
    idle_close_seconds: int = 600
    max_run_seconds: int = 900
    show_window: bool = False


def _positive(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def browser_settings() -> BrowserSettings:
    config = get_config()
    hosts = config.get("browser.allowed_hosts")
    # A plain string would be read letter by letter.
    names = [str(host).strip().lower() for host in hosts if host] if isinstance(hosts, list) else []
    return BrowserSettings(
        enabled=config.get("browser.enabled", False) is True,
        allowed_hosts=tuple(name for name in names if name),
        idle_close_seconds=_positive(config.get("browser.idle_close_seconds"), 600),
        max_run_seconds=_positive(config.get("browser.max_run_seconds"), 900),
        show_window=config.get("browser.show_window", False) is True,
    )
