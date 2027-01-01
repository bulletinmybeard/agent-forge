"""The ``sub_agents`` block of framework-config.yaml."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from agentforge.config import get_config
from agentforge.tools.routing import agent_dispatch_timeout

logger = logging.getLogger(__name__)

# Room for the scheduler to end a run before SAQ kills its job.
_JOB_TIMEOUT_MARGIN = 30


@dataclass(frozen=True)
class SubAgentSettings:
    enabled: bool
    start: str
    max_running: int
    max_per_group: int
    timeout_seconds: int


def _positive(value: Any, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def sub_agent_settings() -> SubAgentSettings:
    config = get_config()
    timeout = _positive(config.get("sub_agents.timeout_seconds"), 600)
    limit = int(agent_dispatch_timeout()) - _JOB_TIMEOUT_MARGIN
    if timeout > limit:
        logger.warning("sub_agents.timeout_seconds %d is above the job timeout, using %d", timeout, limit)
        timeout = limit
    return SubAgentSettings(
        enabled=config.get("sub_agents.enabled", False) is True,
        start="auto" if config.get("sub_agents.start") == "auto" else "ask",
        max_running=_positive(config.get("sub_agents.max_running"), 3),
        max_per_group=_positive(config.get("sub_agents.max_per_group"), 6),
        timeout_seconds=timeout,
    )


def extra_agent_slots() -> int:
    """Worker slots on top of the normal ones."""
    settings = sub_agent_settings()
    return settings.max_running if settings.enabled else 0
