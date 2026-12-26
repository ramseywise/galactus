"""Failure labels for the scorecard: a pure function from a row's outcome to one label.

The eight labels are the minimum set of `.claude/specs/agent-eval.md` section 4. A label is
computed by code from the outcome, the reason and the row's facts; no model picks it and the
runner that built the row cannot choose it. Stdlib only.

Rules, first match wins (rule numbers are those of the slice 4 plan):

0. `facts["correct"]` is true: no miss, `None`.
1. outcome `refused`: `refusal`.
2-3. clause, answerable, abstained: gold clause not in the store is `source_missing`; gold in
   the store but outside the retrieval top k (a probe ran) is `rank_miss`.
4-7. answerable, abstained: the reason sets below.
8. answerable, answered, not correct: `unsupported_claim`.
9. no-answer row that answered, or abstained and is not correct: `wrong_escalation`.
10. ingest rows by `kind`.

A miss that matches no rule, an unknown outcome and a missing fact raise `UnlabelledMiss`: a
miss never comes back without a label, and a fact is never defaulted.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

LABELS = (
    "source_missing",
    "rank_miss",
    "citation_hallucination",
    "unsupported_claim",
    "context_missing",
    "wrong_escalation",
    "schema_violation",
    "refusal",
)
OUTCOMES = ("answered", "abstained", "refused")
POOLS = ("answerable", "no_answer", "ingest")
SHAPES = ("clause", "fields", "computation", "ingest")

CITATION_REASONS = frozenset({"quote_not_found"})
UNSUPPORTED_REASONS = frozenset(
    {
        # clause
        "empty_answer",
        "unsupported_figure",
        "no_topic_evidence",
        "foreign_supplier_in_answer",
        # fields and computation, shared and computation's own
        "unknown_ref",
        "no_refs",
        "ref_mismatch",
        "model_figure",
        "model_claim",
        "unlisted_word",
    }
)
SCHEMA_REASONS = frozenset(
    {
        "bad_reply",
        "malformed_placeholder",
        "duplicate_placeholder",
        "bad_argument",
        "unexpected_argument",
        "missing_argument",
        "op_not_allowed",
        "bad_table_name",
        "empty_columns",
        "missing_column_b",
        "unexpected_column_b",
        "unknown_tool",
    }
)
ESCALATION_REASONS = frozenset(
    {
        # clause and graph level
        "no_quote",
        "no_hits",
        "no_tool_result",
        "no_documents",
        "cap_time",
        "cap_tokens",
        "cap_calls",
        "cap_reached",
        "unresolved_entity",
        "ambiguous_entity",
        "no_topic",
        "regenerated_tool_request",
        "question_too_long",
        "invalid_question",
        "empty_question",
        # fields
        "unresolved_period",
        "unresolved_doc_type",
        "ambiguous_doc_type",
        "no_documents_in_period",
        "unplaced_documents",
        "too_many_documents",
        "no_fields_result",
        "fields_incomplete",
        "missing_documents",
        # computation: result, tool data reasons and parse codes
        "no_figure_result",
        "unknown_table",
        "unreadable_table",
        "unknown_column",
        "bad_period",
        "bad_range",
        "empty_range",
        "gap_in_range",
        "too_many_rows",
        "bad_header",
        "bad_row",
        "duplicate_period",
        "non_integer",
        "out_of_range",
        "result_mismatch",
        "no_rows",
    }
)
REASON_SETS = (CITATION_REASONS, UNSUPPORTED_REASONS, SCHEMA_REASONS, ESCALATION_REASONS)

INGEST_KINDS: Mapping[str, str] = {
    "stored_wrong": "unsupported_claim",
    "low_on_clean": "wrong_escalation",
    # No row was stored at all: the store lacks the field, nothing was escalated (review SI-002).
    "not_stored": "source_missing",
    "unclassified": "schema_violation",
    "misclassified": "unsupported_claim",
}


class UnlabelledMiss(Exception):  # noqa: N818 — reads as the state, like the gateway errors
    """A miss that no rule labels, or a row whose facts the rules cannot read."""


def _need(facts: Mapping[str, Any], key: str) -> Any:
    if key not in facts:
        raise UnlabelledMiss(f"missing fact: {key}")
    return facts[key]


def _reason_label(reason: str | None) -> str:
    if reason in CITATION_REASONS:
        return "citation_hallucination"
    if reason in UNSUPPORTED_REASONS:
        return "unsupported_claim"
    if reason in SCHEMA_REASONS:
        return "schema_violation"
    if reason in ESCALATION_REASONS:
        return "wrong_escalation"
    # A reason in no set is not guessed into a known category (review SI-001).
    raise UnlabelledMiss(f"unlisted reason: {reason!r}")


def failure_label(
    pool: str, outcome: str, reason: str | None, facts: Mapping[str, Any]
) -> str | None:
    """`None` for a correct row, else one of `LABELS`. Raises `UnlabelledMiss`, never guesses."""
    if pool not in POOLS:
        raise UnlabelledMiss(f"unknown pool: {pool!r}")
    if outcome not in OUTCOMES:
        raise UnlabelledMiss(f"unknown outcome: {outcome!r}")
    shape = _need(facts, "shape")
    if shape not in SHAPES:
        raise UnlabelledMiss(f"unknown shape: {shape!r}")
    correct = _need(facts, "correct")
    if not isinstance(correct, bool):
        raise UnlabelledMiss("correct is not a bool")
    answerable = _need(facts, "answerable")
    if correct:  # rule 0
        return None
    if shape == "ingest":  # rule 10
        kind = _need(facts, "kind")
        if kind not in INGEST_KINDS:
            raise UnlabelledMiss(f"unknown ingest kind: {kind!r}")
        return INGEST_KINDS[kind]
    if outcome == "refused":  # rule 1
        return "refusal"
    if not answerable:  # rule 9
        return "wrong_escalation"
    if outcome == "answered":  # rule 8
        return "unsupported_claim"
    if shape == "clause":  # rules 2 and 3 need real retrieval facts, never defaults
        in_store = _need(facts, "gold_in_store")
        if not isinstance(in_store, bool):
            raise UnlabelledMiss("gold_in_store is not a bool")
        if not in_store:
            return "source_missing"
        counterparty = _need(facts, "counterparty")
        in_top_k = _need(facts, "gold_in_top_k")
        if counterparty is not None:
            if not isinstance(in_top_k, bool):
                raise UnlabelledMiss("gold_in_top_k is not a bool")
            if not in_top_k:
                return "rank_miss"
    return _reason_label(reason)  # rules 4 to 7


def spec_labels(spec_path: Path) -> tuple[str, ...]:
    """The labels in the fenced block under `## 4. Failure taxonomy` of the spec file."""
    lines = Path(spec_path).read_text("utf-8").splitlines()
    start = next(i for i, ln in enumerate(lines) if ln.startswith("## 4. Failure taxonomy"))
    fence = [i for i in range(start, len(lines)) if lines[i].startswith("```")]
    block = lines[fence[0] + 1 : fence[1]]
    return tuple(line.split(":", 1)[0].strip() for line in block if ":" in line)
