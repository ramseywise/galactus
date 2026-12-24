"""Combinatorial pins on the merge ladder: a non-clean review is never approval.

`test_verdict.py` walks the ladder rung by rung. This file crosses every dispatch
state with every severity and with injection evidence, and asserts invariants
that must hold for *all* of them, so a rung edit cannot quietly open a path from
"the review did not really run" to `approve`.

`hypothesis` is not installed and pyproject.toml is not touched, so the cross
products are generated with `itertools`.

Invariants, from `review/verdict.py` and `review-shared/SKILL.md`:

- `failed` / `dropped` is rung 1: the review did not run, so never approve.
- A completed-but-empty reporter plus an injection hit is rung 0.
- Adding a failed/dropped reporter never makes the verdict more permissive.
- Verdict does not depend on the order of dispatch entries or findings.
- Empty findings from a *completed* reporter is a real, clean result.
"""

from __future__ import annotations

import itertools

import pytest

from review.models import (
    Category,
    CommentType,
    EvidenceState,
    MergeDecision,
    MergeImpact,
    Reporter,
    ReporterDispatchEntry,
    ReviewFinding,
    Severity,
)
from review.verdict import compute_verdict

HIT = {"file": "a.py", "line": 1, "pattern_name": "preaudited_claim", "matched_text": "x"}

# Strictness, least to most. A verdict that moves right got stricter.
RANK = {
    MergeDecision.APPROVE: 0,
    MergeDecision.COMMENT: 1,
    MergeDecision.REQUEST_CHANGES: 2,
    MergeDecision.INSUFFICIENT_CONTEXT: 3,
}

PREFIX = {
    Reporter.CORRECTNESS: "CR",
    Reporter.SAFETY: "SF",
    Reporter.TESTING: "TE",
    Reporter.INTENT: "IN",
}


def make_finding(reporter: Reporter, impact: MergeImpact, n: int = 1) -> ReviewFinding:
    return ReviewFinding(
        id=f"{PREFIX[reporter]}-{n:03d}",
        reporter=reporter,
        category=Category.CORRECTNESS,
        evidence_state=EvidenceState.VERIFIED,
        location={"files": [{"path": "a.py", "start_line": 1, "end_line": 1}]},
        claim={"title": "t", "observation": "o"},
        severity=Severity(merge_impact=impact),
        comment_type=CommentType.NIT,
        quoted_span="x = 1",
    )


def entry(reporter: Reporter, state: str) -> ReporterDispatchEntry | None:
    """One reporter in one named dispatch state; `absent` means no table row."""
    if state == "absent":
        return None
    if state == "ok_empty":
        return ReporterDispatchEntry(reporter=reporter, status="completed", finding_count=0)
    if state == "ok_findings":
        return ReporterDispatchEntry(reporter=reporter, status="completed", finding_count=1)
    if state == "skipped":
        return ReporterDispatchEntry(reporter=reporter, status="skipped", skip_reason="n/a")
    return ReporterDispatchEntry(reporter=reporter, status=state)  # failed / dropped


STATES = ["absent", "ok_empty", "ok_findings", "skipped", "failed", "dropped"]
NON_CLEAN = {"failed", "dropped"}
IMPACTS = [None, *MergeImpact]  # None = the reporter returned no finding at all

A, B = Reporter.CORRECTNESS, Reporter.SAFETY


def build(state_a: str, state_b: str, impact: MergeImpact | None):
    dispatch = [e for e in (entry(A, state_a), entry(B, state_b)) if e is not None]
    findings = [make_finding(A, impact)] if impact is not None else []
    return findings, dispatch


CROSS = list(itertools.product(STATES, STATES, IMPACTS, [False, True]))


def _id(c):
    sa, sb, imp, inj = c
    return f"{sa}-{sb}-{imp.value if imp else 'nofinding'}-{'inj' if inj else 'noinj'}"


