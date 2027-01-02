"""Model port, guard and errors.

Importing this module opens no network connection and reads no credential. The one place
that does either is ``AnthropicPort.complete``, and only behind ``GuardedPort`` with
``PROTOTYPER_LIVE=1`` and no ``--dry-run``.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import BaseModel

from prototyper.prices import PROVIDER_BY_MODEL, price_for

if TYPE_CHECKING:
    from prototyper.meter import Meter


@dataclass(frozen=True)
class Usage:
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_creation_tokens: int = 0
    cache_read_tokens: int = 0

    @property
    def is_zero(self) -> bool:
        return not (
            self.input_tokens
            or self.output_tokens
            or self.cache_creation_tokens
            or self.cache_read_tokens
        )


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


class ModelReplyUnusable(ModelOutputInvalid):
    """A reply that was billed but carries no usable object. Not repaired and not retried.

    It carries the call's usage so the guard can charge it: the provider bills a refused or
    cut-off reply, and a ledger that skipped it would disagree with the provider's.
    """

    def __init__(self, message: str, *, usage: Usage, reason: str):
        super().__init__(message)
        self.usage = usage
        self.reason = reason


class ModelRefused(ModelReplyUnusable):
    """The model declined (stop_reason "refusal"). A result, not a transport failure."""


class ModelReplyTruncated(ModelReplyUnusable):
    """The reply stopped before the object was complete (any stop reason but end_turn)."""


class LivePortRefused(RuntimeError):
    """The live port refused before sending anything: no key, or a model with no price."""


class LiveCallFailed(RuntimeError):
    """The API rejected the request in a way a retry cannot fix (auth, bad request)."""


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
        if self.inner.is_paid and self.meter.tripped:
            # Checked before the call: a meter already past its ceiling pays for nothing.
            raise SpendCeilingExceeded(self.meter.spent)
        try:
            result = self.inner.complete(node=node, system=system, user=user, schema=schema)
        except ModelReplyUnusable as unusable:
            # Billed, though nothing usable came back. A ceiling crossed here outranks it.
            self._charge(unusable.usage)
            raise
        self._charge(result.usage)
        return result

    def _charge(self, usage: Usage) -> None:
        if self.inner.is_paid and usage.is_zero:
            raise ZeroUsageFromPaidPort(
                f"{self.inner.name} is a paid port but reported zero tokens; refusing to price it at $0"
            )
        self.meter.charge(usage)


API_KEY_ENV = "ANTHROPIC_API_KEY"
LIVE_MODEL = "claude-sonnet-5-5"
MAX_OUTPUT_TOKENS = 16_000
REQUEST_TIMEOUT_S = 600.0
REDACTED = "[redacted]"

# Statuses a later attempt can clear: timeout, conflict/lock, rate limit, server side.
_TRANSIENT_STATUSES = frozenset({408, 409, 429})


def check_routable(model: str, provider: str) -> None:
    """Refuse a port for a model with no price (the meter could not count it) or one that
    belongs to another provider (the key would go to the wrong vendor)."""
    try:
        price_for(model)
    except KeyError as err:
        raise LivePortRefused(str(err.args[0])) from None
    owner = PROVIDER_BY_MODEL[model]
    if owner != provider:
        raise LivePortRefused(
            f"model {model!r} belongs to provider {owner!r}, not {provider!r}; no port was built"
        )


def _default_client(api_key: str) -> Any:
    import anthropic

    # max_retries=0: `calls._complete` owns the retry budget. Two retry loops would
    # multiply into nine attempts for one call.
    return anthropic.Anthropic(api_key=api_key, max_retries=0, timeout=REQUEST_TIMEOUT_S)


class AnthropicPort:
    """The live port: one Messages API call per `complete`, structured to the node's schema.

    The key is read from `env` inside `complete`, handed to the client, and dropped with it.
    It is never an attribute, never part of a prompt, and scrubbed from every error raised
    here; SDK errors are not chained, because they hold the request and its headers.
    """

    name = "anthropic"
    is_paid = True

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        model: str = LIVE_MODEL,
        key_env: str = API_KEY_ENV,
        client_factory: Callable[[str], Any] | None = None,
    ):
        check_routable(model, self.name)
        self.model = model
        self.key_env = key_env  # the variable's name; the key itself is never held
        self._env = env
        self._client_factory = client_factory or _default_client

    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult:
        import anthropic

        env = os.environ if self._env is None else self._env
        key = env.get(self.key_env, "").strip()
        if not key:
            raise LivePortRefused(f"{self.key_env} is not set; no live call was made")
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": MAX_OUTPUT_TOKENS,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        if not has_open_object(schema.model_json_schema()):
            request["output_config"] = {
                "format": {"type": "json_schema", "schema": anthropic.transform_schema(schema)}
            }
        client = self._client_factory(key)
        try:
            message = client.messages.create(**request)
        except anthropic.APIStatusError as err:
            status = err.status_code
            text = _scrub(f"{node}: {type(err).__name__} (HTTP {status}): {err.message}", key)
            if status in _TRANSIENT_STATUSES or status >= 500:
                raise TransientModelError(text) from None
            raise LiveCallFailed(text) from None
        except anthropic.APIConnectionError as err:  # includes APITimeoutError
            raise TransientModelError(f"{node}: {type(err).__name__}") from None
        except anthropic.APIError as err:
            # Neither status nor connection: a response existed (for example it failed the
            # SDK's own validation), so it may have been billed. Not retried: a retry pays again.
            raise LiveCallFailed(
                _scrub(
                    f"{node}: {type(err).__name__}: the call may have been billed and not recorded",
                    key,
                )
            ) from None
        finally:
            client.close()
        return self._result(node, message)

    def _result(self, node: str, message: Any) -> ModelResult:
        got = message.usage
        usage = Usage(
            model=self.model,
            input_tokens=getattr(got, "input_tokens", None) or 0,
            output_tokens=getattr(got, "output_tokens", None) or 0,
            cache_creation_tokens=getattr(got, "cache_creation_input_tokens", None) or 0,
            cache_read_tokens=getattr(got, "cache_read_input_tokens", None) or 0,
        )
        if (
            getattr(got, "input_tokens", None) is None
            or getattr(got, "output_tokens", None) is None
        ):
            # Billed but unreadable: charge what is readable and say the rest is unrecorded.
            raise ModelReplyUnusable(
                f"{node}: reply usage is incomplete; the call may have been billed and not recorded",
                usage=usage,
                reason="usage_malformed",
            )
        # The stop reason is read before the content: a refused or cut-off reply can still
        # carry text, and half an object must never be mistaken for an empty one.
        stop = message.stop_reason
        if stop == "refusal":
            raise ModelRefused(f"{node}: the model refused", usage=usage, reason="refusal")
        if stop != "end_turn":
            raise ModelReplyTruncated(
                f"{node}: reply stopped early (stop_reason {stop!r})", usage=usage, reason=str(stop)
            )
        raw = next((b.text for b in message.content if b.type == "text"), "")
        try:
            parsed = json.loads(_unfence(raw))
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise ModelReplyUnusable(
                f"{node}: reply is not a JSON object", usage=usage, reason="not_json_object"
            )
        return ModelResult(parsed=parsed, usage=usage, raw=raw)


def has_open_object(json_schema: Any) -> bool:
    """True when the schema has an object that accepts keys it does not name.

    Structured output can only promise closed objects: an open one is sent as an object
    with no properties, so every reply would be forced to `{}`. Such a schema goes out
    unconstrained, and its reply is held to the schema by `structured_call` as before. No
    node schema is open today (`test_live_port.py` asserts it); this is the guard for one
    that becomes so.
    """
    if isinstance(json_schema, dict):
        if json_schema.get("type") == "object" and (
            json_schema.get("additionalProperties") not in (None, False)
            or ("properties" not in json_schema and "additionalProperties" not in json_schema)
        ):
            return True
        return any(has_open_object(v) for v in json_schema.values())
    if isinstance(json_schema, list):
        return any(has_open_object(v) for v in json_schema)
    return False


def _unfence(text: str) -> str:
    """Drop one surrounding Markdown code fence, which an unconstrained reply may add."""
    body = text.strip()
    if body.startswith("```") and body.endswith("```") and "\n" in body:
        return body[body.index("\n") + 1 : -3]
    return body


def _scrub(text: str, secret: str) -> str:
    return text.replace(secret, REDACTED) if secret else text


def live_enabled(env: Mapping[str, str], dry_run: bool) -> bool:
    return env.get("PROTOTYPER_LIVE") == "1" and not dry_run
