"""Context-budget tracker — token counting, per-category usage logging,
compaction trigger, and prompt-caching annotation helpers.

Usage
-----
Wrap any Anthropic messages.create call with ``track_usage()``:

    from context_budget.context_budget import track_usage, should_compact, compact_history

    response = client.messages.create(...)
    track_usage(response, category_sizes={"system": 800, "tools": 120})

    if should_compact(response):
        history = compact_history(history, client, model=settings.lg_model)

For prompt-caching, annotate stable system-prompt sections before the call:

    from context_budget.context_budget import cache_breakpoint
    system = [cache_breakpoint("You are a helpful assistant ...")]

Architecture note
-----------------
- This module never instantiates an Anthropic client — import one from
  ``agents.<name>.model.gateway`` (sdk-factory rule; see .claude/hooks/sdk_lint.sh).
- ``track_usage()`` and ``should_compact()`` are pure functions: they read
  ``settings`` for thresholds and log to the standard logger, but they never
  mutate shared state. Callers own the history list.
- Compaction is opt-in per call site. The trigger fires when
  ``window_occupancy / settings.max_context_tokens >= settings.compaction_threshold``,
  where occupancy is ``input_tokens + cache_read_input_tokens +
  cache_creation_input_tokens`` (``input_tokens`` alone excludes cached
  tokens, which still fill the window); the decision is surfaced as a boolean so nodes can decide whether the current
  turn is a safe point to compact.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from spend import paid_call

from .settings import settings

log = logging.getLogger(__name__)

# ── Per-category token buckets ──────────────────────────────────────────────

_CATEGORIES = ("system", "history", "tools", "scratch")


@dataclass
class TokenUsage:
    """Breakdown of token consumption for one model call.

    ``total_input`` is window occupancy (``input_tokens`` +
    ``cache_read_input_tokens`` + ``cache_creation_input_tokens``);
    ``total_output`` mirrors ``response.usage.output_tokens``. The category fields are caller-supplied estimates
    that must sum to <= ``total_input``.
    """

    total_input: int = 0
    total_output: int = 0
    # Per-category estimates (caller fills what it knows; rest goes to scratch)
    system: int = 0
    history: int = 0
    tools: int = 0
    scratch: int = 0

    @property
    def utilisation(self) -> float:
        """Fraction of ``settings.max_context_tokens`` the input occupies.

        ``total_input`` here is window occupancy: uncached plus cache-read plus
        cache-creation tokens.
        """
        if settings.max_context_tokens <= 0:
            return 0.0
        return self.total_input / settings.max_context_tokens


# ── Core helpers ─────────────────────────────────────────────────────────────


def window_occupancy(usage: Any) -> int:
    """Tokens the input occupies in the context window.

    ``input_tokens`` counts only the uncached part of the prompt; cache reads
    and cache writes fill the window too, so all three buckets are summed.
    """
    return sum(
        int(getattr(usage, name, None) or 0)
        for name in (
            "input_tokens",
            "cache_read_input_tokens",
            "cache_creation_input_tokens",
        )
    )


def track_usage(
    response: Any,
    *,
    category_sizes: dict[str, int] | None = None,
) -> TokenUsage:
    """Extract token counts from an Anthropic ``Message`` response and log them.

    Parameters
    ----------
    response:
        The ``anthropic.types.Message`` (or any object with a ``.usage``
        attribute carrying ``.input_tokens`` / ``.output_tokens`` and,
        optionally, the two cache counters).
    category_sizes:
        Optional dict with any subset of keys ``system``, ``history``,
        ``tools``, ``scratch`` — caller-supplied token estimates. Unknown
        tokens are charged to ``scratch``.

    Returns
    -------
    TokenUsage
        Populated usage object (also logged at INFO when
        ``settings.log_token_categories`` is True).

    Cached tokens are excluded from ``input_tokens`` (the API reports cache reads
    and creations in their own fields), so the two counts do not overlap; see
    :func:`cache_stats` for the cache side.
    """
    usage_attr = getattr(response, "usage", None)
    input_tokens: int = window_occupancy(usage_attr)
    output_tokens: int = int(getattr(usage_attr, "output_tokens", None) or 0)

    cats = dict.fromkeys(_CATEGORIES, 0)
    for key, val in (category_sizes or {}).items():
        if key in cats:
            cats[key] = int(val)

    # Charge any unaccounted input tokens to scratch
    accounted = cats["system"] + cats["history"] + cats["tools"]
    cats["scratch"] = max(0, input_tokens - accounted)

    usage = TokenUsage(
        total_input=input_tokens,
        total_output=output_tokens,
        **cats,
    )

    if settings.log_token_categories:
        log.info(
            "context_budget.usage",
            extra={
                "total_input": usage.total_input,
                "total_output": usage.total_output,
                "system": usage.system,
                "history": usage.history,
                "tools": usage.tools,
                "scratch": usage.scratch,
                "utilisation_pct": round(usage.utilisation * 100, 1),
                "threshold_pct": round(settings.compaction_threshold * 100, 1),
            },
        )

    return usage


@dataclass(frozen=True)
class CacheStats:
    """Prompt-cache accounting for one response (see :func:`cache_stats`)."""

    cache_read: int
    cache_creation: int
    uncached_input: int
    hit_rate: float


def cache_stats(usage: Any) -> CacheStats:
    """Cache read/creation tokens and the cache-hit rate of one response's usage.

    ``hit_rate = cache_read / (cache_read + cache_creation + uncached_input)``,
    where ``uncached_input`` is ``usage.input_tokens`` (the API excludes cached
    tokens from it). The rate is 0.0 when the denominator is 0.

    A prompt whose marked prefix is shorter than the model's minimum cacheable
    length is never cached, so the rate reads 0.0 on real calls: that is the
    measurement, not a bug.

    Fields are read with ``getattr(..., None) or 0``: fakes and older responses
    lack the cache attributes, and the SDK can return ``None`` for them.
    """
    read = getattr(usage, "cache_read_input_tokens", None) or 0
    created = getattr(usage, "cache_creation_input_tokens", None) or 0
    fresh = getattr(usage, "input_tokens", None) or 0
    total = read + created + fresh
    return CacheStats(read, created, fresh, read / total if total else 0.0)


def should_compact(response: Any) -> bool:
    """Return True when the response's window occupancy (uncached + cache-read
    + cache-creation input tokens) crosses the compaction threshold.

    Call this immediately after ``track_usage()``:

        usage = track_usage(response)
        if should_compact(response):
            history = compact_history(history, client, model=model)
    """
    usage = track_usage(response, category_sizes=None)
    triggered = usage.utilisation >= settings.compaction_threshold
    if triggered:
        log.warning(
            "context_budget.compaction_triggered",
            extra={
                "utilisation_pct": round(usage.utilisation * 100, 1),
                "threshold_pct": round(settings.compaction_threshold * 100, 1),
                "max_context_tokens": settings.max_context_tokens,
            },
        )
    return triggered


def _block_ids(msgs: list[dict], block_type: str, key: str) -> set[str]:
    ids: set[str] = set()
    for msg in msgs:
        content = msg.get("content")
        if isinstance(content, list):
            ids.update(
                str(b[key])
                for b in content
                if isinstance(b, dict) and b.get("type") == block_type and key in b
            )
    return ids


def _safe_cut(history: list[dict], cut: int) -> int:
    """Move ``cut`` earlier until the tail holds no orphan ``tool_result``.

    The Messages API rejects a ``tool_result`` whose ``tool_use`` is not in the
    preceding assistant message ("unexpected tool_use_id found in tool_result
    blocks"; see the tool-use docs,
    https://platform.claude.com/docs/en/agents-and-tools/tool-use/handle-tool-calls
    and /troubleshooting-tool-use). Read from the docs, not reproduced against
    the live API. Returns 0 when no safe cut exists.
    """
    while cut > 0:
        tail = history[cut:]
        if _block_ids(tail, "tool_result", "tool_use_id") <= _block_ids(tail, "tool_use", "id"):
            return cut
        cut -= 1
    return 0


def _render_content(content: Any) -> str:
    """Flatten message content to readable text for the summary prompt."""
    if isinstance(content, str):
        return content
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        kind = block.get("type")
        if kind == "text":
            parts.append(str(block.get("text", "")))
        elif kind == "tool_use":
            parts.append(f"[tool call {block.get('name')}({block.get('input')})]")
        elif kind == "tool_result":
            parts.append(f"[tool result: {_render_content(block.get('content', ''))}]")
        else:
            parts.append(f"[{kind} block]")
    return " ".join(parts)


def compact_history(
    history: list[dict],
    client: Any,
    *,
    model: str,
    keep_last_n: int = 2,
) -> list[dict]:
    """Summarise conversation history to reclaim context space.

    Sends the oldest ``len(history) - keep_last_n`` turns to the model for
    summarisation, then replaces them with a single assistant summary message.
    The ``keep_last_n`` most-recent turns are preserved verbatim so the agent
    retains immediate conversational context.

    Parameters
    ----------
    history:
        List of ``{"role": ..., "content": ...}`` dicts (the messages list
        passed to ``messages.create``).
    client:
        An ``anthropic.Anthropic`` or ``anthropic.AsyncAnthropic`` instance
        sourced from ``agents.<name>.model.gateway.get_client()``.
    model:
        Model to use for summarisation (typically the same as the agent model).
    keep_last_n:
        Number of trailing turns to preserve unchanged. Must be >= 1.

    Returns
    -------
    list[dict]
        Compacted history: one summary assistant message + the kept tail turns.
        Returns ``history`` unchanged if it has ``keep_last_n`` turns or fewer.
        The cut moves earlier (so the tail may exceed ``keep_last_n``) to keep
        every ``tool_result`` in the tail with its ``tool_use``.
    """
    keep_last_n = max(1, keep_last_n)
    if len(history) <= keep_last_n:
        return history

    cut = _safe_cut(history, len(history) - keep_last_n)
    if cut == 0:
        # Every cut would strand a tool result; nothing can be summarised safely.
        return history

    to_summarise = history[:cut]
    tail = history[cut:]

    conversation_text = "\n".join(
        f"{msg['role'].upper()}: {_render_content(msg['content'])}" for msg in to_summarise
    )
    # A custom summarisation instruction replaces Anthropic's default one rather
    # than adding to it (compaction docs, "Write your own summarization prompt":
    # https://platform.claude.com/docs/en/build-with-claude/compaction-on-demand#write-your-own-summarization-prompt),
    # so this prompt must itself restate the task, the constraints that must
    # survive, and the output format.
    summary_prompt = (
        "Summarise the following conversation concisely, preserving key decisions, "
        "facts, and open questions. Output only the summary — no preamble.\n\n"
        f"{conversation_text}"
    )

    try:
        summary_messages = [{"role": "user", "content": summary_prompt}]
        # Reserve under the spend cap, settle after (spend/call.py). SpendRefused is an
        # Exception, so a refusal lands in the handler below: history comes back unchanged
        # and no call is made.
        with paid_call(model, "", summary_messages, None, 2048) as call:
            call.mark_sent()
            summary_response = client.messages.create(
                model=model,
                max_tokens=2048,  # thinking shares this budget on current models
                messages=summary_messages,
            )
            call.record(model, getattr(summary_response, "usage", None))
        summary_text = "".join(
            block.text
            for block in summary_response.content
            if getattr(block, "type", None) == "text"
        )
        log.info(
            "context_budget.compacted",
            extra={"turns_summarised": len(to_summarise), "kept": keep_last_n},
        )
    except Exception as exc:
        # Compaction failure must not crash the agent — return history unchanged.
        log.warning(
            "context_budget.compact_failed",
            extra={"error": str(exc)},
        )
        return history

    compacted: list[dict] = [
        {"role": "assistant", "content": f"[Conversation summary]\n{summary_text}"},
        *tail,
    ]
    return compacted


# ── Prompt-caching annotation helper (Anthropic-specific) ─────────────────


def cache_breakpoint(text: str) -> dict:
    """Wrap a stable system-prompt section with Anthropic's cache_control marker.

    Sections annotated with ``cache_control: {"type": "ephemeral"}`` are
    eligible for prompt caching (cache TTL: 5 min; billed at 10 % of base
    input price on cache hit). Mark sections that do NOT change between turns:
    static instructions, tool schemas, large reference documents.

    Do NOT annotate sections that vary per turn (user query, retrieved docs,
    dynamic context) — the cache is keyed on the full prefix up to each
    breakpoint, so a changing prefix invalidates downstream cache entries.

    Anthropic docs: https://docs.anthropic.com/en/docs/build-with-claude/prompt-caching

    Example
    -------
        system = [
            cache_breakpoint(STATIC_INSTRUCTIONS),      # cached
            {"type": "text", "text": dynamic_context},  # NOT cached
        ]
        response = client.messages.create(
            model=model,
            system=system,
            messages=messages,
            ...
        )
    """
    return {
        "type": "text",
        "text": text,
        "cache_control": {"type": "ephemeral"},
    }
