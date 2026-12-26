"""Strict checkpoint deserialisation, shared by every checkpointer factory.

LangGraph's default serialiser is permissive: a stored msgpack constructor names a module
and a callable, and loading imports and calls it, so anyone who can write a checkpoint row
can run code in the process. Strict mode loads only LangGraph's own safe types plus the
ones listed here. A type left off the list does NOT fail: it loads as plain data (a dict),
so register every state type a factory's graph keeps, and keep the completeness test green.

Never fall back to the permissive default when this cannot be built (contract 6): let the
import or the call raise.
"""

from __future__ import annotations

from typing import Any

from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer


def strict_serde(*state_types: type) -> JsonPlusSerializer:
    """A serialiser that loads only the safe set plus `state_types` (classes)."""
    return JsonPlusSerializer(allowed_msgpack_modules=list(state_types))


def harden(saver: Any, *state_types: type) -> Any:
    """Swap `saver`'s serialiser for the strict one and return the saver.

    PostgresSaver.from_conn_string takes no serde argument, and every read and write goes
    through `saver.serde`, so assigning it is what takes effect (tested on a real
    PostgresSaver object, no connection used).
    """
    saver.serde = strict_serde(*state_types)
    return saver
