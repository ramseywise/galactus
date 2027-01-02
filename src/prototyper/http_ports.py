"""Live ports for OpenAI and Google, over plain HTTPS (httpx, no vendor SDK).

Each maps its vendor's reply onto the outcomes `AnthropicPort` already produces (valid,
refusal, truncated, transient, failed, unusable-but-billed), so `GuardedPort`, the meter
and `structured_call` treat all three providers alike.

The key rules are the same as `AnthropicPort`: read from `env` inside `complete`, sent in
one request header, never an attribute, never in a prompt, scrubbed from every error, and
httpx errors are not chained because they hold the request and its headers.

Token accounting, which is where the vendors differ:

* OpenAI  `prompt_tokens` includes cached tokens, so input = prompt - cached and the cached
          part is priced at the cache-read rate. `completion_tokens` includes reasoning.
* Google  `promptTokenCount` includes cached tokens (same split). Thinking tokens are
          billed as output and reported apart from `candidatesTokenCount`, so output is
          the sum of the two.
"""

from __future__ import annotations

import copy
import json
import os
from collections.abc import Callable, Mapping
from typing import Any

import httpx
from pydantic import BaseModel

from prototyper.ports import (
    MAX_OUTPUT_TOKENS,
    REQUEST_TIMEOUT_S,
    LiveCallFailed,
    LivePortRefused,
    ModelRefused,
    ModelReplyTruncated,
    ModelReplyUnusable,
    ModelResult,
    TransientModelError,
    Usage,
    _scrub,
    _unfence,
    check_routable,
    has_open_object,
)
from prototyper.prices import LONG_CONTEXT_ABOVE

_TRANSIENT_STATUSES = frozenset({408, 409, 429})
_BILLED = "the call may have been billed and not recorded"


def _default_client() -> httpx.Client:
    # No retry transport: `calls._complete` owns the retry budget.
    return httpx.Client(timeout=REQUEST_TIMEOUT_S)


