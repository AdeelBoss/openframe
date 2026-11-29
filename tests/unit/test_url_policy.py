import asyncio

import pytest

from openframe.security.urls import UrlBlocked, UrlPolicy, address_is_public

BLOCKED_ADDRESSES = [
    "127.0.0.1",
    "127.10.0.1",
    "10.0.0.1",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",  # cloud metadata
    "100.64.0.1",  # carrier-grade NAT
    "0.0.0.0",
    "224.0.0.1",
    "255.255.255.255",
    "198.18.0.1",
    "::1",
    "::",
    "fc00::1",
    "fd00:ec2::254",  # AWS IPv6 metadata
    "fe80::1",
    "ff02::1",
    "::ffff:127.0.0.1",  # IPv4-mapped loopback
    "::ffff:169.254.169.254",
    "2002:7f00:1::",  # 6to4 wrapping 127.0.0.1
    "64:ff9b::a00:1",  # NAT64 wrapping 10.0.0.1
]


@pytest.mark.parametrize("address", BLOCKED_ADDRESSES)
def test_non_public_addresses_are_refused(address: str) -> None:
    assert not address_is_public(address)


@pytest.mark.parametrize("address", ["93.184.215.14", "1.1.1.1", "2606:4700:4700::1111"])
def test_public_addresses_are_allowed(address: str) -> None:
    assert address_is_public(address)


def check(url: str, policy: UrlPolicy | None = None) -> None:
    asyncio.run((policy or UrlPolicy(allow_hosts=frozenset())).check(url))


@pytest.mark.parametrize(
    ("url", "reason"),
    [
        ("file:///etc/passwd", "scheme file"),
        ("ftp://example.com/", "scheme ftp"),
        ("javascript:alert(1)", "scheme javascript"),
        ("data:text/html,hi", "scheme data"),
        ("gopher://127.0.0.1:6379/_FLUSHALL", "scheme gopher"),
        ("http://user:pass@example.com/", "credentials"),
        ("http://example.com:6379/", "port 6379"),
        ("https://example.com:8443/", "port 8443"),
        ("http://localhost/", "non-public"),
        ("http://127.0.0.1/", "non-public"),
        ("http://[::1]/", "non-public"),
        ("http://169.254.169.254/latest/meta-data/", "non-public"),
        ("http://2130706433/", "non-public"),  # decimal 127.0.0.1
        ("http://0x7f.1/", "non-public"),  # hex shorthand
        ("http://127.1/", "non-public"),  # short form
        ("http://[::ffff:7f00:1]/", "non-public"),
        ("http://does-not-exist.invalid/", "does not resolve"),
    ],
)
def test_blocks_dangerous_urls(url: str, reason: str) -> None:
    with pytest.raises(UrlBlocked, match=reason):
        check(url)


def test_allow_hosts_admits_exactly_the_named_local_host_and_port() -> None:
    policy = UrlPolicy(allow_hosts=frozenset({"127.0.0.1:4000"}))
    check("http://127.0.0.1:4000/demo/", policy)
    with pytest.raises(UrlBlocked):
        check("http://127.0.0.1:4001/", policy)
    with pytest.raises(UrlBlocked):
        check("http://127.0.0.1/", policy)


@pytest.mark.parametrize(
    ("host", "address"),
    [
        ("2130706433", "127.0.0.1"),
        ("0x7f.1", "127.0.0.1"),
        ("127.1", "127.0.0.1"),
        ("0177.0.0.1", "127.0.0.1"),
        ("10.1", "10.0.0.1"),
        ("example.com", None),
        ("1.2.3.4.5", None),
        ("256.1.1.1", None),
    ],
)
def test_reads_numeric_hosts_like_a_browser(host: str, address: str | None) -> None:
    from openframe.security.urls import whatwg_ipv4

    assert whatwg_ipv4(host) == address
