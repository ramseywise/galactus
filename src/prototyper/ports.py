"""Model port, guard and errors. Nothing here opens a network connection."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Protocol

from pydantic import BaseModel

if TYPE_CHECKING:
    from prototyper.meter import Meter


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass(frozen=True)
class ModelResult:
    parsed: dict
    usage: Usage
    raw: str = ""


class LiveCallBlocked(RuntimeError):
    """A paid port was used without PROTOTYPER_LIVE=1, or under --dry-run."""


class SpendCeilingExceeded(RuntimeError):
    def __init__(self, spent: float):
        super().__init__(f"spend ceiling exceeded: ${spent:.6f} spent")
        self.spent = spent


class ZeroUsageFromPaidPort(RuntimeError):
    """A paid port returned all-zero usage: the spend meter would be blind. Not retried."""


class TransientModelError(RuntimeError):
    """A retryable failure (rate limit, timeout, 5xx)."""


class ModelOutputInvalid(RuntimeError):
    """The model's reply failed the schema after the one repair call."""


class LiveNotImplemented(NotImplementedError):
    """The live port does not exist yet."""


class ModelPort(Protocol):
    name: str
    is_paid: bool

    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult: ...


class GuardedPort:
    """Refuses paid ports unless live, and charges the meter for every completed call."""

    def __init__(self, inner: ModelPort, *, live: bool, meter: Meter):
        self.inner = inner
        self.live = live
        self.meter = meter

    @property
    def name(self) -> str:
        return self.inner.name

    @property
    def is_paid(self) -> bool:
        return self.inner.is_paid

    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult:
        if self.inner.is_paid and not self.live:
            raise LiveCallBlocked(
                f"{self.inner.name} is a paid port; PROTOTYPER_LIVE=1 and no --dry-run required"
            )
        result = self.inner.complete(node=node, system=system, user=user, schema=schema)
        if (
            self.inner.is_paid
            and result.usage.input_tokens == 0
            and result.usage.output_tokens == 0
        ):
            raise ZeroUsageFromPaidPort(
                f"{self.inner.name} is a paid port but reported zero tokens; refusing to price it at $0"
            )
        self.meter.charge(result.usage)
        return result


class AnthropicPort:
    """Stub. The live port arrives with the first-live-run plan."""

    name = "anthropic"
    is_paid = True

    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult:
        raise LiveNotImplemented("the live port arrives with the first-live-run plan")


def live_enabled(env: Mapping[str, str], dry_run: bool) -> bool:
    return env.get("PROTOTYPER_LIVE") == "1" and not dry_run
