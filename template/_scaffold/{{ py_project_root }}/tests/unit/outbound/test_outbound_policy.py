"""Pure decisions: addresses, hosts, URLs, raw paths. No network, no transport."""

from __future__ import annotations

import httpx
import pytest

from core.outbound.approval import path_in_prefix
from core.outbound.policy import (
    BlockedAddress,
    BlockedPath,
    FetchPolicy,
    check_addresses,
    check_raw_path,
    check_url,
    resolved_path,
)

P = FetchPolicy(allowed_hosts=("api.example.com",))


@pytest.mark.parametrize(
    "addr",
    [
        "10.0.0.1",
        "127.0.0.1",
        "169.254.169.254",
        "192.168.1.1",
        "100.64.0.1",
        "224.0.0.1",
        "::1",
        "fe80::1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
    ],
)
def test_non_global_addresses_blocked(addr):
    with pytest.raises(BlockedAddress):
        check_addresses([addr], P)


def test_public_addresses_pass_and_ipv6_public_passes():
    check_addresses(["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"], P)


def test_mixed_public_and_private_answer_blocks_all():
    with pytest.raises(BlockedAddress):
        check_addresses(["93.184.216.34", "10.0.0.1"], P)


def test_empty_dns_answer_blocked():
    with pytest.raises(BlockedAddress):
        check_addresses([], P)


def test_unparseable_address_blocked():
    with pytest.raises(BlockedAddress):
        check_addresses(["not-an-ip"], P)


@pytest.mark.parametrize(
    "addr", ["64:ff9b::a00:1", "64:ff9b::7f00:1", "64:ff9b:1::a00:1", "2002:0a00:0001::1"]
)
def test_nat64_embedded_private_blocked(addr):
    with pytest.raises(BlockedAddress):
        check_addresses([addr], P)


def test_nat64_embedding_a_public_v4_passes():
    check_addresses(["64:ff9b::5db8:d822"], P)  # 93.184.216.34


def test_allow_private_is_the_only_way_through():
    check_addresses(["10.0.0.1"], FetchPolicy(allowed_hosts=("a",), allow_private=True))


@pytest.mark.parametrize("kw", [{"timeout_s": 0}, {"max_bytes": 0}, {"max_hops": -1}])
def test_bad_policy_values_refused(kw):
    with pytest.raises(ValueError):
        FetchPolicy(allowed_hosts=("a",), **kw)


def test_empty_allow_list_refuses_everything():
    with pytest.raises(BlockedAddress):
        check_url("https://api.example.com/", FetchPolicy())


def test_allow_list_is_exact_not_suffix():
    check_url("https://api.example.com/v1", P)
    for bad in (
        "https://api.example.com.evil.net/",
        "https://evil.api.example.com/",
        "https://xapi.example.com/",
        "http://api.example.com/",
    ):
        with pytest.raises(BlockedAddress):
            check_url(bad, P)


def test_url_userinfo_and_trailing_dot_refused():
    with pytest.raises(BlockedAddress):
        check_url("https://api.example.com@169.254.169.254/", P)
    with pytest.raises(BlockedAddress):
        check_url("https://localhost./", P)
    # a trailing dot on an allow-listed name is the same name
    assert check_url("https://API.example.com./v1", P).host.lower().rstrip(".") == "api.example.com"


def test_http_allowed_only_when_https_only_is_off():
    check_url(
        "http://api.example.com/", FetchPolicy(allowed_hosts=("api.example.com",), https_only=False)
    )
    with pytest.raises(BlockedAddress):
        check_url(
            "ftp://api.example.com/",
            FetchPolicy(allowed_hosts=("api.example.com",), https_only=False),
        )


@pytest.mark.parametrize(
    "path",
    [
        "/v1/events/%2e%2e/admin",
        "/v1/events/%2E%2E/admin",
        "/v1/events/.%2e/admin",
        "/v1/events/%2e./admin",
        "/v1/events%2fadmin",
        "/v1/events%2Fadmin",
        "/v1/events/%5cadmin",
        "/v1/events%5Cadmin",
        "/v1/events\\admin",
    ],
)
def test_encoded_path_forms_refused_by_raw_string(path):
    with pytest.raises(BlockedPath):
        check_raw_path(httpx.URL(f"https://api.example.com{path}"))


def test_clean_path_and_encoded_query_pass_raw_check():
    check_raw_path(httpx.URL("https://api.example.com/v1/events/9?next=%2e%2e%2f"))


def test_dot_segments_resolve_before_the_verdict():
    assert resolved_path(httpx.URL("https://api.example.com/v1/events/../admin")) == "/v1/admin"
    assert resolved_path(httpx.URL("https://api.example.com/v1/./events/9")) == "/v1/events/9"


def test_path_prefix_is_segment_bounded():
    assert path_in_prefix("/v1/events", "/v1/events")
    assert path_in_prefix("/v1/events/9", "/v1/events")
    assert not path_in_prefix("/v1/eventsx", "/v1/events")
    assert not path_in_prefix("/v1/admin", "/v1/events")
