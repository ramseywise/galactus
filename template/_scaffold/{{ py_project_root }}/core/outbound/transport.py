"""A private httpx transport that dials where it is told, over a public httpcore seam.

`httpx.HTTPTransport` builds its own `httpcore.ConnectionPool` and takes no network
backend, so the template owns this thin `httpx.BaseTransport` instead of reaching into
a private `_pool`. The request URL carries the checked IP literal, so `connect_tcp`
receives the IP and never the name; `request.extensions["sni_hostname"]` carries the name
so TLS verifies the certificate against it.

Private on purpose: a public `httpx.Client(transport=PinnedTransport(...))` would read a
host with no resolve check, allow-list or approval. Only `fetch.py` imports it.
"""

from __future__ import annotations

import ssl
from collections.abc import Iterable, Iterator
from types import TracebackType

import httpcore
import httpx


class _ResponseStream(httpx.SyncByteStream):
    def __init__(self, stream: Iterable[bytes]) -> None:
        self._stream = stream

    def __iter__(self) -> Iterator[bytes]:
        yield from self._stream

    def close(self) -> None:
        close = getattr(self._stream, "close", None)
        if close is not None:
            close()


class _PinnedTransport(httpx.BaseTransport):
    def __init__(self, *, backend: httpcore.NetworkBackend, ssl_context: ssl.SSLContext) -> None:
        self._pool = httpcore.ConnectionPool(
            ssl_context=ssl_context,
            max_connections=1,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            network_backend=backend,
        )

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        req = httpcore.Request(
            method=request.method,
            url=httpcore.URL(
                scheme=request.url.raw_scheme,
                host=request.url.raw_host,
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=request.headers.raw,
            content=request.stream,
            extensions=request.extensions,
        )
        resp = self._pool.handle_request(req)
        assert isinstance(resp.stream, Iterable)
        return httpx.Response(
            status_code=resp.status,
            headers=resp.headers,
            stream=_ResponseStream(resp.stream),
            extensions=resp.extensions,
        )

    def close(self) -> None:
        self._pool.close()

    def __enter__(self) -> _PinnedTransport:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None = None,
        exc_value: BaseException | None = None,
        traceback: TracebackType | None = None,
    ) -> None:
        self.close()
