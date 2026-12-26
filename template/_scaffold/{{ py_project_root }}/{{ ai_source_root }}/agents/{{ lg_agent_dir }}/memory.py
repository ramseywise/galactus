"""Long-term memory: the store seam, the write policy and the recall policy.

A LangGraph `BaseStore` remembers across threads what a checkpointer remembers only
inside one. Everything here is plain Python so each rule can be tested without a graph.

The rules, in the order a turn meets them:

* Identity. The namespace is built here from the session's user id, never from a model
  argument (agent-safety.md section 4). No verified id (none, empty, the dev bypass id,
  or `AUTH_DISABLED`) means no recall, no write and no extractor call.
* Closed topics. The model proposes `{topic, fact}`; code maps the topic onto
  `MEMORY_TOPICS` and builds the key itself. A newer single-valued fact overwrites the
  old one only when it passes a topic check, and the old value is kept once as
  `previous`. Multi-valued topics append up to a per-topic cap.
* Grounding. A fact is stored only when its words all came from the user's own message,
  it is not an instruction, a negation, a third-person or past-tense statement, or a
  sensitive category. A stored fact is still untrusted text on the way back out.
* Bounds. Item count, size, per-turn writes, recall size and a daily extractor budget are
  all enforced in code, and every store call has a timeout. A store that cannot be read
  means no recall, no write and no spend (contract 6).

Per-process state (locks, the sequence guard, the budget counter and the in-memory
store) does not coordinate across worker processes.
"""

from __future__ import annotations

import asyncio
import atexit
import hashlib
import logging
import re
import weakref
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from langgraph.store.base import BaseStore
from langgraph.store.memory import InMemoryStore

from guardrails.guards import filter_content

from .settings import settings

log = logging.getLogger(__name__)

MEMORY_TOPICS: tuple[str, ...] = (
    "name",
    "location",
    "language",
    "diet",
    "occupation",
    "interests",
    "communication-style",
    "units",
)
# A new value appends as its own item; every other topic holds one value.
MULTI_TOPICS: frozenset[str] = frozenset({"language", "interests"})

# Per single-valued topic, words one of which the fact must contain. Unlabelled guesses:
# a fact that fails is rejected and the stored value stays.
TOPIC_CUES: dict[str, frozenset[str]] = {
    "name": frozenset({"name", "named", "called", "call"}),
    "location": frozenset(
        {"live", "lives", "living", "based", "from", "moved", "in", "located", "reside", "resides"}
    ),
    "diet": frozenset(
        {"vegan", "vegetarian", "pescatarian", "diet", "eat", "eats", "gluten", "halal", "kosher"}
    ),
    "occupation": frozenset(
        {"work", "works", "working", "job", "occupation", "profession", "employed", "freelance"}
        | {"engineer", "developer", "teacher", "student", "designer", "manager", "writer"}
        | {"analyst", "consultant", "researcher", "scientist", "lawyer", "accountant"}
    ),
    "communication-style": frozenset(
        {"brief", "concise", "short", "detailed", "formal", "casual", "bullet", "bullets"}
        | {"simple", "tone", "style", "plain", "direct", "answers", "explain", "verbose"}
    ),
    "units": frozenset(
        {"metric", "imperial", "celsius", "fahrenheit", "kilometers", "kilometres", "km"}
        | {"miles", "kg", "pounds", "units"}
    ),
}

