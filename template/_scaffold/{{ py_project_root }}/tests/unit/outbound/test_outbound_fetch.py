"""`safe_get` against the recording backend: the hostile set, approval, and error text.

No socket is opened except in test_outbound_pin.py (loopback). Resolver, clock and
backend are fakes; nothing reaches the network.
"""

from __future__ import annotations

import logging
import socket

import httpcore
import httpx
import pytest

from core.outbound import fetch as fetch_mod
from core.outbound.approval import ApprovalRequired
from core.outbound.fetch import FetchError, SourceHTTPError, default_resolver, safe_get
from core.outbound.policy import BlockedAddress, BlockedPath, FetchPolicy
from core.outbound.testing import HOST, PUBLIC, FakeApproval, Resolver, http_response

BEARER = "Bearer s3cr3t-token"
AUTH = {"Authorization": BEARER}


def get(url, policy, approval, resolver, **kw):
    return safe_get(url, policy, approval=approval, source_id="s", resolver=resolver, **kw)


def seq(*replies):
    it = iter(replies)
    return lambda host, req: next(it)


def redirect(location):
    return http_response(302, headers={"Location": location})


def test_connect_uses_first_checked_ip(policy, approval, backend_for):
    resolver = Resolver({HOST: [[PUBLIC, "93.184.216.35"], ["10.0.0.9"]]})
    backend = backend_for()
    get(f"https://{HOST}/v1", policy, approval, resolver)
    assert resolver.calls == [HOST]  # one resolution for the one hop
    assert backend.connects == [PUBLIC]


def test_rebinding_second_answer_is_never_used(policy, approval, backend_for):
    resolver = Resolver({HOST: [[PUBLIC], ["10.0.0.9"]]})
    backend = backend_for()
    get(f"https://{HOST}/v1", policy, approval, resolver)
    assert backend.connects == [PUBLIC] and len(resolver.calls) == 1


# ---- approval -------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["denied", "expired", "raises"])
def test_safe_get_without_approval_never_connects(policy, backend_for, mode):
    approval = FakeApproval(default=mode, raises=mode == "raises")
    resolver, backend = Resolver(), backend_for()
    with pytest.raises(ApprovalRequired):
        get(f"https://{HOST}/v1", policy, approval, resolver)
    assert backend.connects == [] and resolver.calls == []  # asked before any DNS lookup


def test_redirect_to_unapproved_allowlisted_host_never_connects(backend_for):
    b = "b.example.com"
    policy = FetchPolicy(allowed_hosts=(HOST, b))
    approval = FakeApproval({("alice", "s", HOST, "/"): "approved"})
    backend = backend_for(seq(redirect(f"https://{b}/x")))
    with pytest.raises(ApprovalRequired):
        get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert backend.connects == [PUBLIC]  # the first hop only
    assert approval.calls[-1][1] == b


def test_requester_binding(policy, backend_for):
    records = {("alice", "s", HOST, "/v1"): "approved"}
    backend = backend_for()
    a = FakeApproval(records, requester="alice")
    b = FakeApproval(records, requester="bob")
    get(f"https://{HOST}/v1/x", policy, a, Resolver())
    assert backend.connects == [PUBLIC]
    with pytest.raises(ApprovalRequired):
        get(f"https://{HOST}/v1/x", policy, b, Resolver())
    assert backend.connects == [PUBLIC]
    # a record for another source or host is not this one
    other_source = FakeApproval({("alice", "t", HOST, "/v1"): "approved"})
    with pytest.raises(ApprovalRequired):
        get(f"https://{HOST}/v1", policy, other_source, Resolver())
    # the host the verdict sees is the normalised one
    FakeApproval(records).verdict("s", HOST, "/v1")
    get(f"https://{HOST.upper()}./v1", policy, a, Resolver())
    assert a.calls[-1][1] == HOST


def test_approval_scope_includes_path_prefix(policy, backend_for):
    approval = FakeApproval({("alice", "s", HOST, "/v1/events"): "approved"})
    backend = backend_for()
    for path in ("/v1/events", "/v1/events/9"):
        get(f"https://{HOST}{path}", policy, approval, Resolver())
    n = len(backend.connects)
    for path in ("/v1/eventsx", "/v1/admin", "/v1/events/../admin"):
        with pytest.raises(ApprovalRequired):
            get(f"https://{HOST}{path}", policy, approval, Resolver())
    assert len(backend.connects) == n
    assert approval.calls[-1][2] == "/v1/admin"  # dot segments resolved before the verdict
    # a cursor with / or @ stays in the query
    get(f"https://{HOST}/v1/events?cursor=a/b@evil.test", policy, approval, Resolver())
    assert approval.calls[-1][1:] == (HOST, "/v1/events")


