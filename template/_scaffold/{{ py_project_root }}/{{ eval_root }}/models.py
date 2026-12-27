"""Data models for the interaction-eval suite (graders/heuristic + graders/judges).

Distinct from the retrieval golden-QA models in pipelines/run.py — retrieval
grades search quality against a golden set; interaction evals grade recorded
assistant conversations (escalation, friction, intent, language) with paired
heuristic flags and LLM-judge scores.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class EvalInteraction(BaseModel):
    """One recorded user↔assistant exchange to grade.

    Optional fields activate individual metrics — an interaction with no
    ``expected_intent`` simply isn't graded for intent. Loaded from JSONL;
    see data/evals/interactions_sample.jsonl for the shape.
    """

    id: str
    query: str
    response: str

    # intent: what the system routed/classified vs. what it should have
    routed_to: str | None = None
    expected_intent: str | None = None

    # escalation: did the assistant hand off, and should it have
    escalated: bool | None = None
    escalation_expected: bool | None = None

    # language: expected response language (BCP47-ish short code, e.g. "en")
    expected_language: str | None = None

    latency_ms: float | None = None

    # usage: filled from the gateway's last_usage() by whatever records the
    # interaction; all None for older records, which still load.
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    ttft_ms: float | None = None
    tokens_per_second: float | None = None

    metadata: dict[str, Any] = Field(default_factory=dict)


class GraderResult(BaseModel):
    interaction_id: str
    metric: str
    grader: str  # "heuristic" | "judge"
    is_correct: bool
    score: float
    reasoning: str = ""
    dimensions: dict[str, float] = Field(default_factory=dict)
    # Which judge produced this grade. A score is only comparable to another
    # score from the same judge, so the record carries it. All None for
    # heuristic graders and for records written before these fields existed.
    judge_model: str | None = None  # the alias requested
    judge_model_served: str | None = None  # response.model: the snapshot that answered
    judge_version: str | None = None  # short hash of system prompt + model id
    # None = the model default; no temperature is sent (current models reject
    # the parameter), so there is no value to record. Never write 0 here.
    judge_temperature: float | None = None


class MetricSummary(BaseModel):
    metric: str
    n_heuristic: int
    n_judge: int
    heuristic_pass_rate: float | None = None
    judge_pass_rate: float | None = None
    judge_mean_score: float | None = None


class UsageRow(BaseModel):
    id: str
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_creation_tokens: int | None = None
    hit_rate: float | None = None
    ttft_ms: float | None = None
    tokens_per_second: float | None = None
    cost_usd: float | None = None  # None = "no price", never 0


class Percentile(BaseModel):
    """Nearest-rank percentile over the non-None values: ``n`` of ``of`` rows."""

    value: float | None = None
    n: int = 0
    of: int = 0


class UsageSummary(BaseModel):
    rows: list[UsageRow]
    n_with_usage: int
    n_interactions: int = 0  # all interactions given, with or without usage
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_creation_tokens: int = 0
    hit_rate: float | None = None
    cost_usd_total: float | None = None  # sum of priced rows only; see n_unpriced
    n_unpriced: int = 0
    ttft_p50: Percentile = Field(default_factory=Percentile)
    ttft_p95: Percentile = Field(default_factory=Percentile)
    tps_p50: Percentile = Field(default_factory=Percentile)
    tps_p95: Percentile = Field(default_factory=Percentile)
    prices_as_of: str | None = None


class InteractionReport(BaseModel):
    generated_at: str
    n_interactions: int
    judges_ran: bool
    # judge calls that returned no verdict (API or parse error): not a pass, not a fail
    judge_abstained: int = 0
    redaction_applied: bool
    summaries: list[MetricSummary]
    usage: UsageSummary | None = None