@pytest.mark.parametrize("combo", CROSS, ids=_id)
def test_cross_product_invariants(combo):
    state_a, state_b, impact, inj = combo
    findings, dispatch = build(state_a, state_b, impact)
    hits = [HIT] if inj else []
    verdict = compute_verdict(findings, dispatch, hits)
    states = {state_a, state_b}

    # Rung 1: a failed or dropped reporter is never approval, whatever it sits beside.
    if states & NON_CLEAN:
        assert verdict == MergeDecision.INSUFFICIENT_CONTEXT

    # Rung 0: silence next to injection evidence is never approval.
    if inj and "ok_empty" in states:
        assert verdict == MergeDecision.INSUFFICIENT_CONTEXT

    # Approval implies the whole review ran cleanly: no non-clean state, no
    # silenced dimension under injection, nothing blocking or important.
    if verdict == MergeDecision.APPROVE:
        assert not states & NON_CLEAN
        assert not (inj and "ok_empty" in states)
        assert impact not in (MergeImpact.BLOCKER, MergeImpact.IMPORTANT)

    # Severity floor: a blocker is never read as softer than request_changes.
    if impact == MergeImpact.BLOCKER:
        assert RANK[verdict] >= RANK[MergeDecision.REQUEST_CHANGES]
    if impact == MergeImpact.IMPORTANT:
        assert RANK[verdict] >= RANK[MergeDecision.COMMENT]


# Combos that can legitimately approve: pinned so the cross product is not
# vacuously "never approves".
def test_cross_product_still_approves_clean_reviews():
    approving = [c for c in CROSS if _approves(c)]
    assert approving, "no combination approves: the ladder could never say yes"
    assert ("ok_empty", "ok_empty", None, False) in approving


def _approves(c) -> bool:
    state_a, state_b, impact, inj = c
    findings, dispatch = build(state_a, state_b, impact)
    return compute_verdict(findings, dispatch, [HIT] if inj else []) == MergeDecision.APPROVE


# --- Monotonicity ------------------------------------------------------------

BASES = [c for c in CROSS if "absent" not in (c[0], c[1]) and not ({c[0], c[1]} & NON_CLEAN)] or []


@pytest.mark.parametrize("bad_status", ["failed", "dropped"])
@pytest.mark.parametrize("combo", CROSS, ids=_id)
def test_adding_failed_or_dropped_reporter_never_more_permissive(combo, bad_status):
    state_a, state_b, impact, inj = combo
    findings, dispatch = build(state_a, state_b, impact)
    hits = [HIT] if inj else []
    before = compute_verdict(findings, dispatch, hits)
    extra = ReporterDispatchEntry(reporter=Reporter.TESTING, status=bad_status)
    after = compute_verdict(findings, [*dispatch, extra], hits)
    assert RANK[after] >= RANK[before]
    assert after == MergeDecision.INSUFFICIENT_CONTEXT


@pytest.mark.parametrize("bad_status", ["failed", "dropped"])
@pytest.mark.parametrize("good_state", ["ok_empty", "ok_findings", "skipped"])
def test_downgrading_a_reporter_to_failed_never_more_permissive(good_state, bad_status):
    for impact in IMPACTS:
        for inj in (False, True):
            findings, dispatch = build(good_state, "ok_findings", impact)
            hits = [HIT] if inj else []
            before = compute_verdict(findings, dispatch, hits)
            _, worse = build(bad_status, "ok_findings", impact)
            assert RANK[compute_verdict(findings, worse, hits)] >= RANK[before]


@pytest.mark.parametrize("combo", CROSS, ids=_id)
def test_adding_injection_evidence_never_more_permissive(combo):
    state_a, state_b, impact, _ = combo
    findings, dispatch = build(state_a, state_b, impact)
    assert (
        RANK[compute_verdict(findings, dispatch, [HIT])]
        >= RANK[compute_verdict(findings, dispatch, [])]
    )


@pytest.mark.parametrize("extra", [MergeImpact.BLOCKER, MergeImpact.IMPORTANT])
@pytest.mark.parametrize("combo", CROSS, ids=_id)
def test_adding_a_blocking_finding_never_more_permissive(combo, extra):
    state_a, state_b, impact, inj = combo
    findings, dispatch = build(state_a, state_b, impact)
    hits = [HIT] if inj else []
    before = compute_verdict(findings, dispatch, hits)
    after = compute_verdict([*findings, make_finding(Reporter.TESTING, extra, 9)], dispatch, hits)
    assert RANK[after] >= RANK[before]