# ---- address and URL cases --------------------------------------------------------------


def test_empty_dns_answer_no_connect(policy, approval, backend_for):
    resolver = Resolver({HOST: [[]]})
    backend = backend_for()
    with pytest.raises(BlockedAddress):
        get(f"https://{HOST}/v1", policy, approval, resolver)
    assert backend.connects == [] and resolver.calls == [HOST]


def test_name_resolving_to_private_never_connects(policy, approval, backend_for):
    backend = backend_for()
    for answer in (["10.0.0.1"], [PUBLIC, "169.254.169.254"], ["::ffff:10.0.0.1"]):
        with pytest.raises(BlockedAddress):
            get(f"https://{HOST}/v1", policy, approval, Resolver({HOST: [answer]}))
    assert backend.connects == []


def test_ipv6_first_answer_connects_bracketed(policy, approval, backend_for):
    v6 = "2606:2800:220:1:248:1893:25c8:1946"
    backend = backend_for()
    get(f"https://{HOST}/v1", policy, approval, Resolver({HOST: [[v6, PUBLIC]]}))
    assert backend.connects == [v6]
    assert f"[{v6}]" == fetch_mod._pinned_url(v6, 443, b"/").split("//")[1].rsplit(":", 1)[0]


def test_resolver_tuples_mapped_to_ip_strings(policy, approval, backend_for, monkeypatch):
    v6 = "2606:2800:220:1:248:1893:25c8:1946"
    tuples = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (v6, 443, 0, 0)),
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (v6 + "%en0", 443, 0, 3)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (PUBLIC, 443)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: tuples)
    assert default_resolver(HOST, 443) == [PUBLIC, v6]
    backend = backend_for()
    safe_get(f"https://{HOST}/v1", policy, approval=approval, source_id="s")
    assert backend.connects[0] in [PUBLIC, v6]


def test_redirect_cross_host_drops_auth(backend_for):
    b = "b.example.com"
    policy = FetchPolicy(allowed_hosts=(HOST, b))
    backend = backend_for(seq(redirect(f"https://{b}/x"), http_response(200, b"ok")))
    get(f"https://{HOST}/v1", policy, FakeApproval(), Resolver(), auth_headers=AUTH)
    assert "s3cr3t" in backend.requests[0]
    assert "authorization" not in backend.requests[1].lower()
    assert "cookie" not in backend.requests[1].lower()


def test_redirect_same_host_keeps_auth(policy, approval, backend_for):
    backend = backend_for(seq(redirect("/v1/next"), http_response(200)))
    get(f"https://{HOST}/v1", policy, approval, Resolver(), auth_headers=AUTH)
    assert "s3cr3t" in backend.requests[1]


@pytest.mark.parametrize(
    "location",
    [
        "https://10.0.0.1/x",
        "https://evil.test/x",
        "http://api.example.com/x",
        "//evil.test/x",
        "https://api.example.com@evil.test/",
        "/\\evil.test",
        "\\\\evil.test",
        "/v1/%2e%2e/admin",
        "/v1%2fadmin",
    ],
)
def test_hostile_redirects_never_connect_a_second_time(policy, approval, backend_for, location):
    backend = backend_for(seq(redirect(location)))
    with pytest.raises(BlockedAddress):
        get(f"https://{HOST}/v1/", policy, approval, Resolver())
    assert len(backend.connects) == 1


def test_redirect_to_a_name_that_now_resolves_private(policy, approval, backend_for):
    backend = backend_for(seq(redirect("/v1/next")))
    resolver = Resolver({HOST: [[PUBLIC], ["10.0.0.1"]]})
    with pytest.raises(BlockedAddress):
        get(f"https://{HOST}/v1", policy, approval, resolver)
    assert len(backend.connects) == 1 and len(resolver.calls) == 2


