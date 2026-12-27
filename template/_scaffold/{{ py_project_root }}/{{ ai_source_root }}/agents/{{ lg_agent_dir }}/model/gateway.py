from __future__ import annotations

import contextvars
import logging
import os
import time
from collections.abc import Callable
from functools import lru_cache
from typing import Any

import anthropic

from context_budget.context_budget import cache_stats
from observability.spans import latency_split
from observability.tracing import record_cost
from spend import apaid_call, paid_call

from ..settings import settings
from .render_flags import LONG_TERM_MEMORY, SUPERVISOR

log = logging.getLogger(__name__)

# --- Runtime fake model (CI smoke only) -------------------------------------------------
# LG_FAKE_MODEL=1 swaps the answer inside agenerate() for canned text so a CI job can
# boot the image and make one authenticated chat call with no API key and no spend. It
# refuses to run outside that job: it needs CI_SMOKE=1 and no real SUPABASE_URL (the one
# value allowed is the reserved dummy below), and it is off in every other path.
FAKE_MODEL_TEXT = "fake model reply (CI smoke)"
FAKE_MODEL_DUMMY_URL = "http://ci-smoke.invalid"
FAKE_MODEL_REFUSAL = "refusing to start: LG_FAKE_MODEL=1 needs CI_SMOKE=1 and no real SUPABASE_URL"
FAKE_MODEL_REFUSAL_PATHS = (
    "refusing to start: LG_FAKE_MODEL=1 cannot run with long-term memory or the supervisor topology"
)
_TRUTHY = {"1", "true", "yes", "on"}


def fake_model_on(environ: Any = None) -> bool:
    """True when LG_FAKE_MODEL is set (environment, or the settings field from an env file)."""
    environ = os.environ if environ is None else environ
    raw = str(environ.get("LG_FAKE_MODEL", "")).strip().lower()
    return raw in _TRUTHY or (environ is os.environ and bool(settings.lg_fake_model))


def fake_model_config_error(environ: Any = None) -> str | None:
    """The refusal text when fake mode is on in an unsafe configuration, else None."""
    environ = os.environ if environ is None else environ
    if not fake_model_on(environ):
        return None
    if LONG_TERM_MEMORY or SUPERVISOR:
        return FAKE_MODEL_REFUSAL_PATHS  # the extractor and router also call agenerate()
    if str(environ.get("CI_SMOKE", "")).strip() != "1":
        return FAKE_MODEL_REFUSAL
    urls = [str(environ.get("SUPABASE_URL", "")).strip()]
    try:  # an env-file URL counts too (middleware only exists in split_service renders)
        from middleware.settings import settings as _auth_settings

        urls.append(str(_auth_settings.supabase_url).strip())
    except ImportError:
        pass
    if any(u and u != FAKE_MODEL_DUMMY_URL for u in urls):
        return FAKE_MODEL_REFUSAL
    return None


# The agent package name ("agents.<name>.model" -> "<name>") — survives renames.
_AGENT_NAME = __name__.split(".")[1]

# Module-level alias so tests can inject a fake clock without patching the global
# ``time.monotonic`` (the asyncio event loop reads that one).
_now = time.monotonic

# (ttft_ms, output_tokens_per_second) of the most recent agenerate() call in this
# context. A ContextVar so concurrent calls in separate tasks do not see each
# other's value. Reset to (None, None) at the start of every call, so a call that
# fails or streams no text never leaves the previous call's timing behind.
_last_timing: contextvars.ContextVar[tuple[int | None, float | None]] = contextvars.ContextVar(
    "lg_last_timing", default=(None, None)
)

# Optional per-call receiver of each text delta (token streaming, agents/streaming.py).
# Set only around the answer-generating call (nodes/generate.py), so the memory extractor
# and the supervisor router, which also call agenerate(), never reach it. ``turn_sink``
# holds the TurnSink itself for the nodes that must withdraw streamed text.
delta_sink: contextvars.ContextVar[Callable[[str], None] | None] = contextvars.ContextVar(
    "lg_delta_sink", default=None
)
turn_sink: contextvars.ContextVar[Any | None] = contextvars.ContextVar("lg_turn_sink", default=None)


