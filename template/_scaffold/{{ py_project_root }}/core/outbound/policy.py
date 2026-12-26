"""The outbound rules that need no network: what a URL may name, what an address may be.

`app-boundaries.md` section 4 (rules 1, 3, 4, 7) and section 5.1 (the allow-list). Every
function here is pure, so each hostile case runs offline.

Fail closed (contract 6): an empty allow-list refuses every host, an empty DNS answer
refuses, a URL that does not parse refuses. Nothing here widens access when a setting is
missing.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Sequence
from dataclasses import dataclass

import httpx


class BlockedAddress(Exception):  # noqa: N818
    """A URL or address the policy refuses. Messages carry no URL, query or credential."""


class BlockedPath(BlockedAddress):
    """A request path that could be read two ways (encoded dot segment, slash, backslash)."""


@dataclass(frozen=True)
class FetchPolicy:
    """Settings for one outbound reader. The defaults are guesses, not measurements."""

    allowed_hosts: tuple[str, ...] = ()
    https_only: bool = True
    allow_private: bool = False
    timeout_s: float = 10.0
    max_bytes: int = 5 * 1024 * 1024
    max_hops: int = 3

    def __post_init__(self) -> None:
        if self.timeout_s <= 0 or self.max_bytes <= 0 or self.max_hops < 0:
            raise ValueError("FetchPolicy needs timeout_s > 0, max_bytes > 0, max_hops >= 0")
        if not isinstance(self.allowed_hosts, tuple):
            raise ValueError("allowed_hosts must be a tuple of exact host names")


def normalise_host(host: str) -> str:
    """Lower-case and strip one trailing dot: the one form every later check sees."""
    host = host.lower()
    return host[:-1] if host.endswith(".") else host


def url_host(url: httpx.URL) -> str:
    """The normalised ASCII (IDNA) host of a parsed URL: what every consumer is given."""
    return normalise_host(url.raw_host.decode("ascii"))


_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_NAT64_LOCAL = ipaddress.ip_network("64:ff9b:1::/48")
_SIX_TO_FOUR = ipaddress.ip_network("2002::/16")


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip in _NAT64:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip in _SIX_TO_FOUR:
        return ipaddress.IPv4Address((int(ip) >> 80) & 0xFFFFFFFF)
    return None


def check_addresses(addrs: Sequence[str], policy: FetchPolicy) -> None:
    """Refuse unless every address is global. One bad address blocks the whole answer.

    An empty answer raises: it must never pass vacuously (a later `addrs[0]` would then
    fail, or the name would be resolved a second time).
    """
    if not addrs:
        raise BlockedAddress("empty address answer")
    for raw in addrs:
        try:
            ip = ipaddress.ip_address(raw)
        except ValueError:
            raise BlockedAddress("unparseable address") from None
        if policy.allow_private:
            continue
        if isinstance(ip, ipaddress.IPv6Address):
            if ip in _NAT64_LOCAL:
                raise BlockedAddress("local-use NAT64 address")
            embedded = _embedded_v4(ip)
            if embedded is not None:
                ip = embedded
        if not ip.is_global or ip.is_multicast:
            raise BlockedAddress("non-global address")


def check_url(url: httpx.URL | str, policy: FetchPolicy) -> httpx.URL:
    """Parse once; refuse userinfo, a wrong scheme or a host that is not on the list.

    The allow-list is matched on the parsed, normalised host, exact match, never a
    suffix or a substring. The returned `httpx.URL` is the only parse of this URL: its
    host, path and scheme feed the allow-list, the verdict, `Host` and SNI.
    """
    try:
        parsed = httpx.URL(url) if isinstance(url, str) else url
    except (httpx.InvalidURL, ValueError):
        raise BlockedAddress("unparseable url") from None
    if parsed.userinfo:
        raise BlockedAddress("userinfo in url")
    if parsed.scheme != "https" and (policy.https_only or parsed.scheme != "http"):
        raise BlockedAddress("scheme not allowed")
    host = url_host(parsed)
    if not host:
        raise BlockedAddress("no host")
    if host not in {normalise_host(h) for h in policy.allowed_hosts}:
        raise BlockedAddress("host not on the allow-list")
    return parsed


_ENCODED = re.compile(r"%2e|%2f|%5c", re.IGNORECASE)


def check_raw_path(url: httpx.URL) -> None:
    """Refuse a path that could be read two ways, by its raw bytes.

    `httpx.URL.path` is percent-decoded, so `/v1/events/%2e%2e/admin` reads as
    `/v1/events/../admin` while the wire carries the encoded form and a server may
    resolve it to `/v1/admin`. Refusing by raw string does not depend on how any parser
    normalises. The query is not part of the path.
    """
    raw = url.raw_path.decode("ascii", "replace").split("?", 1)[0]
    if _ENCODED.search(raw) or "\\" in raw:
        raise BlockedPath("encoded dot segment, slash or backslash in path")


def resolved_path(url: httpx.URL) -> str:
    """The decoded path with dot segments resolved: what the approval verdict sees."""
    out: list[str] = []
    for seg in url.path.split("/")[1:]:
        if seg == "..":
            if out:
                out.pop()
        elif seg != ".":
            out.append(seg)
    return "/" + "/".join(out)
