## Stage 7: Report

Produce the unified report:

```markdown
# Review — #<number> <title> (or <slug>)

## 1. Overall Understanding
[1-3 sentences]

## 2. Review Contract
[From context brief]

## 3. Plan Fidelity
[Plan step table — only if plan doc exists. Otherwise: "No plan doc — standalone review."]

## 4. What Looks Strong
[Genuine positives, not filler]

## 5. Blocking Findings
[First line: `k new, m still open, n span gone`, the counts from `review.cli carry`
(round 1: all new). `span gone` is not "addressed".]
[merge_impact: blocker findings with canonical IDs. Print each finding's `protects`
verbatim beside it, and list the `would_downgrade` / `downgraded` ids from the verdict.]

## 6. Important Findings
[merge_impact: important]

## 7. Questions and Hypotheses
[merge_impact: question + hypothesis-state findings]

## 8. Suggestions and Nits
[merge_impact: suggestion | nit]

## 9. Testing and Evaluation Assessment
[Coverage, gaps, repeated-run consideration for agent code]

## 10. Definition of Done Assessment
[DoD checklist table: item | status | note]

## 11. Dimension Dispatch Table
| Dimension | Status | Findings |
|----------|--------|----------|
| intent | dispatched / skipped (reason) / failed (reason) | N findings |
| correctness | ... | N findings |
| silent_failure | ... | N findings |
| testing | ... | N findings |
| safety | ... | N findings |
| architecture | ... | N findings |
| performance | ... | N findings |
| runtime | ... | N findings |
| safeguards | ... | N findings |
| contracts | ... | N findings |
| leakage | ... | N findings |
| plan-fidelity | ran / skipped | N findings |
| gate: <name> (one row per `gate.results` entry) | <state> | <reason, exit code, required or optional> |

Gate (report mode): would decide <would_decide>

Copy the gate rows from the Stage 6 output; never fill one from memory or from a command you
ran yourself. Always print `reason` when it is set.

**All eleven dimensions get a row, every run — no exceptions.** A dimension that did not
run is `skipped` with the reason `detect-signals` gave, or `failed` with what went wrong.
Silently omitting a row is the failure this table exists to prevent: a review that covered
seven dimensions and a review that covered eleven look identical if only the ones that ran are
listed. Note here if the bounded corrective round ran and what triggered it.

## 12. Merge Verdict
**approve** | **comment** | **request_changes** | **insufficient_context**
[1-2 sentence rationale]
```

If plan doc exists, record the diff you reviewed: the first line of the `## Review` body
is `Reviewed-diff: <sha256>`, from `uv run python -m review.cli diff-hash` (the body, not the
header, so no new header key). The Stop hook recomputes it and warns, never blocks, when
the tree has changed since.

If plan doc exists, append the review section to the plan doc and set `Status: EXECUTED`
on approval, plus `Review: pending` on the next line (`Review: passed` once the verdict is
a pass). `Status:` carries exactly one enum member — no suffix.

Write `From: IN_PROGRESS` alongside it — this pass closes the `IN_PROGRESS → EXECUTED`
edge, the second half of the execute→review handoff. If the doc is not at `IN_PROGRESS`,
name the state it is actually at rather than the one expected; a rejected edge is the
gate reporting that `/proto-execute` never recorded the work starting.

`EXECUTED` is where this pass stops. Advancing to `COMPLETE` happens on a later
re-invocation, via the resolution path in Stage 0.
