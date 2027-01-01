"""Which hosts the test browser may reach: listed, public, private or never."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_PORTS = {"http": 80, "https": 443}


class NeverAllowed(ValueError):
    """No list and no answer from the user can allow this address."""


class UnknownHost(ValueError):
    """The name has no address."""


@dataclass(frozen=True)
class HostRule:
    host: str
    port: int
    listed: bool
    private: bool
    addresses: tuple[str, ...] = ()


async def lookup(host: str, port: int) -> list[str]:
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise UnknownHost(f"The name {host} has no address.") from exc
    return list(dict.fromkeys(str(item[4][0]) for item in found))


def _address(text: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address:
    address = ipaddress.ip_address(text.split("%")[0])
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return address.ipv4_mapped
        if address in _NAT64:
            return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return address


def _matches(host: str, port: int, pattern: str) -> bool:
    name, _, wanted = pattern.lower().rpartition(":")
    if not name or not wanted.isdigit():
        name, wanted = pattern.lower(), ""
    if wanted and int(wanted) != port:
        return False
    if name.startswith("*."):
        return host.endswith(name[1:])
    return host == name


async def classify_host(host: str, port: int, allowed: Sequence[str]) -> HostRule:
    host = host.strip("[]").rstrip(".").lower()
    if not host:
        raise NeverAllowed("The address has no host.")
    try:
        texts = [str(ipaddress.ip_address(host))]
    except ValueError:
        texts = await lookup(host, port)
    addresses = [_address(text) for text in texts]
    if any(address.is_link_local or address.is_multicast for address in addresses):
        raise NeverAllowed(f"{host} is a link-local address. The test browser never opens those.")
    return HostRule(
        host=host,
        port=port,
        listed=any(_matches(host, port, pattern) for pattern in allowed),
        private=not all(address.is_global for address in addresses),
        addresses=tuple(texts),
    )


async def classify(url: str, allowed: Sequence[str]) -> HostRule:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname or "", parts.port
    except ValueError as exc:
        raise NeverAllowed("This is not a valid address.") from exc
    if parts.scheme.lower() not in _PORTS:
        raise NeverAllowed("Only http and https addresses can be opened.")
    return await classify_host(host, port or _PORTS[parts.scheme.lower()], allowed)


def with_scheme(url: str) -> str:
    """``localhost:3000`` and ``example.test/login`` are what people type."""
    url = url.strip()
    if "://" in url:
        return url
    host = url.split("/")[0]
    return f"http://{url}" if host.split(":")[0] == "localhost" or ":" in host else f"https://{url}"