def test_hop_limit(approval, backend_for):
    policy = FetchPolicy(allowed_hosts=(HOST,), max_hops=2)
    backend = backend_for(lambda h, r: redirect("/again"))
    with pytest.raises(FetchError) as e:
        get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert e.value.kind == "redirect" and len(backend.connects) == 3


def test_relative_and_dotdot_location_resolved_by_httpx(policy, approval, backend_for):
    backend = backend_for(seq(redirect("../admin"), http_response(200)))
    get(f"https://{HOST}/v1/events/", policy, approval, Resolver())
    assert "GET /v1/admin " in backend.requests[1]
    assert approval.calls[-1][2] == "/v1/admin"


# ---- size, time, status -----------------------------------------------------------------


def test_oversize_declared_and_streamed(approval, backend_for):
    policy = FetchPolicy(allowed_hosts=(HOST,), max_bytes=10)
    backend_for(lambda h, r: http_response(200, b"x" * 50))
    with pytest.raises(FetchError) as e:
        get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert e.value.kind == "size"
    backend_for(lambda h, r: http_response(200, b"x" * 50, length=False))
    with pytest.raises(FetchError) as e:
        get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert e.value.kind == "size"


def test_within_the_cap_is_returned_whole(approval, backend_for):
    policy = FetchPolicy(allowed_hosts=(HOST,), max_bytes=50)
    backend_for(lambda h, r: http_response(200, b"x" * 50, {"X-A": "b"}))
    got = get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert got.body == b"x" * 50 and got.headers["x-a"] == "b"


def test_timeout_surfaces(policy, approval, backend_for):
    backend_for(lambda h, r: httpcore.ReadTimeout("slow"))
    with pytest.raises(FetchError) as e:
        get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert e.value.kind == "timeout"


@pytest.mark.parametrize("status", [400, 401, 404, 429, 500, 503])
def test_error_statuses_surface_as_source_http_error(policy, approval, backend_for, status):
    backend_for(lambda h, r: http_response(status, headers={"Retry-After": "7"}))
    with pytest.raises(SourceHTTPError) as e:
        get(f"https://{HOST}/v1?token=secret", policy, approval, Resolver())
    assert e.value.status == status and e.value.host == HOST and e.value.retry_after == 7.0
    assert not isinstance(e.value, httpx.HTTPStatusError)
    assert "secret" not in str(e.value) and "?" not in str(e.value)


# ---- differential: one parse feeds every consumer -----------------------------------------

IDNA = "bücher.example"
IDNA_A = "xn--bcher-kva.example"


@pytest.mark.parametrize(
    "url",
    [
        "https://api\uff0eexample.com/v1/events",
        "https://API.Example.COM./v1/events",
        f"https://{IDNA}/v1/events",
        f"https://{IDNA_A}/v1/events",
    ],
)
def test_url_parse_differential(approval, backend_for, url):
    policy = FetchPolicy(allowed_hosts=(HOST, IDNA_A))
    resolver, backend = Resolver(), backend_for()
    get(url, policy, approval, resolver)
    expected = httpx.URL(url).raw_host.decode().lower().rstrip(".")
    host_header = backend.requests[0].split("Host: ")[-1].split("\r\n")[0]
    seen = {approval.calls[0][1], resolver.calls[0], backend.sni[0], host_header.lower()}
    assert seen == {expected}


@pytest.mark.parametrize(
    "url",
    [
        "https://api.example.com\\@evil.test/",
        "https://evil.test%2F@api.example.com/",
        "https://api.example.com@evil.test/",
    ],
)
def test_hostile_first_urls_refused_before_verdict_or_resolve(policy, approval, backend_for, url):
    resolver, backend = Resolver(), backend_for()
    with pytest.raises(BlockedAddress):
        get(url, policy, approval, resolver)
    assert approval.calls == [] and resolver.calls == [] and backend.connects == []


@pytest.mark.parametrize("location", ["https://api\uff0eexample.com/x", "../admin", "/v1/other"])
def test_redirect_location_host_is_the_one_httpx_join_produced(
    policy, approval, backend_for, location
):
    resolver, backend = Resolver(), backend_for(seq(redirect(location), http_response(200)))
    get(f"https://{HOST}/v1/events/", policy, approval, resolver)
    joined = httpx.URL(f"https://{HOST}/v1/events/").join(location)
    assert {approval.calls[1][1], resolver.calls[1], backend.sni[1]} == {joined.raw_host.decode()}