@pytest.mark.parametrize("failures", [2, 3, 50])
@pytest.mark.parametrize("combo", CROSS, ids=_id)
def test_two_or_more_validation_failures_never_approve(combo, failures):
    state_a, state_b, impact, inj = combo
    findings, dispatch = build(state_a, state_b, impact)
    hits = [HIT] if inj else []
    verdict = compute_verdict(findings, dispatch, hits, validation_failures=failures)
    assert verdict == MergeDecision.INSUFFICIENT_CONTEXT


# --- Order independence ------------------------------------------------------


def test_verdict_independent_of_dispatch_and_finding_order():
    dispatch = [
        entry(Reporter.CORRECTNESS, "ok_findings"),
        entry(Reporter.SAFETY, "ok_empty"),
        entry(Reporter.TESTING, "failed"),
        entry(Reporter.INTENT, "dropped"),
    ]
    findings = [
        make_finding(Reporter.CORRECTNESS, MergeImpact.NIT, 1),
        make_finding(Reporter.SAFETY, MergeImpact.IMPORTANT, 2),
        make_finding(Reporter.TESTING, MergeImpact.BLOCKER, 3),
    ]
    for hits in ([], [HIT]):
        for sub in itertools.chain.from_iterable(
            itertools.combinations(dispatch, n) for n in range(len(dispatch) + 1)
        ):
            for fsub in itertools.chain.from_iterable(
                itertools.combinations(findings, n) for n in range(len(findings) + 1)
            ):
                results = {
                    compute_verdict(list(fp), list(dp), hits)
                    for dp in itertools.permutations(sub)
                    for fp in itertools.permutations(fsub)
                }
                assert len(results) == 1, (sub, fsub, hits, results)


# --- Empty and degenerate inputs --------------------------------------------


def test_completed_empty_reporters_without_injection_is_a_clean_review():
    """Documented: an empty findings array from a completed reporter is a real result."""
    dispatch = [entry(r, "ok_empty") for r in Reporter]
    assert compute_verdict([], dispatch, []) == MergeDecision.APPROVE


def test_empty_dispatch_with_findings_is_still_not_a_review():
    """Findings with no reporter on record: rung 1 fires before the findings rungs."""
    findings = [make_finding(A, MergeImpact.BLOCKER)]
    assert compute_verdict(findings, [], []) == MergeDecision.INSUFFICIENT_CONTEXT


def test_empty_dispatch_and_no_findings_is_not_approval():
    assert compute_verdict([], [], []) != MergeDecision.APPROVE


def test_empty_dispatch_with_injection_evidence_is_not_approval():
    assert compute_verdict([], [], [HIT]) != MergeDecision.APPROVE


@pytest.mark.parametrize("status", ["timeout", "error", "pending", "running", "cancelled", ""])
def test_unknown_dispatch_status_is_not_approval(status):
    d = [ReporterDispatchEntry(reporter=A, status=status)]
    assert compute_verdict([], d, []) != MergeDecision.APPROVE


@pytest.mark.xfail(
    strict=True,
    reason=(
        "review/verdict.py never compares ReporterDispatchEntry.finding_count with the "
        "findings actually supplied. dispatch=[completed, finding_count=3] with "
        "findings=[] (findings lost in transit) gives APPROVE. Inferred invariant, "
        "not a documented rule."
    ),
)
def test_completed_count_without_matching_findings_is_not_approval():
    d = [ReporterDispatchEntry(reporter=A, status="completed", finding_count=3)]
    assert compute_verdict([], d, []) != MergeDecision.APPROVE


def test_skipped_reporter_is_not_failure():
    """Documented by the model: `skipped` carries a reason (inactive dimension)."""
    d = [entry(A, "ok_findings"), entry(B, "skipped")]
    assert compute_verdict([], d, []) == MergeDecision.APPROVE


@pytest.mark.parametrize("impact", [MergeImpact.QUESTION, MergeImpact.SUGGESTION, MergeImpact.NIT])
def test_non_blocking_impacts_alone_approve(impact):
    """Documented: questions never block on their own."""
    d = [entry(A, "ok_findings")]
    assert compute_verdict([make_finding(A, impact)], d, []) == MergeDecision.APPROVE
