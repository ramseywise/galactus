"""Outage-gate tests: query-line parsing, log-row matching and `gate_failures`."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import eval_sidecar as es

START = datetime(2026, 1, 1, 0, 0, 0, tzinfo=UTC)
END = datetime(2026, 1, 1, 0, 0, 10, tzinfo=UTC)
INSIDE = "2026-01-01T00:00:05+00:00"
OUTSIDE = "2026-01-01T00:05:00+00:00"
RESP = SimpleNamespace(transcript="", retries=0, input_tokens=1, output_tokens=1)


def row(query: str = "q", n: int = 3, **extra: object) -> dict:
    base = {
        "ts": INSIDE,
        "tool": "search_wiki",
        "query": query,
        "domain": "course",
        "n_results": n,
        "degraded": [],
    }
    return base | extra


def sidecar(arm: str = "grounded", rows: list | None = None, degraded: bool = False) -> es.Sidecar:
    sc = es.build_sidecar("c1", arm, "run1", RESP, (START, END), rows or [], "out", [])
    return es.Sidecar(**{**sc.__dict__, "degraded": degraded})


def output(*bullets: str) -> str:
    return (
        "### Findings\nx\n\n### Course grounding\n"
        + "\n".join(bullets)
        + "\n\n### Recommendation\ny\n"
    )


LINE = "- query: `q` (domain=course) → 3 hits"
GOOD = output(LINE, "  - used: course/a/notes/01-x")


def fails(out: str, sc: es.Sidecar, transcript: str | None = "tool call log") -> list[str]:
    return es.gate_failures("c1", out, transcript, sc)


# --- parsing ---------------------------------------------------------------


def test_parse_reads_the_skills_own_template_lines() -> None:
    text = output(
        "- query: `retrieval eval` (domain=course) → 3 hits",
        "  - used: course/generative-ai/notes/01-rag",
        "- query: `agent loops` (domain=course) → 0 hits — no course coverage for loops",
        "- query: `one` (domain=docs) → 1 hit",
    )
    lines, malformed = es.parse_query_lines(text)
    assert malformed == []
    assert lines == [
        es.QueryLine("retrieval eval", "course", 3),
        es.QueryLine("agent loops", "course", 0),
        es.QueryLine("one", "docs", 1),
    ]


def test_parse_accepts_the_bare_template_forms() -> None:
    lines, malformed = es.parse_query_lines(output("- query: `x y` (domain=course) → 0 hits"))
    assert lines == [es.QueryLine("x y", "course", 0)] and malformed == []
    lines, _ = es.parse_query_lines(output("- query: `z` (domain=course) → 1 hit"))
    assert lines == [es.QueryLine("z", "course", 1)]


def test_librarian_unavailable_line_is_not_a_query_line() -> None:
    lines, malformed = es.parse_query_lines(output("Librarian: unavailable — connection refused"))
    assert lines == [] and malformed == []


@pytest.mark.parametrize(
    "bullet",
    [
        "- query: `x` (domain=course) -> 3 hits",
        "- query: x (domain=course) → 3 hits",
        "- query: `x` → 3 hits",
    ],
)
def test_malformed_bullets_are_reported_not_dropped(bullet: str) -> None:
    lines, malformed = es.parse_query_lines(output(bullet))
    assert lines == [] and malformed == [bullet]
    sc = sidecar(rows=[row("x")])
    assert any(f.startswith("malformed query line") for f in fails(output(bullet), sc))


def test_query_lines_outside_the_section_are_ignored() -> None:
    assert es.parse_query_lines("### Findings\n" + LINE + "\n") == ([], [])


# --- the gates -------------------------------------------------------------


def test_one_line_and_one_exact_row_pass() -> None:
    assert fails(GOOD, sidecar(rows=[row()])) == []


def test_zero_hit_course_query_fails_even_with_a_matching_row() -> None:
    out = output("- query: `q` (domain=course) → 0 hits")
    assert fails(out, sidecar(rows=[row(n=0)])) == ["zero-hit course query: q"]


def test_zero_hit_line_with_no_row_reports_both() -> None:
    out = output("- query: `q` (domain=course) → 0 hits")
    assert fails(out, sidecar()) == [
        "zero-hit course query: q",
        "query line without a retrieval-log row: q",
    ]


def test_zero_hit_in_another_domain_is_not_gate_one() -> None:
    out = output("- query: `q` (domain=docs) → 0 hits")
    got = fails(out, sidecar(rows=[row(n=0, domain="docs")]))
    assert got == []


def test_a_line_with_no_row_is_the_fa_002_failure() -> None:
    assert fails(GOOD, sidecar()) == ["query line without a retrieval-log row: q"]


def test_the_models_figure_disagreeing_with_the_log_fails() -> None:
    out = output("- query: `q` (domain=course) → 5 hits")
    assert fails(out, sidecar(rows=[row(n=2)])) == ["query line without a retrieval-log row: q"]


def test_a_zero_claim_against_a_three_row_reports_both_reasons() -> None:
    out = output("- query: `q` (domain=course) → 0 hits")
    assert fails(out, sidecar(rows=[row(n=3)])) == [
        "zero-hit course query: q",
        "query line without a retrieval-log row: q",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        row(n=4),
        row(domain="docs"),
        row(query="r"),
        row(tool="read_page"),
        row(ts=OUTSIDE),
    ],
)
def test_near_miss_rows_do_not_match(bad: dict) -> None:
    got = fails(GOOD, sidecar(rows=[bad]))
    assert "query line without a retrieval-log row: q" in got


def test_a_row_missing_a_field_matches_nothing() -> None:
    bad = row()
    del bad["query"]
    assert "query line without a retrieval-log row: q" in fails(GOOD, sidecar(rows=[bad]))


def test_matching_is_one_to_one() -> None:
    two = output(LINE, LINE)
    assert fails(two, sidecar(rows=[row()])) == ["query line without a retrieval-log row: q"]
    assert fails(two, sidecar(rows=[row(), row()])) == []


def test_matching_uses_the_window_given() -> None:
    _, unmatched = es.match_log_rows(
        [es.QueryLine("q", "course", 3)], [row(ts=OUTSIDE)], START, END
    )
    assert len(unmatched) == 1
    matched, unmatched = es.match_log_rows([es.QueryLine("q", "course", 3)], [row()], START, END)
    assert len(matched) == 1 and unmatched == []


def test_degraded_banner_in_the_transcript_fails() -> None:
    sc = sidecar(rows=[row()])
    banner = "**DEGRADED RETRIEVAL** — the search index is behind"
    assert "DEGRADED retrieval" in fails(GOOD, sc, banner)
    assert "DEGRADED retrieval" not in fails(GOOD, sc, "DEGRADED")


def test_a_degraded_row_that_matches_no_line_still_fails() -> None:
    stray = row("stray", degraded=["stale_index"])
    assert "DEGRADED retrieval" in fails(GOOD, sidecar(rows=[row(), stray]))


def test_a_degraded_row_that_matched_also_fails() -> None:
    assert "DEGRADED retrieval" in fails(GOOD, sidecar(rows=[row(degraded=["stale_index"])]))


def test_the_sidecars_own_degraded_flag_fails() -> None:
    assert "DEGRADED retrieval" in fails(GOOD, sidecar(rows=[row()], degraded=True))


UNAVAILABLE = output("Librarian: unavailable — connection refused")


def test_unavailable_in_a_grounded_case_fails() -> None:
    assert "grounded case without retrieval" in fails(UNAVAILABLE, sidecar())


def test_unavailable_in_a_no_grounding_case_is_fine() -> None:
    assert fails(UNAVAILABLE, sidecar(arm="no-grounding")) == []


def test_a_grounded_case_with_no_query_line_fails() -> None:
    assert "grounded case without retrieval" in fails("### Findings\nx\n", sidecar())


def test_a_baseline_case_with_a_query_line_is_an_arm_leak() -> None:
    got = fails(GOOD, sidecar(arm="baseline"))
    assert "retrieval evidence in an arm that cannot retrieve" in got


def test_a_no_grounding_case_with_an_in_window_row_is_an_arm_leak() -> None:
    sc = sidecar(arm="no-grounding", rows=[row()])
    assert "retrieval evidence in an arm that cannot retrieve" in fails("plain\n", sc)


def test_a_row_outside_the_window_is_not_an_arm_leak() -> None:
    sc = sidecar(arm="no-grounding", rows=[row(ts=OUTSIDE)])
    assert fails("plain\n", sc) == []


def test_naive_untimed_or_foreign_rows_fail() -> None:
    for bad in (row(ts="2026-01-01T00:00:05"), row(ts="garbage")):
        assert "foreign or untimed log row" in fails(GOOD, sidecar(rows=[bad]))
    assert "foreign or untimed log row" in fails(GOOD, sidecar(rows=[row(caller="someone-else")]))
    assert fails(GOOD, sidecar(rows=[row(caller="proto-eval-run1")])) == []


def test_grounded_without_a_transcript_cannot_be_checked() -> None:
    assert "no transcript to check" in fails(GOOD, sidecar(rows=[row()]), transcript=None)
    for empty in ("", " \n"):
        assert "no transcript to check" in fails(GOOD, sidecar(rows=[row()]), transcript=empty)
    assert "no transcript to check" not in fails(GOOD, sidecar(arm="baseline"), transcript="")
    assert fails("plain\n", sidecar(arm="baseline"), transcript=None) == []


def test_skill_template_examples_parse_as_expected() -> None:
    """Fixture copied from .claude/skills/proto-research/SKILL.md, not read at test time."""
    template = (
        "### Course grounding\n"
        "One line per query, with a nested `used:` for every hit the findings rely on.\n\n"
        "- query: `<text>` (domain=course) → N hits\n"
        "  - used: course/<path>\n"
        "- query: `<text>` (domain=course) → 0 hits — no course coverage for <topic>\n\n"
        "If the Librarian tools are missing or error, this line instead, with no bullet:\n\n"
        "Librarian: unavailable — <the error text, on one line>\n"
    )
    lines, malformed = es.parse_query_lines(template)
    # `N hits` is a placeholder, not digits: malformed. The 0-hit example, tail and all, parses.
    assert lines == [es.QueryLine("<text>", "course", 0)]
    assert len(malformed) == 1 and "N hits" in malformed[0]
    filled = (
        "### Course grounding\n- query: `rag eval` (domain=course) → 2 hits\n  - used: course/x\n"
    )
    assert es.parse_query_lines(filled) == ([es.QueryLine("rag eval", "course", 2)], [])
