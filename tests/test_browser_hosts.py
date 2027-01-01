"""Which addresses ``@browser`` may open without asking, after asking, or never."""

from __future__ import annotations

import asyncio

import pytest

from agentforge.browser import hosts
from agentforge.browser.hosts import NeverAllowed, UnknownHost, classify

ADDRESSES = {
    "www.example.test": ["93.184.216.34"],
    "example.test": ["93.184.216.34"],
    "a.example.test": ["93.184.216.34"],
    "notexample.test": ["93.184.216.34"],
    "mixed.example.test": ["93.184.216.34", "10.0.0.5"],
    "meta.example.test": ["169.254.169.254"],
    "localhost": ["127.0.0.1", "::1"],
}


@pytest.fixture(autouse=True)
def names(monkeypatch):
    async def resolve(host, port):
        if host not in ADDRESSES:
            raise UnknownHost(host)
        return ADDRESSES[host]

    monkeypatch.setattr(hosts, "lookup", resolve)


def rule(url, *allowed):
    return asyncio.run(classify(url, allowed))


@pytest.mark.parametrize(
    ("url", "allowed", "listed", "private"),
    [
        ("https://www.example.test/", (), False, False),
        ("http://localhost:3000", (), False, True),
        ("http://localhost:3000", ("localhost",), True, True),
        ("http://localhost:3000", ("localhost:8080",), False, True),
        ("http://localhost:3000", ("LOCALHOST:3000",), True, True),
        ("https://a.example.test", ("*.example.test",), True, False),
        ("https://example.test", ("*.example.test",), False, False),
        ("https://notexample.test", ("*.example.test",), False, False),
        ("https://WWW.example.test.", ("www.example.test",), True, False),
        ("https://mixed.example.test", (), False, True),
        ("http://192.168.0.1/", (), False, True),
        ("http://100.64.0.1/", (), False, True),
        ("http://[::ffff:127.0.0.1]/", (), False, True),
        ("http://[64:ff9b::a00:5]/", (), False, True),
        ("http://0.0.0.0/", (), False, True),
    ],
)
def test_classify(url, allowed, listed, private):
    found = rule(url, *allowed)
    assert (found.listed, found.private) == (listed, private)


@pytest.mark.parametrize(
    "url",
    [
        "http://169.254.169.254/",
        "http://meta.example.test/",
        "http://[fe80::1]/",
        "http://[::ffff:169.254.169.254]/",
        "http://224.0.0.1/",
        "file:///etc/hosts",
        "chrome://settings",
        "javascript:1",
        "http:///nohost",
    ],
)
def test_never(url):
    for allowed in ((), ("*", "169.254.169.254", "meta.example.test")):
        with pytest.raises(NeverAllowed):
            rule(url, *allowed)


def test_port_and_host_are_kept():
    assert (rule("https://a.example.test/x").host, rule("https://a.example.test/x").port) == ("a.example.test", 443)
    assert rule("http://localhost:3000").port == 3000


def test_unknown_name():
    with pytest.raises(UnknownHost):
        rule("https://missing.example.test")
