"""`safe_get`: one guarded GET, by hand, hop by hop (`app-boundaries.md` sections 4 and 5.1).

Per hop, in this order: parse once (`httpx.URL`), refuse userinfo and a wrong scheme,
normalise the host, test the allow-list, refuse encoded path segments, ask the stored
approval (before any DNS lookup), resolve once, check every address, dial the first
checked address with the name kept for `Host` and SNI, read at most `max_bytes`. A
redirect is followed by hand (`httpx.URL.join`, the same parser) up to `max_hops`, and
each hop repeats all of the above. Env proxies are ignored (`trust_env=False`).

What this guards: reads made through `safe_get`. It does not stop in-process code that
imports `httpx` directly; see README.md.

Errors carry host, status and hop number only: never the URL, query, `Location` or a
credential, and no httpx or backend exception stays on `__cause__` or `__context__`.
"""

from __future__ import annotations

import logging
import socket
import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

import httpcore
import httpx

from .approval import ApprovalRequired, ReadApproval
from .policy import (
    BlockedAddress,
    FetchPolicy,
    check_addresses,
    check_raw_path,
    check_url,
    resolved_path,
    url_host,
)
from .transport import _PinnedTransport

Resolver = Callable[[str, int], list[str]]

# Test seams, module-private: not parameters, not exported, set by no non-test code.
_network_backend_factory: Callable[[], httpcore.NetworkBackend] = httpcore.SyncBackend
_ssl_context_factory: Callable[[], ssl.SSLContext] = ssl.create_default_context


class _DropRequestLine(logging.Filter):
    """httpx logs `HTTP Request: GET <url with query>` at INFO; the query can hold a cursor
    or a token, so that one record is dropped. Other httpx and httpcore records stay."""

    def filter(self, record: logging.LogRecord) -> bool:
        return not str(record.msg).startswith("HTTP Request:")


_request_line_filter = _DropRequestLine()
if _request_line_filter not in logging.getLogger("httpx").filters:
    logging.getLogger("httpx").addFilter(_request_line_filter)

# httpcore's DEBUG trace logs response headers (so `Location` with its query) and the text
# of any exception the network backend raised. Importing this module raises that logger to
# WARNING; set it back to DEBUG after import if you accept that.
if logging.getLogger("httpcore").level in (logging.NOTSET, logging.DEBUG, logging.INFO):
    logging.getLogger("httpcore").setLevel(logging.WARNING)

_REDIRECTS = frozenset({301, 302, 303, 307, 308})


class SourceHTTPError(Exception):
    """A 4xx or 5xx reply. Holds status and host only, never a URL, query or Location."""

    def __init__(self, status: int, host: str, retry_after: float | None = None) -> None:
        super().__init__(f"HTTP {status} from {host}")
        self.status = status
        self.host = host
        self.retry_after = retry_after


class FetchError(Exception):
    """A transport failure: kind is one of timeout, connect, size, redirect."""

    def __init__(self, kind: str, host: str, hop: int) -> None:
        super().__init__(f"{kind} failure for {host} at hop {hop}")
        self.kind = kind
        self.host = host
        self.hop = hop


@dataclass(frozen=True)
class Fetched:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    body: bytes = b""


def default_resolver(host: str, port: int) -> list[str]:
    """`getaddrinfo` mapped to plain IP strings (scope id stripped), order kept."""
    seen: list[str] = []
    for *_, sockaddr in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
        ip = str(sockaddr[0]).split("%", 1)[0]
        if ip not in seen:
            seen.append(ip)
    return seen


def _retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after", "")
    try:
        value = float(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _pinned_url(ip: str, port: int, raw_path: bytes) -> str:
    literal = f"[{ip}]" if ":" in ip else ip
    return f"https://{literal}:{port}{raw_path.decode('ascii')}"


def _fetch_once(
    pinned_url: str,
    headers: dict[str, str],
    sni: str,
    policy: FetchPolicy,
) -> tuple[int, httpx.Headers, bytes, str | None]:
    """One request on a fresh transport and pool. Returns the failure kind, never raises it."""
    kind: str | None = None
    status, resp_headers, body = 0, httpx.Headers(), b""
    try:
        transport = _PinnedTransport(
            backend=_network_backend_factory(), ssl_context=_ssl_context_factory()
        )
        with (
            httpx.Client(
                transport=transport,
                trust_env=False,
                follow_redirects=False,
                timeout=policy.timeout_s,
            ) as client,
            client.stream(
                "GET", pinned_url, headers=headers, extensions={"sni_hostname": sni}
            ) as resp,
        ):
            status, resp_headers = resp.status_code, resp.headers
            declared = resp_headers.get("content-length", "")
            if declared.isdigit() and int(declared) > policy.max_bytes:
                kind = "size"
            else:
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_raw():
                    total += len(chunk)
                    if total > policy.max_bytes:
                        kind = "size"
                        break
                    chunks.append(chunk)
                body = b"".join(chunks)
    except (httpx.TimeoutException, httpcore.TimeoutException):
        kind = "timeout"
    except Exception:
        kind = "connect"
    return status, resp_headers, body, kind


def safe_get(
    url: str,
    policy: FetchPolicy,
    *,
    approval: ReadApproval,
    source_id: str,
    resolver: Resolver | None = None,
    auth_headers: Mapping[str, str] | None = None,
) -> Fetched:
    resolve = resolver or default_resolver
    current = check_url(url, policy)
    origin = url_host(current)
    for hop in range(policy.max_hops + 1):
        host = url_host(current)
        check_raw_path(current)

        # The approval comes before any DNS lookup. A check that cannot run refuses.
        verdict = None
        try:
            verdict = approval.verdict(source_id, host, resolved_path(current))
        except Exception:
            verdict = None
        if verdict != "approved":
            raise ApprovalRequired(f"read of {host} not approved (hop {hop})")

        port = current.port or 443
        addrs: list[str] = []
        try:
            addrs = resolve(host, port)
        except Exception:
            addrs = []
            failed = True
        else:
            failed = False
        if failed:
            raise FetchError("connect", host, hop)
        check_addresses(addrs, policy)
        ip = addrs[0]

        headers = {
            "Host": host if port == 443 else f"{host}:{port}",
            "Accept-Encoding": "identity",
        }
        if host == origin and auth_headers:
            headers.update(auth_headers)

        status, resp_headers, body, kind = _fetch_once(
            _pinned_url(ip, port, current.raw_path), headers, host, policy
        )
        if kind is not None:
            raise FetchError(kind, host, hop) from None

        if status in _REDIRECTS:
            location = resp_headers.get("location")
            if not location:
                raise FetchError("redirect", host, hop)
            if hop == policy.max_hops:
                raise FetchError("redirect", host, hop)
            try:
                nxt = current.join(location)
            except (httpx.InvalidURL, ValueError):
                nxt = None
            if nxt is None:
                raise BlockedAddress("unparseable redirect target")
            current = check_url(nxt, policy)
            continue
        if status >= 400:
            raise SourceHTTPError(status, host, _retry_after(resp_headers))
        return Fetched(status, {k.lower(): v for k, v in resp_headers.items()}, body)
    raise FetchError("redirect", origin, policy.max_hops)
