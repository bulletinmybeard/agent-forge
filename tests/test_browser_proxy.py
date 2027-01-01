"""The proxy all of Chrome's traffic goes through."""

from __future__ import annotations

import asyncio
import base64
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from agentforge.browser import hosts
from agentforge.browser.proxy import FilterProxy


@asynccontextmanager
async def setup(monkeypatch, *allowed, addresses=None):
    """A site on 127.0.0.1 that every test name points to, and the proxy."""
    requests, lookups = [], []

    async def site(reader, writer):
        head = await reader.readuntil(b"\r\n\r\n")
        requests.append(head.decode())
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\nhi")
        await writer.drain()
        writer.close()

    async def lookup(host, port):
        lookups.append(host)
        return (addresses or {}).get(host, ["127.0.0.1"])

    monkeypatch.setattr(hosts, "lookup", lookup)
    server = await asyncio.start_server(site, "127.0.0.1", 0)
    proxy = FilterProxy(allowed)
    await proxy.start()
    try:
        yield proxy, server.sockets[0].getsockname()[1], requests, lookups
    finally:
        await proxy.stop()
        server.close()


async def ask(proxy, line, *, login=True, then=b""):
    at = urlsplit(proxy.url)
    reader, writer = await asyncio.open_connection(at.hostname, at.port)
    head = f"{line} HTTP/1.1\r\nHost: x\r\nProxy-Connection: keep-alive\r\n"
    if login:
        token = base64.b64encode(f"{proxy.username}:{proxy.password}".encode()).decode()
        head += f"Proxy-Authorization: Basic {token}\r\n"
    writer.write(head.encode() + b"\r\n")
    await writer.drain()
    answer = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
    if then and b" 200 " in answer:
        writer.write(then)
        await writer.drain()
        answer += await asyncio.wait_for(reader.read(), 3)
    writer.close()
    return answer.decode()


def test_passes_what_is_approved(monkeypatch):
    async def run():
        async with setup(monkeypatch) as (proxy, port, requests, lookups):
            proxy.approve("app.example.test")
            assert " 200 " in await ask(proxy, f"GET http://app.example.test:{port}/a?b=1")
            assert requests[0].startswith("GET /a?b=1 HTTP/1.1")
            assert "Proxy-" not in requests[0]
            tunnel = await ask(proxy, f"CONNECT app.example.test:{port}", then=b"GET /t HTTP/1.1\r\n\r\n")
            assert tunnel.endswith("hi")
            assert lookups == ["app.example.test"] * 2

    asyncio.run(run())


def test_refuses_private_hosts(monkeypatch):
    async def run():
        async with setup(monkeypatch, "listed.example.test") as (proxy, port, requests, _):
            assert " 403 " in await ask(proxy, f"GET http://router.example.test:{port}/")
            assert " 403 " in await ask(proxy, f"CONNECT router.example.test:{port}")
            assert " 200 " in await ask(proxy, f"GET http://listed.example.test:{port}/")
            assert len(requests) == 1
            assert proxy.refused == [f"router.example.test:{port}"] * 2
            proxy.approve("router.example.test")
            assert " 200 " in await ask(proxy, f"GET http://router.example.test:{port}/")
            proxy.forget()
            assert " 403 " in await ask(proxy, f"GET http://router.example.test:{port}/")

    asyncio.run(run())


def test_link_local_stays_refused(monkeypatch):
    async def run():
        addresses = {"meta.example.test": ["169.254.169.254"]}
        async with setup(monkeypatch, "meta.example.test", addresses=addresses) as (proxy, port, *_):
            proxy.approve("meta.example.test")
            assert " 403 " in await ask(proxy, "GET http://meta.example.test/")

    asyncio.run(run())


def test_needs_its_own_login(monkeypatch):
    async def run():
        async with setup(monkeypatch, "*.example.test") as (proxy, port, requests, _):
            assert " 407 " in await ask(proxy, f"GET http://a.example.test:{port}/", login=False)
            assert " 407 " in await ask(proxy, f"CONNECT a.example.test:{port}", login=False)
            assert requests == []

    asyncio.run(run())


def test_nobody_answers(monkeypatch):
    async def run():
        async with setup(monkeypatch, "*.example.test") as (proxy, *_):
            assert " 502 " in await ask(proxy, "GET http://a.example.test:1/")
            assert proxy.refused == []

    asyncio.run(run())
