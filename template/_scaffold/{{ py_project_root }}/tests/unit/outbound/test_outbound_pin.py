"""The pin: the connection goes to the checked IP, TLS verifies against the name.

Every case here goes through `safe_get`, so removing the pin from `safe_get` turns
`test_connect_dials_checked_address` red on the recorded `connect_tcp` host.
"""

from __future__ import annotations

import shutil
import socket
import ssl
import subprocess
import threading

import pytest

from core.outbound import fetch as fetch_mod
from core.outbound.fetch import FetchError, safe_get
from core.outbound.policy import FetchPolicy
from core.outbound.testing import HOST, PUBLIC, FakeApproval, Resolver, http_response


def _get(policy, approval, resolver, url=f"https://{HOST}/v1/events", **kw):
    return safe_get(url, policy, approval=approval, source_id="s", resolver=resolver, **kw)


def test_connect_dials_checked_address(policy, approval, resolver, backend_for):
    backend = backend_for()
    _get(policy, approval, resolver)
    recorded_hosts = backend.connects
    assert recorded_hosts == [PUBLIC], recorded_hosts
    assert backend.sni == [HOST]
    assert f"Host: {HOST}" in backend.requests[0] or f"host: {HOST}" in backend.requests[0]


def test_pinned_transport_passes_sni_and_timeout(policy, approval, resolver, backend_for):
    backend = backend_for()
    _get(policy, approval, resolver)
    assert backend.sni == [HOST]
    assert backend.connect_timeouts == [policy.timeout_s]


def test_two_names_same_ip_never_share_connection(approval, backend_for):
    other = "api.other.example"
    policy = FetchPolicy(allowed_hosts=(HOST, other))
    resolver = Resolver()
    backend = backend_for()
    safe_get(
        f"https://{HOST}/a",
        policy,
        approval=approval,
        source_id="s",
        resolver=resolver,
        auth_headers={"Authorization": "Bearer tokenA"},
    )
    safe_get(
        f"https://{other}/b",
        policy,
        approval=approval,
        source_id="s",
        resolver=resolver,
        auth_headers={"Authorization": "Bearer tokenB"},
    )
    assert backend.connects == [PUBLIC, PUBLIC]
    assert backend.sni == [HOST, other]
    assert "tokenB" not in backend.requests[0]
    assert "tokenA" not in backend.requests[1]


def test_env_proxy_is_not_used(monkeypatch, policy, approval, resolver, backend_for):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://proxy.invalid:3128")
    backend = backend_for()
    _get(policy, approval, resolver)
    assert backend.connects == [PUBLIC]


def test_redirect_is_returned_by_httpx_and_followed_by_hand(
    policy, approval, resolver, backend_for
):
    replies = iter(
        [http_response(302, headers={"Location": "/v1/next"}), http_response(200, b"ok")]
    )
    backend = backend_for(lambda host, req: next(replies))
    got = _get(policy, approval, resolver)
    assert got.body == b"ok"
    assert backend.connects == [PUBLIC, PUBLIC]  # two fresh connections, no keep-alive reuse
    assert "GET /v1/next" in backend.requests[1]


def test_zero_hops_returns_nothing_for_a_redirect(approval, resolver, backend_for):
    policy = FetchPolicy(allowed_hosts=(HOST,), max_hops=0)
    backend = backend_for(lambda host, req: http_response(302, headers={"Location": "/x"}))
    with pytest.raises(FetchError):
        _get(policy, approval, resolver)
    assert len(backend.connects) == 1


# ---- real TLS on loopback: the certificate is verified against the name, not the IP ----

needs_openssl = pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl CLI absent")


def _cert(tmp_path, name):
    key, crt = tmp_path / f"{name}.key", tmp_path / f"{name}.crt"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(key),
            "-out",
            str(crt),
            "-days",
            "1",
            "-subj",
            f"/CN={name}",
            "-addext",
            f"subjectAltName=DNS:{name}",
        ],
        check=True,
        capture_output=True,
    )
    return key, crt


def _serve(key, crt):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(crt), str(key))
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def run():
        try:
            conn, _ = srv.accept()
            with ctx.wrap_socket(conn, server_side=True) as tls:
                tls.recv(65536)
                tls.sendall(http_response(200, b"hello"))
        except (ssl.SSLError, OSError):
            pass
        finally:
            srv.close()

    threading.Thread(target=run, daemon=True).start()
    return srv.getsockname()[1]


def _tls_get(monkeypatch, tmp_path, cert_name, url_name):
    key, crt = _cert(tmp_path, cert_name)
    port = _serve(key, crt)
    ctx = ssl.create_default_context(cafile=str(crt))
    monkeypatch.setattr(fetch_mod, "_ssl_context_factory", lambda: ctx)
    policy = FetchPolicy(allowed_hosts=(url_name,), allow_private=True, timeout_s=5)
    resolver = Resolver({url_name: [["127.0.0.1"]]})
    return safe_get(
        f"https://{url_name}:{port}/x",
        policy,
        approval=FakeApproval(),
        source_id="s",
        resolver=resolver,
    )


@needs_openssl
def test_certificate_is_verified_against_the_name(monkeypatch, tmp_path):
    assert _tls_get(monkeypatch, tmp_path, "api.example.com", "api.example.com").body == b"hello"


@needs_openssl
def test_wrong_name_fails_verification(monkeypatch, tmp_path):
    with pytest.raises(FetchError):
        _tls_get(monkeypatch, tmp_path, "other.example.com", "api.example.com")