# ---- encoded path segments --------------------------------------------------------------

ENCODED = [
    "/v1/events/%2e%2e/admin",
    "/v1/events/%2E%2E/admin",
    "/v1/events/.%2e/admin",
    "/v1/events/%2e./admin",
    "/v1/events%2fadmin",
    "/v1/events%2Fadmin",
    "/v1/events/%5cadmin",
    "/v1/events%5Cadmin",
    "/v1/events\\admin",
]


@pytest.mark.parametrize("path", ENCODED)
def test_encoded_path_segments_refused(policy, backend_for, path):
    approval = FakeApproval({("alice", "s", HOST, "/v1/events"): "approved"})
    resolver, backend = Resolver(), backend_for()
    with pytest.raises(BlockedPath):
        get(f"https://{HOST}{path}", policy, approval, resolver)
    assert approval.calls == [] and resolver.calls == [] and backend.connects == []
    # the same strings as a redirect target, after one good hop
    approval2, resolver2 = (
        FakeApproval({("alice", "s", HOST, "/v1/events"): "approved"}),
        Resolver(),
    )
    backend2 = backend_for(seq(redirect(path)))
    with pytest.raises(BlockedPath):
        get(f"https://{HOST}/v1/events", policy, approval2, resolver2)
    assert len(backend2.connects) == 1 and len(approval2.calls) == 1


def test_clean_path_is_approved_and_connects(policy, backend_for):
    approval = FakeApproval({("alice", "s", HOST, "/v1/events"): "approved"})
    backend = backend_for()
    get(f"https://{HOST}/v1/events/9", policy, approval, Resolver())
    assert backend.connects == [PUBLIC]


# ---- errors carry no credentials ----------------------------------------------------------

LEAK = f"{BEARER} https://{HOST}/v1?token=secret"


def _walk(exc):
    seen, stack = set(), [exc]
    while stack:
        e = stack.pop()
        if e is None or id(e) in seen:
            continue
        seen.add(id(e))
        yield e
        stack += [e.__cause__, e.__context__]


def _no_leak(exc, caplog):
    text = " ".join([caplog.text] + [f"{e!s} {e!r}" for e in _walk(exc)])
    assert "s3cr3t" not in text and "secret" not in text and "token=" not in text
    for e in _walk(exc):
        assert not isinstance(
            e, (httpx.HTTPError, httpcore.ConnectError, httpcore.TimeoutException)
        )


@pytest.mark.parametrize("path", ["status", "redirect_status", "timeout", "connect", "size"])
def test_errors_carry_no_credentials(path, policy, approval, backend_for, caplog):
    caplog.set_level(logging.DEBUG)
    kw = {}
    if path == "status":
        handler = lambda h, r: http_response(500, headers={"X": "y"})  # noqa: E731
    elif path == "redirect_status":
        handler = seq(redirect("/v1?token=secret"), http_response(503))
    elif path == "timeout":
        handler = lambda h, r: httpcore.ReadTimeout(LEAK)  # noqa: E731
    elif path == "size":
        policy = FetchPolicy(allowed_hosts=(HOST,), max_bytes=3)
        handler = lambda h, r: http_response(200, b"too long")  # noqa: E731
    else:
        handler = None
        kw["connect_error"] = OSError(LEAK)
    backend_for(handler, **kw)
    with pytest.raises((SourceHTTPError, FetchError)) as e:
        get(f"https://{HOST}/v1?token=secret", policy, approval, Resolver(), auth_headers=AUTH)
    _no_leak(e.value, caplog)
    if path in {"status", "redirect_status"}:
        assert type(e.value) is SourceHTTPError


def test_error_chain_has_no_backend_text(policy, approval, backend_for):
    backend_for(lambda h, r: RuntimeError(LEAK))
    with pytest.raises(FetchError) as e:
        get(f"https://{HOST}/v1?token=secret", policy, approval, Resolver(), auth_headers=AUTH)
    assert e.value.__cause__ is None and e.value.__context__ is None
    assert [x for x in _walk(e.value) if x is not e.value] == []


def test_no_proxy_and_no_follow_by_httpx_defaults(policy, approval, backend_for, monkeypatch):
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    backend = backend_for()
    get(f"https://{HOST}/v1", policy, approval, Resolver())
    assert backend.connects == [PUBLIC]
