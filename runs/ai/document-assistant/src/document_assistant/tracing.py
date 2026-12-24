"""Structlog spans for graph nodes: `graph.<node>.start` and `graph.<node>.done`.

Every span carries the five versions a trace needs to be reproduced. Nothing here takes a
credential, and the gateway is not imported (tracing sits below it in the layer order).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import structlog
from pydantic import BaseModel, ConfigDict


class TraceVersions(BaseModel):
    """The versions recorded on every span."""

    model_config = ConfigDict(frozen=True)

    model: str
    prompt: str
    extractor: str
    index: str
    tool_schema: str


@contextmanager
def span(node: str, versions: TraceVersions) -> Iterator[None]:
    """Emit `graph.<node>.start` on entry and `graph.<node>.done` on a clean exit.

    A span that raises logs no `.done`: a start with no done is the signal.
    """
    log = structlog.get_logger("document_assistant.graph").bind(
        node=node,
        model_version=versions.model,
        prompt_version=versions.prompt,
        extractor_version=versions.extractor,
        index_version=versions.index,
        tool_schema_version=versions.tool_schema,
    )
    log.info(f"graph.{node}.start")
    yield
    log.info(f"graph.{node}.done")
