"""Pins what the scaffold's ADK `app.py` reads from google-adk's compaction config.

Findings (google-adk 2.17.1, observed 2026-12-26):
- `App` accepts `events_compaction_config` and keeps it as an `EventsCompactionConfig`.
- `EventsCompactionConfig` defaults every field to None, but an empty config is rejected:
  at least one trigger (sliding-window pair or token-threshold pair) must be set. The
  scaffold sets `compaction_interval`, `overlap_size` and `summarizer` and relies on them
  round-tripping unchanged.
- `LlmEventSummarizer(llm=...)` accepts any `BaseLlm`; no model is called at construction.

Real framework, fake LLM, no network. Run with `make test-learning`.
"""

from __future__ import annotations

import pytest
from google.adk.agents import LlmAgent
from google.adk.apps.app import App, EventsCompactionConfig
from google.adk.apps.llm_event_summarizer import LlmEventSummarizer
from google.adk.models.base_llm import BaseLlm
from pydantic import ValidationError

pytestmark = pytest.mark.learning


class _FakeLlm(BaseLlm):
    model: str = "fake"

    async def generate_content_async(self, llm_request, stream=False):  # pragma: no cover
        raise AssertionError("construction must not call the model")
        yield


def _app() -> tuple[App, LlmEventSummarizer]:
    summarizer = LlmEventSummarizer(llm=_FakeLlm())
    agent = LlmAgent(name="root", model=_FakeLlm())
    app = App(
        name="support_assistant",
        root_agent=agent,
        events_compaction_config=EventsCompactionConfig(
            compaction_interval=10, overlap_size=2, summarizer=summarizer
        ),
    )
    return app, summarizer


def test_app_keeps_the_compaction_fields_the_scaffold_sets():
    app, summarizer = _app()
    cfg = app.events_compaction_config
    assert isinstance(cfg, EventsCompactionConfig)
    assert cfg.compaction_interval == 10
    assert cfg.overlap_size == 2
    assert cfg.summarizer is summarizer


def test_compaction_config_without_a_trigger_is_rejected():
    with pytest.raises(ValidationError, match="compaction trigger"):
        EventsCompactionConfig()
