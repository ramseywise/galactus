"""Fixtures for the API source tests. Re-uses the outbound fakes."""

from __future__ import annotations

import random

import pytest

from core.outbound import fetch as fetch_mod
from core.outbound.policy import FetchPolicy
from core.outbound.testing import HOST, FakeApproval, RecordingBackend, Resolver, http_response


class Clock:
    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.slept.append(s)
        self.now += s


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def rng() -> random.Random:
    return random.Random(7)


@pytest.fixture
def policy() -> FetchPolicy:
    return FetchPolicy(allowed_hosts=(HOST,))


@pytest.fixture
def approval() -> FakeApproval:
    return FakeApproval()


@pytest.fixture
def backend_for(monkeypatch):
    def install(handler) -> RecordingBackend:
        backend = RecordingBackend(handler)
        monkeypatch.setattr(fetch_mod, "_network_backend_factory", lambda: backend)
        return backend

    return install


__all__ = ["HOST", "Resolver", "http_response"]