def last_timing() -> tuple[int | None, float | None]:
    """(ttft_ms, output_tokens_per_second) of the last agenerate() in this context.

    ``(None, None)`` when nothing was published: a fake agenerate, a call that
    failed, or a tool-only turn with no text delta.
    """
    return _last_timing.get()


# Usage of the most recent agenerate() call in this context, keyed by the
# EvalInteraction field names, so a recorder does ``EvalInteraction(...,
# **last_usage())``. Same reset-on-entry rule as _last_timing.
_last_usage: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "lg_last_usage", default=None
)


def last_usage() -> dict[str, Any]:
    """Model, token counts, cache counts and timing of the last agenerate() here.

    ``{}`` when nothing was published (a fake agenerate, or a call that failed).
    Keys match ``EvalInteraction`` fields.
    """
    return dict(_last_usage.get() or {})


@lru_cache(maxsize=1)
def get_client() -> anthropic.Anthropic:
    """The only place allowed to instantiate the Anthropic client directly —
    see .claude/hooks/sdk_lint.sh's sdk-factory check."""
    return anthropic.Anthropic(
        api_key=settings.anthropic_api_key,
        timeout=settings.llm_timeout_seconds,
        # SDK retries 408/409/429/5xx + connection errors with exponential
        # backoff. Worst-case wall-clock is timeout * (max_retries + 1) — 90s
        # at these defaults. Do not add a retry loop on top of this.
        max_retries=settings.llm_max_retries,
    )


@lru_cache(maxsize=1)
def get_async_client() -> anthropic.AsyncAnthropic:
    """The only place allowed to instantiate the async Anthropic client —
    see .claude/hooks/sdk_lint.sh's sdk-factory check."""
    return anthropic.AsyncAnthropic(
        api_key=settings.anthropic_api_key,
        timeout=settings.llm_timeout_seconds,
        max_retries=settings.llm_max_retries,
    )


def generate(system_prompt: str, user_message: str) -> str:
    """One synchronous turn.

    Note there is no ``temperature``. Claude Opus 5 and the other
    thinking-by-default models reject ``temperature``/``top_p``/``top_k`` with a
    400, and the reject list grows with each release — a model-id gate would go
    stale. Steer with the prompt instead; add a sampling param here only if you
    have checked that your ``lg_model`` accepts one.
    """
    if fake_model_on():
        # Bypasses agenerate(), so the fake would not cover it: refuse, never reach the API.
        raise RuntimeError(fake_model_config_error() or "LG_FAKE_MODEL=1: generate() is not faked")
    client = get_client()
    messages = [{"role": "user", "content": user_message}]
    # Reserve under the spend cap before the call, settle after it (spend/call.py). A
    # refusal (SpendRefused) raises here and the provider is never called.
    with paid_call(
        settings.lg_model, system_prompt, messages, None, settings.llm_max_tokens
    ) as call:
        call.mark_sent()
        response = client.messages.create(
            model=settings.lg_model,
            max_tokens=settings.llm_max_tokens,
            system=system_prompt,
            messages=messages,
        )
        call.record(settings.lg_model, response.usage)
    usage = response.usage
    stats = cache_stats(usage)
    log.info(
        "llm.usage",
        extra={
            "agent": _AGENT_NAME,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "stop_reason": response.stop_reason,
            "cache_read": stats.cache_read,
            "cache_creation": stats.cache_creation,
            "cache_hit_rate": stats.hit_rate,
        },
    )
    for block in response.content:
        if block.type == "text":
            return block.text
    # No text block at all — indistinguishable from a legitimately empty answer
    # at the call site, so say so here. stop_reason usually explains it
    # ("max_tokens" means the budget ran out before any text was emitted).
    log.warning(
        "llm.no_text_block",
        extra={
            "agent": _AGENT_NAME,
            "stop_reason": response.stop_reason,
            "block_types": [block.type for block in response.content],
        },
    )
    return ""


