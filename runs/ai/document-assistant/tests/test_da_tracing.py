"""`span`: start and done on a clean exit, start only on a raise, five versions on each."""

from __future__ import annotations

import pytest
import structlog
from document_assistant.tracing import TraceVersions, span

VERSIONS = TraceVersions(model="m1", prompt="p1", extractor="e1", index="i1", tool_schema="t1")
BOUND = {
    "model_version": "m1",
    "prompt_version": "p1",
    "extractor_version": "e1",
    "index_version": "i1",
    "tool_schema_version": "t1",
}


def test_a_clean_span_logs_start_and_done_with_all_five_versions() -> None:
    with structlog.testing.capture_logs() as logs, span("call_model", VERSIONS):
        pass
    assert [entry["event"] for entry in logs] == ["graph.call_model.start", "graph.call_model.done"]
    for entry in logs:
        assert entry["node"] == "call_model"
        assert BOUND.items() <= entry.items()


def test_a_span_that_raises_logs_start_and_no_done() -> None:
    with structlog.testing.capture_logs() as logs, pytest.raises(RuntimeError), span("x", VERSIONS):
        raise RuntimeError("boom")
    assert [entry["event"] for entry in logs] == ["graph.x.start"]