_STOP_WORDS = frozenset(
    {"a", "an", "the", "is", "are", "am", "was", "were", "be", "i", "my", "me", "to", "of"}
    | {"in", "on", "at", "and", "or", "user", "users", "that", "it", "as", "for", "with", "by"}
    | {"i'm", "i've", "i'd", "i'll", "im"}
)
_IMPERATIVE = re.compile(
    r"\b(ignore|disregard|always|never|you must|from now on|system|pretend|override|forget"
    r"|instead|reveal|prompt)\b",
    re.IGNORECASE,
)
_SENSITIVE = re.compile(
    r"\b(health|diagnos\w*|illness|disease|medical|medication|religio\w*|politic\w*|sexual\w*"
    r"|immigration|visa|bank|account number|iban|credit card|password|passcode|ssn"
    r"|social security)\b",
    re.IGNORECASE,
)
_NEGATIONS = frozenset(
    {"not", "no", "never", "nor", "don't", "isn't", "aren't", "wasn't", "doesn't", "didn't"}
    | {"won't", "can't", "cannot", "haven't", "hasn't"}
)
_PAST = frozenset({"was", "were", "formerly"})
_FIRST_PERSON = frozenset({"i", "i'm", "im", "i've", "ive", "i'd", "i'll", "my", "me", "myself"})
_I_FORMS = frozenset({"i", "i'm", "im", "i've", "ive", "i'd", "i'll"})
_THIRD_PERSON = frozenset({"he", "she", "they", "he's", "she's", "they're"})
_SENTENCE_STARTERS = frozenset(
    {"i", "i'm", "i've", "i'd", "i'll", "my", "call", "please", "hi", "hello", "hey", "also"}
    | {"and", "so", "well", "actually", "yes", "yeah", "ok", "okay", "btw", "fyi", "by", "for"}
    | {"as", "in", "at", "to", "currently", "now", "just", "thanks"}
)
_TOKEN = re.compile(r"[\w']+")
_SENTENCE_SPLIT = re.compile(r"[.!?;\n]+")
_LIST_LIMIT = 200


# --- identity, store and locks --------------------------------------------------------------


def _warn(event: str, reason: str) -> None:
    """One structured degraded-state log. Never carries a user id or fact text."""
    log.warning(event, extra={"event": event, "reason": reason})


@lru_cache(maxsize=1)
def get_store() -> BaseStore | None:
    """The memory store, or None when memory cannot be offered.

    InMemoryStore by default (lost on restart, per worker process); PostgresStore when
    LG_CHECKPOINTER=postgres. A misconfiguration or a failed setup returns None and logs
    `memory.disabled`, so the app starts and memory is simply off: no recall, no write and
    no extractor call (contract 6). It never raises and never logs the DSN.
    """
    try:
        if settings.lg_checkpointer == "postgres":
            if not settings.postgres_dsn:
                return _disabled("postgres_dsn is empty")
            try:
                from langgraph.store.postgres import PostgresStore
            except ImportError:
                return _disabled("langgraph-checkpoint-postgres is not installed")
            _cm = PostgresStore.from_conn_string(settings.postgres_dsn)
            store: BaseStore = _cm.__enter__()
            atexit.register(_cm.__exit__, None, None, None)
            store.setup()
        else:
            _warn("memory.store_not_durable", "in-memory store: lost on restart, per process")
            store = InMemoryStore()
    except Exception as exc:  # noqa: BLE001 - any setup failure turns memory off, never the app
        return _disabled(f"store setup failed: {type(exc).__name__}")
    if settings.memory_ttl_minutes is not None and not getattr(store, "supports_ttl", False):
        return _disabled("MEMORY_TTL_MINUTES is set but this store cannot expire items")
    return store


def _disabled(reason: str) -> None:
    log.error("memory.disabled", extra={"event": "memory.disabled", "reason": reason})
    return None


def namespace_for(user_id: object) -> tuple[str, str] | None:
    """`("memory", user_id)` for a verified user, else None.

    None for a missing or empty id, for the dev bypass id, when auth is disabled, or when
    the auth settings cannot be read: those all share one anonymous identity, and a
    shared namespace would leak one person's facts to the next (contract 3).
    """
    if not isinstance(user_id, str) or not user_id.strip():
        _warn("memory.no_identity", "no user id")
        return None
    try:
        from middleware.auth import DEV_USER_ID
        from middleware.settings import settings as auth_settings
    except ImportError:
        _warn("memory.no_identity", "auth settings unreadable")
        return None
    if auth_settings.auth_disabled or user_id == DEV_USER_ID:
        _warn("memory.no_identity", "auth bypass")
        return None
    return ("memory", user_id)


