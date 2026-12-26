"""Test support: a recording network backend at the dial seam. Not part of the public surface.

It records what `connect_tcp` was asked to dial and what SNI `start_tls` was given, and
serves canned HTTP/1.1 replies. No socket is opened. Import it from tests only.
"""

from __future__ import annotations

import ssl
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpcore

PUBLIC = "93.184.216.34"
HOST = "api.example.com"

Handler = Callable[[str, str], "bytes | Exception"]


def http_response(
    status: int = 200,
    body: bytes = b"",
    headers: Mapping[str, str] | None = None,
    *,
    length: bool = True,
) -> bytes:
    lines = [f"HTTP/1.1 {status} X", "Connection: close"]
    if length:
        lines.append(f"Content-Length: {len(body)}")
    lines += [f"{k}: {v}" for k, v in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


class _Stream(httpcore.NetworkStream):
    def __init__(self, backend: RecordingBackend, host: str) -> None:
        self._backend = backend
        self._host = host
        self._request = b""
        self._out: bytes | None = None

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        self._request += buffer

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if self._out is None:
            text = self._request.decode("latin-1")
            self._backend.requests.append(text)
            reply = self._backend.handler(self._host, text)
            if isinstance(reply, Exception):
                raise reply
            self._out = reply
        chunk, self._out = self._out[:max_bytes], self._out[max_bytes:]
        return chunk

    def close(self) -> None:
        pass

    def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.NetworkStream:
        self._backend.sni.append(server_hostname)
        self._backend.tls_timeouts.append(timeout)
        return self

    def get_extra_info(self, info: str) -> Any:
        return None


class RecordingBackend(httpcore.NetworkBackend):
    def __init__(self, handler: Handler, *, connect_error: Exception | None = None) -> None:
        self.handler = handler
        self.connect_error = connect_error
        self.connects: list[str] = []
        self.connect_timeouts: list[float | None] = []
        self.sni: list[str | None] = []
        self.tls_timeouts: list[float | None] = []
        self.requests: list[str] = []

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Any = None,
    ) -> httpcore.NetworkStream:
        self.connects.append(host)
        self.connect_timeouts.append(timeout)
        if self.connect_error is not None:
            raise self.connect_error
        return _Stream(self, host)

    def connect_unix_socket(
        self, path: str, timeout: float | None = None, socket_options: Any = None
    ):
        raise NotImplementedError

    def sleep(self, seconds: float) -> None:
        pass


class FakeApproval:
    """Counting fake mirroring the store: one record per (requester, source, host, prefix)."""

    def __init__(self, records=None, *, requester="alice", raises=False, default="approved"):
        self.records = records
        self.requester = requester
        self.raises = raises
        self.default = default
        self.calls: list[tuple[str, str, str]] = []

    def verdict(self, source_id, host, path):
        self.calls.append((source_id, host, path))
        if self.raises:
            raise RuntimeError("store unreadable")
        if self.records is None:
            return self.default
        for (requester, source, h, prefix), verdict in self.records.items():
            if (requester, source, h) == (self.requester, source_id, host):
                from core.outbound.approval import path_in_prefix

                if path_in_prefix(path, prefix):
                    return verdict
        return "denied"


@dataclass
class Resolver:
    answers: dict[str, list[list[str]]] = field(default_factory=dict)
    calls: list[str] = field(default_factory=list)

    def __call__(self, host: str, port: int) -> list[str]:
        self.calls.append(host)
        seq = self.answers.get(host, [[PUBLIC]])
        i = min(self.calls.count(host) - 1, len(seq) - 1)
        return list(seq[i])
