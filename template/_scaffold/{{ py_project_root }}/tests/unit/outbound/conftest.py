"""Fixtures for the outbound guard tests: a recording backend and counting fakes.

In a render the project root is on pytest's pythonpath, so `core` imports directly; from
the repo root the scaffold directory is on the path instead (pyproject `pythonpath`).
"""

from __future__ import annotations

import pytest

from core.outbound import fetch as fetch_mod
from core.outbound.policy import FetchPolicy
from core.outbound.testing import HOST, FakeApproval, RecordingBackend, Resolver, http_response


@pytest.fixture
def policy() -> FetchPolicy:
    return FetchPolicy(allowed_hosts=(HOST,))


@pytest.fixture
def approval() -> FakeApproval:
    return FakeApproval()


@pytest.fixture
def resolver() -> Resolver:
    return Resolver()


@pytest.fixture
def backend_for(monkeypatch):
    """Install a recording backend with the given handler and return it."""

    def install(handler=None, **kw) -> RecordingBackend:
        backend = RecordingBackend(handler or (lambda host, req: http_response(200, b"{}")), **kw)
        monkeypatch.setattr(fetch_mod, "_network_backend_factory", lambda: backend)
        return backend

    return install