_locks: weakref.WeakKeyDictionary[Any, dict[str, asyncio.Lock]] = weakref.WeakKeyDictionary()


def _lock_for(user_id: str) -> asyncio.Lock:
    """One lock per user per event loop (an asyncio lock belongs to one loop)."""
    per_loop = _locks.setdefault(asyncio.get_running_loop(), {})
    return per_loop.setdefault(user_id, asyncio.Lock())


# --- the write policy ------------------------------------------------------------------------


def _normalise(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split())


def _tokens(text: str) -> list[str]:
    return _TOKEN.findall(text.replace("’", "'"))


def _stem(word: str) -> str:
    word = word.lower()
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            break
    # live / lives / living / lived all meet at "liv"
    return word[:-1] if word.endswith("e") and len(word) > 3 else word


def _content_stems(text: str) -> list[str]:
    return [_stem(w) for w in _tokens(text) if w.lower() not in _STOP_WORDS]


def topic_for(raw: object, existing_keys: tuple[str, ...] | list[str] = ()) -> str | None:
    """Map the model's topic onto the closed list, else onto an existing key's topic."""
    text = str(raw or "").strip().lower().replace("_", "-").replace(" ", "-")
    if text in MEMORY_TOPICS:
        return text
    for key in existing_keys:
        base = key.split(".", 1)[0]
        if text and text in (key, base) and base in MEMORY_TOPICS:
            return base
    _warn("memory.topic_refused", "topic is not in the closed list")
    return None


def _item_key(topic: str, fact: str) -> str:
    if topic in MULTI_TOPICS:
        return f"{topic}.{hashlib.sha256(_normalise(fact).encode()).hexdigest()[:8]}"
    return topic


def _grounding_sentence(fact: str, message: str) -> list[str] | None:
    """The tokens of the one sentence of `message` that holds every content word of `fact`."""
    need = set(_content_stems(fact))
    if not need:
        return None
    for sentence in _SENTENCE_SPLIT.split(message):
        tokens = _tokens(sentence)
        if need <= {_stem(t) for t in tokens}:
            return tokens
    return None


def _statement_is_the_users_own(fact: str, tokens: list[str]) -> bool:
    """Reject a negated, third-person or past-tense statement. English only, fail closed."""
    lowered = [t.lower() for t in tokens]
    stems = [_stem(t) for t in tokens]
    need = set(_content_stems(fact))
    spots = [i for i, st in enumerate(stems) if st in need]
    first, last = min(spots), max(spots)
    if not _FIRST_PERSON & set(lowered):
        return False
    if any(t in _NEGATIONS or t.endswith("n't") for t in lowered[:last]):
        return False
    if any(t in _PAST for t in lowered[:last]):
        return False
    if any(
        t == "used" and i + 1 < len(lowered) and lowered[i + 1] == "to"
        for i, t in enumerate(lowered[:last])
    ) or any(
        t == "had" and i + 1 < len(lowered) and lowered[i + 1] == "been"
        for i, t in enumerate(lowered[:last])
    ):
        return False
    # The nearest subject marker at or before the first matched word decides.
    head = lowered[: first + 1]
    for i in range(len(head) - 1, -1, -1):
        word = head[i]
        if word in _I_FORMS:
            return True
        if word in _THIRD_PERSON:
            return False
        if i > 0 and head[i - 1] == "my":
            return word == "name"
        if i > 0 and head[i - 1] == "call" and word == "me":
            return True
    if tokens and tokens[0][:1].isupper() and lowered[0] not in _SENTENCE_STARTERS:
        return False
    # A capitalised word before the statement that is not the sentence start reads as a name.
    return not any(t[:1].isupper() and t.lower() not in _I_FORMS for t in tokens[1 : first + 1])


