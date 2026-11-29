"""Which URLs the crawler may fetch (protection against server-side request forgery, SSRF).

The Scout opens URLs that users type, and the pages it opens request more URLs (images, scripts,
redirects). Without limits it could be pointed at localhost, the private network or a cloud metadata
endpoint. Every request the crawler makes goes through ``UrlPolicy.check``:

- http and https only, standard ports only, no credentials in the URL;
- the hostname is resolved, and every address it resolves to must be public: loopback, private,
  link-local (including 169.254.169.254 metadata), carrier-grade NAT, multicast, reserved and
  unspecified ranges are refused, in IPv4, IPv6 and IPv4-mapped IPv6 forms;
- numeric tricks such as http://2130706433/ or http://0x7f.1/ resolve to 127.0.0.1 and are refused.

Application checks can't fully stop DNS rebinding (the browser resolves the name again). The
browser container's network rules are the second layer; see the blueprint's security section.

For local development, ``allow_hosts`` can name exact ``host:port`` pairs that may be private, such
as the demo store. It is empty unless ``OPENFRAME_CRAWL_ALLOW_HOSTS`` sets it.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from dataclasses import dataclass, field
from urllib.parse import urlsplit

ALLOWED_SCHEMES = {"http": 80, "https": 443}

#: Ranges the standard library doesn't classify as private but that are not public either.
EXTRA_BLOCKED = [
    ipaddress.ip_network("100.64.0.0/10"),  # carrier-grade NAT
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("198.18.0.0/15"),  # benchmarking
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64: can embed private IPv4
]


class UrlBlocked(Exception):
    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"{reason}: {url}")
        self.url = url
        self.reason = reason


def address_is_public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%", 1)[0])  # strip an IPv6 zone index
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            return address_is_public(str(ip.ipv4_mapped))
        if ip.sixtofour is not None and not address_is_public(str(ip.sixtofour)):
            return False
        if ip.teredo is not None:
            return False
    if (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False
    return not any(ip in net for net in EXTRA_BLOCKED if net.version == ip.version)


def whatwg_ipv4(host: str) -> str | None:
    """Parses a host the way browsers do (WHATWG URL standard, IPv4 parser), so numeric forms such as
    2130706433, 0x7f.1 or 127.1 are read as 127.0.0.1 on every platform. Returns None for names."""
    parts = host.split(".")
    if parts and parts[-1] == "":
        parts = parts[:-1]
    if not parts or len(parts) > 4:
        return None
    numbers: list[int] = []
    for part in parts:
        if not part:
            return None
        try:
            if part[:2].lower() == "0x":
                n = int(part[2:] or "0", 16)
            elif len(part) > 1 and part[0] == "0":
                n = int(part[1:], 8)
            else:
                n = int(part, 10)
        except ValueError:
            return None
        numbers.append(n)
    if any(n > 255 for n in numbers[:-1]) or numbers[-1] >= 256 ** (5 - len(numbers)):
        return None
    value = numbers[-1]
    for i, n in enumerate(numbers[:-1]):
        value += n * 256 ** (3 - i)
    return str(ipaddress.IPv4Address(value))


def _allow_hosts_from_env() -> frozenset[str]:
    raw = os.environ.get("OPENFRAME_CRAWL_ALLOW_HOSTS", "")
    return frozenset(h.strip().lower() for h in raw.split(",") if h.strip())


@dataclass
class UrlPolicy:
    #: Exact "host:port" pairs that may resolve to private addresses (development only).
    allow_hosts: frozenset[str] = field(default_factory=_allow_hosts_from_env)
    resolve_timeout: float = 3.0
    _cache: dict[tuple[str, int], tuple[str, ...]] = field(default_factory=dict, repr=False)

    def _parse(self, url: str) -> tuple[str, int]:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        if scheme not in ALLOWED_SCHEMES:
            raise UrlBlocked(url, f"scheme {scheme or '(none)'} is not allowed")
        if parts.username is not None or parts.password is not None:
            raise UrlBlocked(url, "credentials in URLs are not allowed")
        try:
            host = parts.hostname
            port = parts.port or ALLOWED_SCHEMES[scheme]
        except ValueError:
            raise UrlBlocked(url, "invalid host or port") from None
        if not host:
            raise UrlBlocked(url, "no host")
        allowed_local = f"{host}:{port}" in self.allow_hosts
        if port != ALLOWED_SCHEMES[scheme] and not allowed_local:
            raise UrlBlocked(url, f"port {port} is not allowed")
        return host.lower(), port

    async def check(self, url: str) -> None:
        """Raises UrlBlocked unless every address the URL's host resolves to is public."""
        host, port = self._parse(url)
        if f"{host}:{port}" in self.allow_hosts:
            return
        literal = whatwg_ipv4(host)
        if literal is None:
            try:
                literal = str(ipaddress.ip_address(host.strip("[]")))
            except ValueError:
                literal = None
        if literal is not None:
            if not address_is_public(literal):
                raise UrlBlocked(url, f"{host} is a non-public address ({literal})")
            return
        key = (host, port)
        addresses = self._cache.get(key)
        if addresses is None:
            loop = asyncio.get_running_loop()
            try:
                infos = await asyncio.wait_for(
                    loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), timeout=self.resolve_timeout
                )
            except (TimeoutError, socket.gaierror, UnicodeError):
                raise UrlBlocked(url, "host does not resolve") from None
            addresses = tuple(sorted({str(info[4][0]) for info in infos}))
            self._cache[key] = addresses
        if not addresses:
            raise UrlBlocked(url, "host does not resolve")
        for address in addresses:
            if not address_is_public(address):
                raise UrlBlocked(url, f"{host} resolves to a non-public address ({address})")
