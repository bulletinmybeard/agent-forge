"""The proxy between the test browser and the network.

A page can load, redirect to or resolve to any address by itself, so checking the URL that
was asked for is not enough. Every connection is checked here, and goes to the checked address.
"""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import secrets
from collections.abc import Sequence
from urllib.parse import urlsplit

from . import hosts

logger = logging.getLogger(__name__)

_MAX_HEAD = 256 * 1024
_CONNECT_SECONDS = 15


class FilterProxy:
    def __init__(self, allowed: Sequence[str]) -> None:
        self.allowed = tuple(allowed)
        self._approved: set[str] = set()
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()
        self.refused: list[str] = []
        # Other programs on this machine must not get through here.
        self.username, self.password = secrets.token_hex(8), secrets.token_hex(16)
        self.url = ""

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", 0, limit=_MAX_HEAD)
        self.url = f"http://127.0.0.1:{self._server.sockets[0].getsockname()[1]}"
        return self.url

    async def stop(self) -> None:
        if self._server:
            self._server.close()
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)

    def approve(self, host: str) -> None:
        """Let connections to this private host through."""
        self._approved.add(host.lower())

    def forget(self) -> None:
        self._approved.clear()

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        assert task is not None
        self._tasks.add(task)
        try:
            await self._handle(reader, writer)
        except (OSError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
            pass
        except asyncio.CancelledError:
            pass
        finally:
            self._tasks.discard(task)
            writer.close()

    def _logged_in(self, headers: list[bytes]) -> bool:
        wanted = b"Basic " + base64.b64encode(f"{self.username}:{self.password}".encode())
        sent = next(
            (h.split(b":", 1)[1].strip() for h in headers if h.lower().startswith(b"proxy-authorization:")), b""
        )
        return hmac.compare_digest(sent, wanted)

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        # Chrome repeats the request on the same connection after a 407.
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            line, *headers = head[:-4].split(b"\r\n")
            if self._logged_in(headers):
                break
            await _answer(writer, "407 Proxy Authentication Required", 'Proxy-Authenticate: Basic realm="browser"')
        method, target, version = line.split(b" ", 2)
        if method == b"CONNECT":
            host, _, port = target.decode("latin-1").rpartition(":")
            path = b""
        else:
            parts = urlsplit(target.decode("latin-1"))
            if parts.scheme != "http":
                await _answer(writer, "400 Bad Request")
                return
            host, port = parts.hostname or "", str(parts.port or 80)
            path = target.split(b"//", 1)[1].partition(b"/")[2]
            path = b"/" + path if path or not parts.query else b"/?" + parts.query.encode("latin-1")

        upstream = await self._connect(host, port, writer)
        if upstream is None:
            return
        up_reader, up_writer = upstream
        try:
            if method == b"CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            else:
                kept = [h for h in headers if not h.lower().startswith((b"proxy-", b"connection:"))]
                # One request per connection, so the next one is checked again.
                up_writer.write(b"\r\n".join([b" ".join([method, path, version]), *kept, b"Connection: close"]))
                up_writer.write(b"\r\n\r\n")
            await asyncio.gather(_pipe(reader, up_writer), _pipe(up_reader, writer))
        finally:
            up_writer.close()

    async def _connect(self, host: str, port: str, writer: asyncio.StreamWriter):
        try:
            rule = await hosts.classify_host(host, int(port), self.allowed)
        except hosts.UnknownHost:
            await _answer(writer, "502 Bad Gateway")
            return None
        except ValueError:
            rule = None
        if rule is None or (rule.private and not rule.listed and rule.host not in self._approved):
            self.refused.append(f"{host.strip('[]').lower()}:{port}")
            del self.refused[:-200]
            logger.info("refused a connection to %s:%s", host, port)
            await _answer(writer, "403 Forbidden")
            return None
        for address in rule.addresses:
            try:
                return await asyncio.wait_for(asyncio.open_connection(address, rule.port), _CONNECT_SECONDS)
            except (OSError, asyncio.TimeoutError):
                continue
        await _answer(writer, "502 Bad Gateway")
        return None


async def _answer(writer: asyncio.StreamWriter, status: str, *headers: str) -> None:
    lines = [f"HTTP/1.1 {status}", "Content-Length: 0", *headers]
    writer.write(("\r\n".join(lines) + "\r\n\r\n").encode())
    await writer.drain()


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except OSError:
        writer.close()