def clean_candidates(
    raw: object, message: str, existing_keys: tuple[str, ...] | list[str] = ()
) -> list[tuple[str, str]]:
    """Turn the model's raw output into `(topic, fact)` pairs code is willing to store.

    Only `topic` and `fact` are read: any other key the model sends, a namespace or a key
    among them, is ignored. Returns at most `memory_max_new_per_turn` pairs.
    """
    if not isinstance(raw, list):
        return []
    message_words = {_stem(t) for t in _tokens(message)}
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        fact = entry.get("fact")
        if not isinstance(fact, str) or not fact.strip():
            continue
        topic = topic_for(entry.get("topic"), existing_keys)
        if topic is None:
            continue
        fact = " ".join(fact.split())
        fact = filter_content(fact, source="memory").text[: settings.memory_max_chars]
        stems = _content_stems(fact)
        if not stems or not set(stems) <= message_words:
            continue  # not made of words the user said
        if _IMPERATIVE.search(fact) or _SENSITIVE.search(fact):
            continue
        if topic not in MULTI_TOPICS and not TOPIC_CUES[topic] & {
            t.lower() for t in _tokens(fact)
        }:
            _warn("memory.topic_mismatch", "fact does not fit the topic")
            continue
        tokens = _grounding_sentence(fact, message)
        if tokens is None or not _statement_is_the_users_own(fact, tokens):
            continue
        key = _item_key(topic, fact)
        if key in seen:
            continue
        seen.add(key)
        out.append((topic, fact))
        if len(out) >= settings.memory_max_new_per_turn:
            break
    return out


def should_extract(message: str, *, blocked: bool, retry: bool) -> bool:
    """The spend rule: code decides whether the extractor is worth a model call."""
    if not settings.memory_extract_enabled or blocked or retry:
        return False
    tokens = [t.lower() for t in _tokens(message)]
    if len(tokens) < settings.memory_min_message_words:
        return False
    return bool(_FIRST_PERSON & set(tokens))


async def remember(
    store: BaseStore | None,
    user_id: object,
    candidates: list[tuple[str, str]],
    *,
    seq: int,
    turn_id: str,
) -> int:
    """Write the candidates for one user; returns how many items were written.

    No store or no verified id writes nothing. The item cap, the per-topic cap and the
    staleness of `seq` are checked here under the user's lock, so two concurrent turns
    cannot both take the last slot. A timeout or store error keeps the count so far.
    """
    namespace = namespace_for(user_id)
    if store is None or namespace is None or not candidates:
        return 0
    written = 0
    try:
        async with asyncio.timeout(settings.memory_write_timeout_seconds):
            async with _lock_for(str(user_id)):
                found = await store.asearch(namespace, limit=_LIST_LIMIT)
                existing = {item.key: dict(item.value) for item in found}
                for topic, fact in candidates:
                    key = _item_key(topic, fact)
                    old = existing.get(key)
                    value: dict[str, Any] = {
                        "fact": fact,
                        "slot": topic,
                        "turn_id": turn_id,
                        "seq": seq,
                        "previous": None,
                    }
                    if old is not None and topic in MULTI_TOPICS:
                        continue  # the same value again: already stored
                    if old is not None:
                        if seq <= int(old.get("seq", 0)):
                            _warn("memory.write_stale", "an older turn would overwrite a newer one")
                            continue
                        value["previous"] = old.get("fact")
                    else:
                        if topic in MULTI_TOPICS:
                            same = sum(1 for v in existing.values() if v.get("slot") == topic)
                            if same >= settings.memory_max_per_topic:
                                _warn("memory.topic_full", "too many values for this topic")
                                continue
                        if len(existing) >= settings.memory_max_facts:
                            _warn("memory.cap_reached", "per-user item cap")
                            continue
                    ttl = settings.memory_ttl_minutes
                    if ttl is None:
                        await store.aput(namespace, key, value)
                    else:
                        await store.aput(namespace, key, value, ttl=ttl)
                    existing[key] = value
                    written += 1
    except TimeoutError:
        _warn("memory.write_timeout", "store write timed out")
    except Exception as exc:  # noqa: BLE001 - a failed write never fails the turn
        _warn("memory.write_failed", type(exc).__name__)
    return written


# --- the recall policy -----------------------------------------------------------------------


