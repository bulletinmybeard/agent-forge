"""What the url check accepts as an address."""

from __future__ import annotations

import pytest

from agentforge.browser.engine import _same_path

PAGE = "http://localhost:4321/tools/cron-explorer/"


@pytest.mark.parametrize(
    "wanted",
    [
        "/tools/cron-explorer/",
        "/tools/cron-explorer",
        "*/tools/cron-explorer/",
        "*/tools/cron-explorer",
        "*cron-explorer*",
        "*://localhost:4321/tools/*",
        "localhost:4321/tools/cron-explorer/",
        "http://localhost:4321/tools/*",
        "*",
    ],
)
def test_matches(wanted):
    assert _same_path(PAGE, wanted)


@pytest.mark.parametrize(
    "wanted", ["*/tools/jwt-inspector/", "*/tools/", "/tools/", "*.example.com/*", "/cron-explorer/"]
)
def test_does_not_match(wanted):
    assert not _same_path(PAGE, wanted)


def test_a_query_counts_only_when_named():
    assert _same_path(f"{PAGE}?a=1", "*/tools/cron-explorer/")
    assert not _same_path(f"{PAGE}?a=1", "*/tools/cron-explorer/?a=2")
