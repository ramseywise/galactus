### Recording dispatch outcomes

Every dispatch ends in exactly one of three states, and the distinction is load-bearing:

| State | When | What Stage 6 does with it |
|---|---|---|
| `completed` | returned a valid findings array — **including an empty one** | reads the findings; zero is a real result |
| `failed` | errored, timed out, returned malformed output, or never returned | can mask blockers |
| `skipped` | `detect-signals` did not activate it | carries its reason to §11 |

**An empty array is `completed`, not `failed`.** A dimension that looked and found nothing
has reported a clean result. Marking it `failed` trips rung 1 of the ladder — which is
unconditional — so the injection conjunction at rung 0 never runs, and a poisoned review
gets the same verdict as a busy one. Distinguishing silence-from-cleanliness from
silence-from-poison is `verdict.py`'s job, computed from the injection hits and the
completed-empty set together. It is not yours to pre-judge.

Only a dispatch that produced no usable answer is `failed`.

**Validation failures: retry once, then record.** If `review/validate.py` rejects a
dispatch's findings (bad prefix, missing `quoted_span`, absent `spec_citation`), re-dispatch
that dimension once with the rejection reason included. If the second attempt also fails
validation, record the dimension as `failed` with the validation reason and move on. Never
hand-repair a reporter's findings into schema compliance yourself — that makes you the
reporter, and the prefix check exists precisely to catch findings that did not come from
the skill they claim.

### Bounded corrective round (F6)

If the always-on dimensions surface agent-system signal that `detect-signals` missed — an
LLM call, a tool definition, a prompt template in a file the detector did not classify —
dispatch `runtime` and `safeguards` **once, with the newly-identified files.** 

This round is entered **at most once per review and is never re-entered.** This cap is prose; `round-policy` does not model it (it counts whole review rounds, not this inner one). Findings from
the corrective round do not trigger another corrective round, however much new signal they
surface. Record in §11 that the corrective round ran and what triggered it. An unbounded
"one more look" loop is how a review stops terminating.

Plan-fidelity findings (Stage 2) are not dispatched — they stay in-session and merge in
at Stage 4.