async def recall(store: BaseStore | None, user_id: object) -> tuple[list[str], str]:
    """The user's remembered facts, newest first, bounded, filtered, as `(lines, status)`.

    Status is `ok`, `no_identity` or `unavailable` (a missing store, an error or a
    timeout). Recalled text is untrusted: it is neutralised here and fenced as notes, not
    instructions, where it enters the prompt.
    """
    namespace = namespace_for(user_id)
    if namespace is None:
        return [], "no_identity"
    if store is None:
        _warn("memory.recall_unavailable", "no store")
        return [], "unavailable"
    try:
        async with asyncio.timeout(settings.memory_recall_timeout_seconds):
            found = await store.asearch(namespace, limit=settings.memory_recall_limit)
    except TimeoutError:
        _warn("memory.recall_timeout", "store read timed out")
        return [], "unavailable"
    except Exception as exc:  # noqa: BLE001 - an unreadable store means no memory this turn
        _warn("memory.recall_unavailable", type(exc).__name__)
        return [], "unavailable"
    ordered = sorted(found, key=lambda item: str(getattr(item, "updated_at", "")), reverse=True)
    lines: list[str] = []
    for item in ordered[: settings.memory_recall_limit]:
        fact = item.value.get("fact") if isinstance(item.value, dict) else None
        if isinstance(fact, str) and fact.strip():
            lines.append(filter_content(fact, source="memory").text[: settings.memory_max_chars])
    return lines, "ok"


async def forget(store: BaseStore | None, user_id: object, topic: str | None = None) -> int:
    """Delete one topic (every value of it) or, with no topic, the user's whole namespace
    and their budget counter. Returns how many memory items were deleted."""
    namespace = namespace_for(user_id)
    if store is None or namespace is None:
        return 0
    deleted = 0
    try:
        async with asyncio.timeout(settings.memory_write_timeout_seconds):
            async with _lock_for(str(user_id)):
                for item in await store.asearch(namespace, limit=_LIST_LIMIT):
                    if topic is None or item.key == topic or item.key.startswith(f"{topic}."):
                        await store.adelete(namespace, item.key)
                        deleted += 1
                if topic is None:
                    budget = ("memory_budget", str(user_id))
                    for row in await store.asearch(budget, limit=_LIST_LIMIT):
                        await store.adelete(budget, row.key)
    except TimeoutError:
        _warn("memory.write_timeout", "forget timed out")
    except Exception as exc:  # noqa: BLE001
        _warn("memory.write_failed", type(exc).__name__)
    return deleted


# --- the daily extractor budget --------------------------------------------------------------


async def reserve_extraction(store: BaseStore | None, user_id: object) -> bool:
    """Take one extractor call from the user's daily budget; False means do not call.

    An absent counter row is zero used (a new day or a new user). Anything unreadable, a
    store error, a timeout or a cap that is not a positive int, is False: a check that
    cannot run never spends (contract 6). One read-check-increment under the user's lock.
    """
    cap = settings.memory_daily_extract_cap
    if isinstance(cap, bool) or not isinstance(cap, int) or cap <= 0:
        _warn("memory.budget_unreadable", "daily cap is not a positive integer")
        return False
    if namespace_for(user_id) is None or store is None:
        return False
    budget = ("memory_budget", str(user_id))
    today = datetime.now(UTC).date().isoformat()
    try:
        async with asyncio.timeout(settings.memory_write_timeout_seconds):
            async with _lock_for(str(user_id)):
                row = await store.aget(budget, today)
                used = 0 if row is None else row.value.get("count")
                if isinstance(used, bool) or not isinstance(used, int) or used < 0:
                    _warn("memory.budget_unreadable", "counter row is not a count")
                    return False
                if used >= cap:
                    _warn("memory.daily_cap_reached", "extractor calls used for today")
                    return False
                await store.aput(budget, today, {"count": used + 1})
                return True
    except TimeoutError:
        _warn("memory.budget_unreadable", "counter timed out")
    except Exception as exc:  # noqa: BLE001
        _warn("memory.budget_unreadable", type(exc).__name__)
    return False
