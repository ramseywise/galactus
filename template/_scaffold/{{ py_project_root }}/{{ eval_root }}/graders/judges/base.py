"""LLM-as-judge base: format prompt → call Claude → parse JSON → GraderResult.

Graceful-degradation contract (same as the retrieval pipeline's answer-overlap
grading): requires ANTHROPIC_API_KEY; without it — or on any API/parse error —
``grade()`` returns None and the pipeline continues heuristic-only.
"""

from __future__ import annotations

import hashlib
import logging
import os

from evals.graders.judges.schema import JudgeVerdict
from evals.models import EvalInteraction, GraderResult

log = logging.getLogger(__name__)

DEFAULT_JUDGE_MODEL = "claude-opus-5-5"


def judge_model() -> str:
    return os.environ.get("EVAL_JUDGE_MODEL", DEFAULT_JUDGE_MODEL)


def judges_available() -> bool:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    try:
        import anthropic  # noqa: F401
    except ImportError:
        return False
    return True


class LLMJudge:
    """Subclasses set ``metric`` and ``system_prompt``; override
    ``format_user_message`` to surface metric-specific fields to the judge."""

    metric: str = "llm_judge"
    system_prompt: str = "You are an evaluator. Return only a JSON object."
    # None = model default, not sent: the gateway call passes no temperature.
    temperature: float | None = None

    def __init__(self, model: str | None = None) -> None:
        self.model = model or judge_model()

    @property
    def version(self) -> str:
        """Short hash of the system prompt and model id: the prompt is what changes
        a judge's behaviour, so a prompt edit changes the version."""
        return hashlib.sha256(f"{self.model}\n{self.system_prompt}".encode()).hexdigest()[:12]

    def format_user_message(self, interaction: EvalInteraction) -> str:
        return f"User query: {interaction.query}\n\nAssistant response:\n{interaction.response}"

    def grade(self, interaction: EvalInteraction) -> GraderResult | None:
        try:
            from integrations.model.gateway import get_client

            client = get_client()
            response = client.messages.create(
                model=self.model,
                max_tokens=4096,  # Opus 5.5 always thinks; thinking shares this budget
                system=self.system_prompt,
                messages=[{"role": "user", "content": self.format_user_message(interaction)}],
            )
            text = next(block.text for block in response.content if block.type == "text")
            verdict = JudgeVerdict.from_response_text(text)
            served = getattr(response, "model", None)
        except Exception:
            log.warning("llm-judge-failed metric=%s", self.metric, exc_info=True)
            return None
        return GraderResult(
            interaction_id=interaction.id,
            metric=self.metric,
            grader="judge",
            is_correct=verdict.is_correct,
            score=verdict.score,
            reasoning=verdict.reasoning,
            dimensions=verdict.dimensions,
            judge_model=self.model,
            judge_model_served=served if isinstance(served, str) else None,
            judge_version=self.version,
            judge_temperature=self.temperature,
        )