def _fake_response(model: str) -> anthropic.types.Message:
    """A Message-shaped canned answer. No client, no record_cost: nothing was spent."""
    log.warning("llm.fake_model_call", extra={"agent": _AGENT_NAME, "model": model})
    sink = delta_sink.get()
    if sink is not None:
        sink(FAKE_MODEL_TEXT)
    _last_usage.set(
        {
            "model": f"fake:{model}",
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_creation_tokens": 0,
            "ttft_ms": None,
            "tokens_per_second": None,
            "fake": True,
        }
    )
    return anthropic.types.Message(
        id="msg_fake",
        type="message",
        role="assistant",
        model=model,
        content=[anthropic.types.TextBlock(type="text", text=FAKE_MODEL_TEXT)],
        stop_reason="end_turn",
        stop_sequence=None,
        usage=anthropic.types.Usage(input_tokens=0, output_tokens=0),
    )


async def agenerate(
    system_prompt: str | list[dict],
    messages: list[dict],
    tools: list[dict] | None = None,
    model: str | None = None,
) -> anthropic.types.Message:
    """One turn of an async, tool-capable generation, streamed so the first
    text delta can be timed.

    Returns the raw Message (``get_final_message()``) so the caller can inspect
    `.stop_reason` and handle `tool_use` blocks — loop policy (max turns, what
    counts as "done") is agent-specific and belongs in the node, not this
    factory. ``model`` defaults to ``settings.lg_model``; the model cascade passes
    the stronger one.

    Timing: the clock starts immediately before ``messages.stream(...)`` is
    entered, so it includes connection setup. Time to first token and output
    tokens per second are published through :func:`last_timing`. A tool-only turn
    emits no text delta, so its ``ttft_ms`` is None by design.

    Streaming and the SDK timeout: under streaming the read timeout applies per
    chunk, so the wall-clock bound ``timeout * (max_retries + 1)`` from
    :func:`get_client` no longer holds here. An error after the first delta is
    raised from this function and not retried (the SDK retries only before the
    stream opens).

    No ``temperature`` here either — see :func:`generate`.
    """
    _last_timing.set((None, None))
    _last_usage.set({})
    if fake_model_on():
        err = fake_model_config_error()
        if err:  # lifespan-independent backstop for the start-time refusal
            raise RuntimeError(err)
        return _fake_response(model or settings.lg_model)
    client = get_async_client()
    # See generate() — no sampling params, thinking-by-default models 400 on them.
    request: dict[str, Any] = {
        "model": model or settings.lg_model,
        "max_tokens": settings.llm_max_tokens,
        "system": system_prompt,
        "messages": messages,
        "tools": tools or [],
    }
    first: float | None = None
    start = _now()
    # Reserve under the spend cap before the call, settle after it (spend/call.py). A
    # refusal (SpendRefused) raises here and the provider is never called; a call that
    # fails or is cancelled after the request left settles at its estimate, not at zero.
    async with apaid_call(
        request["model"], system_prompt, messages, tools, request["max_tokens"]
    ) as call:
        call.mark_sent()
        async with client.messages.stream(**request) as stream:
            sink = delta_sink.get()
            async for delta in stream.text_stream:
                if first is None:
                    first = _now()
                if sink is not None:
                    sink(delta)
            response = await stream.get_final_message()
        call.record(request["model"], response.usage)
    end = _now()
    usage = response.usage
    ttft_ms, tokens_per_second = latency_split(start, first, end, usage.output_tokens)
    _last_timing.set((ttft_ms, tokens_per_second))
    stats = cache_stats(usage)
    log.info(
        "llm.usage",
        extra={
            "agent": _AGENT_NAME,
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "stop_reason": response.stop_reason,
            "cache_read": stats.cache_read,
            "cache_creation": stats.cache_creation,
            "cache_hit_rate": stats.hit_rate,
            "ttft_ms": ttft_ms,
            "tokens_per_second": tokens_per_second,
        },
    )
    _last_usage.set(
        {
            "model": request["model"],
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_read_tokens": stats.cache_read,
            "cache_creation_tokens": stats.cache_creation,
            "ttft_ms": ttft_ms,
            "tokens_per_second": tokens_per_second,
        }
    )
    # One cost record per response; a cascade escalation is a second agenerate().
    record_cost(
        request["model"],
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=stats.cache_read,
        cache_creation_tokens=stats.cache_creation,
    )
    return response