def _count(obj: Any, key: str) -> int | None:
    """A token counter as a non-negative int, or None when it is absent or not a count."""
    value = obj.get(key) if isinstance(obj, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return "no readable error body"
    error = body.get("error") if isinstance(body, dict) else None
    message = error.get("message") if isinstance(error, dict) else None
    return str(message)[:500] if message else "no error message"


class _HttpPort:
    """One POST per `complete`. Subclasses say where it goes and how to read the reply."""

    name = ""
    default_key_env = ""
    is_paid = True

    def __init__(
        self,
        env: Mapping[str, str] | None = None,
        *,
        model: str,
        key_env: str | None = None,
        client_factory: Callable[[], Any] | None = None,
    ):
        check_routable(model, self.name)
        self.model = model
        self.key_env = key_env or self.default_key_env  # a variable name, never the key
        self._env = env
        self._client_factory = client_factory or _default_client

    # -- what a subclass supplies ------------------------------------------------------------
    def _url(self) -> str:
        raise NotImplementedError

    def _headers(self, key: str) -> dict[str, str]:
        raise NotImplementedError

    def _body(self, system: str, user: str, schema: type[BaseModel]) -> dict[str, Any]:
        raise NotImplementedError

    def _result(self, node: str, body: dict[str, Any]) -> ModelResult:
        raise NotImplementedError

    # ----------------------------------------------------------------------------------------
    def complete(
        self, *, node: str, system: str, user: str, schema: type[BaseModel]
    ) -> ModelResult:
        env = os.environ if self._env is None else self._env
        key = env.get(self.key_env, "").strip()
        if not key:
            raise LivePortRefused(f"{self.key_env} is not set; no live call was made")
        client = self._client_factory()
        try:
            response = client.post(
                self._url(), headers=self._headers(key), json=self._body(system, user, schema)
            )
        except httpx.TransportError as err:  # timeouts and connection failures
            raise TransientModelError(f"{node}: {type(err).__name__}") from None
        except httpx.HTTPError as err:
            # Not a transport failure: a response existed. Not retried: a retry pays again.
            raise LiveCallFailed(_scrub(f"{node}: {type(err).__name__}: {_BILLED}", key)) from None
        finally:
            client.close()
        status = response.status_code
        if status != 200:
            text = _scrub(f"{node}: {self.name} HTTP {status}: {_error_message(response)}", key)
            if status in _TRANSIENT_STATUSES or status >= 500:
                raise TransientModelError(text)
            raise LiveCallFailed(text)
        try:
            body = response.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise LiveCallFailed(f"{node}: {self.name} reply is not a JSON object: {_BILLED}")
        return self._result(node, body)

    def _split_prompt(self, node: str, prompt: int | None, cached: int | None) -> tuple[int, int]:
        """(uncached input, cache read) from a prompt count that includes the cached part."""
        read = min(cached or 0, prompt or 0)
        return (prompt or 0) - read, read

    def _finish(self, node: str, usage: Usage, raw: str) -> ModelResult:
        try:
            parsed = json.loads(_unfence(raw))
        except ValueError:
            parsed = None
        if not isinstance(parsed, dict):
            raise ModelReplyUnusable(
                f"{node}: reply is not a JSON object", usage=usage, reason="not_json_object"
            )
        return ModelResult(parsed=parsed, usage=usage, raw=raw)

    def _check_usage(self, node: str, usage: Usage, *counts: int | None) -> None:
        if any(c is None for c in counts):
            # Billed but unreadable: charge what is readable and say the rest is unrecorded.
            raise ModelReplyUnusable(
                f"{node}: reply usage is incomplete; {_BILLED}",
                usage=usage,
                reason="usage_malformed",
            )
        limit = LONG_CONTEXT_ABOVE.get(self.model)
        prompt = usage.input_tokens + usage.cache_read_tokens
        if limit is not None and prompt > limit:
            # The vendor bills the whole request at a higher rate the table does not hold.
            # Charged at the base rate (an under-count) and stopped, so it cannot repeat.
            raise ModelReplyUnusable(
                f"{node}: prompt of {prompt} tokens is above {limit}, where {self.model} is "
                "billed at a long-context rate the price table does not hold; the ledger "
                "under-counts this call",
                usage=usage,
                reason="long_context_rate",
            )


def strict_schema(schema: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON Schema in the subset OpenAI's strict mode accepts: every object
    closed, every property required, no `default` or `title` keywords. A field that had a
    default must now be sent by the model; its type is unchanged, so the reply still
    validates against the Pydantic model."""

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for key, value in node.items():
            if key in ("default", "title"):
                continue
            if key in ("properties", "$defs", "definitions") and isinstance(value, dict):
                out[key] = {name: walk(sub) for name, sub in value.items()}  # names, not keywords
            else:
                out[key] = walk(value)
        if isinstance(out.get("properties"), dict):
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        return out

    return walk(copy.deepcopy(schema.model_json_schema()))


class OpenAIPort(_HttpPort):
    """Chat Completions, structured to the node's schema with `response_format`."""

    name = "openai"
    default_key_env = "OPENAI_API_KEY"
    URL = "https://api.openai.com/v1/chat/completions"

    def _url(self) -> str:
        return self.URL

    def _headers(self, key: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {key}"}

    def _body(self, system: str, user: str, schema: type[BaseModel]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.model,
            # Counts reasoning tokens as well as visible output.
            "max_completion_tokens": MAX_OUTPUT_TOKENS,
            "messages": [
                {"role": "developer", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if not has_open_object(schema.model_json_schema()):
            body["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": schema.__name__[:64],
                    "strict": True,
                    "schema": strict_schema(schema),
                },
            }
        return body

    def _result(self, node: str, body: dict[str, Any]) -> ModelResult:
        got = body.get("usage")
        prompt, completion = _count(got, "prompt_tokens"), _count(got, "completion_tokens")
        details = got.get("prompt_tokens_details") if isinstance(got, dict) else None
        fresh, read = self._split_prompt(node, prompt, _count(details, "cached_tokens"))
        usage = Usage(
            model=self.model,
            input_tokens=fresh,
            output_tokens=completion or 0,
            cache_read_tokens=read,
        )
        self._check_usage(node, usage, prompt, completion)
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else {}
        message = choice.get("message") if isinstance(choice, dict) else None
        message = message if isinstance(message, dict) else {}
        finish = choice.get("finish_reason") if isinstance(choice, dict) else None
        # Read before the content: a refused or cut-off reply can still carry text.
        if message.get("refusal") or finish == "content_filter":
            raise ModelRefused(f"{node}: the model refused", usage=usage, reason="refusal")
        if finish != "stop":
            raise ModelReplyTruncated(
                f"{node}: reply stopped early (finish_reason {finish!r})",
                usage=usage,
                reason="max_tokens" if finish == "length" else str(finish),
            )
        content = message.get("content")
        return self._finish(node, usage, content if isinstance(content, str) else "")


_GOOGLE_REFUSALS = frozenset(
    {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "LANGUAGE"}
)


class GooglePort(_HttpPort):
    """Gemini `generateContent`, structured with `responseJsonSchema`."""

    name = "google"
    default_key_env = "GOOGLE_API_KEY"
    BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def _url(self) -> str:
        return f"{self.BASE}/{self.model}:generateContent"

    def _headers(self, key: str) -> dict[str, str]:
        return {"x-goog-api-key": key}  # a header, never the URL: URLs end up in logs

    def _body(self, system: str, user: str, schema: type[BaseModel]) -> dict[str, Any]:
        config: dict[str, Any] = {"maxOutputTokens": MAX_OUTPUT_TOKENS}
        json_schema = schema.model_json_schema()
        if not has_open_object(json_schema):
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = json_schema
        return {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": config,
        }

    def _result(self, node: str, body: dict[str, Any]) -> ModelResult:
        meta = body.get("usageMetadata")
        prompt = _count(meta, "promptTokenCount")
        tools = _count(meta, "toolUsePromptTokenCount") or 0
        fresh, read = self._split_prompt(node, prompt, _count(meta, "cachedContentTokenCount"))
        usage = Usage(
            model=self.model,
            input_tokens=fresh + tools,
            # Thinking is billed as output and reported beside the candidates, not in them.
            output_tokens=(_count(meta, "candidatesTokenCount") or 0)
            + (_count(meta, "thoughtsTokenCount") or 0),
            cache_read_tokens=read,
        )
        candidates = body.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            feedback = body.get("promptFeedback")
            block = feedback.get("blockReason") if isinstance(feedback, dict) else None
            if usage.is_zero:
                # Nothing generated and nothing counted: not a billed reply.
                raise LiveCallFailed(
                    f"{node}: google returned no candidates (blockReason {block!r}) and no usage"
                )
            raise ModelRefused(
                f"{node}: the prompt was blocked ({block!r})", usage=usage, reason="refusal"
            )
        self._check_usage(node, usage, prompt)
        first = candidates[0] if isinstance(candidates[0], dict) else {}
        finish = first.get("finishReason")
        if finish in _GOOGLE_REFUSALS:
            raise ModelRefused(
                f"{node}: the model refused ({finish})", usage=usage, reason="refusal"
            )
        if finish != "STOP":
            raise ModelReplyTruncated(
                f"{node}: reply stopped early (finishReason {finish!r})",
                usage=usage,
                reason="max_tokens" if finish == "MAX_TOKENS" else str(finish),
            )
        content = first.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        raw = "".join(
            part["text"]
            for part in (parts if isinstance(parts, list) else [])
            if isinstance(part, dict)
            and isinstance(part.get("text"), str)
            and not part.get("thought")
        )
        return self._finish(node, usage, raw)
