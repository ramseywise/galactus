"""Batch path for offline evals: submit many requests through the Batches API, collect later.

Not latency-sensitive (a batch can take up to an hour) and billed at about half the
price, so it suits large offline runs that need no repair loop. It is a sibling of
``runner.run_all``, not an ``LLM`` implementation: the port is one call at a time.

The client is a parameter. Only a gateway constructs an Anthropic client (the sdk-factory
rule), so this module never does. Results arrive in any order; they are keyed by
``custom_id``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class BatchNotReadyError(RuntimeError):
    """The batch has not ended; collect again later."""


@dataclass(frozen=True)
class BatchRequest:
    """One request: a unique ``custom_id`` and the ``messages.create`` params."""

    custom_id: str
    params: dict[str, Any]


@dataclass(frozen=True)
class BatchOutcome:
    """One item's result. ``type`` is succeeded / errored / canceled / expired."""

    custom_id: str
    type: str
    text: str = ""


def submit_batch(client: Any, requests: list[BatchRequest]) -> str:
    """Create a batch and return its id.

    The caller must persist the returned id: nothing here stores it, and a lost id
    is a paid batch nobody can collect. ``client.messages.batches.cancel(batch_id)``
    cancels a batch. ``custom_id`` values must be unique (``ValueError`` otherwise); a
    ``custom_id`` the API rejects fails the whole create, with no spend.
    """
    ids = [request.custom_id for request in requests]
    if len(set(ids)) != len(ids):
        raise ValueError("custom_id values must be unique within a batch")
    batch = client.messages.batches.create(
        requests=[{"custom_id": r.custom_id, "params": r.params} for r in requests]
    )
    return batch.id


def collect_batch(client: Any, batch_id: str) -> dict[str, BatchOutcome]:
    """Results of an ended batch, keyed by ``custom_id``.

    Raises ``BatchNotReadyError`` while ``processing_status != "ended"``. A failed item is
    reported as an outcome with its ``type``, never raised.
    """
    batch = client.messages.batches.retrieve(batch_id)
    if batch.processing_status != "ended":
        raise BatchNotReadyError(f"batch {batch_id} is {batch.processing_status}")
    outcomes: dict[str, BatchOutcome] = {}
    for item in client.messages.batches.results(batch_id):
        result = item.result
        text = ""
        if result.type == "succeeded":
            text = "".join(
                block.text
                for block in result.message.content
                if getattr(block, "type", "") == "text"
            )
        outcomes[item.custom_id] = BatchOutcome(item.custom_id, result.type, text)
    return outcomes
