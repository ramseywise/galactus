# Track routing on a mixed PRD: decisions (2026-12-24)

Shape: `.claude/specs/decision-record-shape.md`. Work item: GitHub issue #63. Plan:
`.claude/docs/plans/2026-12-24-track-routing-mixed-prd.md`. Code and docs that cite
"decision 2026-12-24", "B1", "B2" or "B3" mean the rows below.

## User decisions

Ramsey answered each of these by delegating to the recommendation shown at the time, so the
quote is the delegation and the Outcome is the recommendation it ratified. The options are
listed so a row can be overturned without reopening the others.

| # | Decision | Proposed default | Outcome | Reversibility | Notes |
|---|---|---|---|---|---|
| D1 (B1) | When the rule's winner is `agent` but an ML signal is present: (a) abstain unless agent leads by 2, (b) abstain at any ML hit, (c) leave as is | (a) | Confirmed. 2026-12-24: "go with your recs on the goal questions" | Trivial | `_AGENT_MARGIN = 2` in `review/signals.py`. A thin `agent` lead goes to `resolve_track`. Winner `ml` is unchanged; a tie still goes ML. Stated limit: at a lead of 2 or more the rule routes `agent` and the model is not asked |
| D2 (B2) | How an ML-track design gets the agent architecture: (a) load section 0 when the PRD has an agent hit, (b) an `agent_component` flag mirroring `ml_component`, (c) load section 0 on every ML design | (c) | Confirmed. 2026-12-24: "go with your recs on the goal questions" | Trivial | `router.select`. About 1,046 tokens per ML design. Stated limit: the text is loaded, and nothing checks an ML design uses it; ML design headings stay the fixed list in `checks.py` |
| D3 (B3) | The evidence check proves a quote is in the PRD, not that it supports the answer: (a) document the limit, (b) a code pattern cross-check, (c) a judge model call | (a) | Confirmed. 2026-12-24: "go with your recs on the goal questions" | Trivial | No change to the check's logic. Gate 1 shows `track.evidence` and `other_track_signal` to a person, who is the support check. Docstring of `check_decision` in `src/prototyper/nodes/resolve.py` |
| D4 (Q1) | Where the margin rule lives: in the shared `detect_track` (also behind the `detect-track` CLI), or only in the prototyper's `route_track` | shared `detect_track` | Confirmed. 2026-12-24: "go with your recs, keep the shared rule and make sure the ci line checks are passing" | Trivial | One rule for one fact. Consequence: the legacy plan `2026-08-11-gal-4-phase3-ai-evals-extraction.md` (agent 2, ml 1) now abstains and is labelled `None` in `review/tests/test_signals.py` |
| D5 | After the review: fix the three suggestions and close the items the plan had left out of scope (refusal reason at gate 1, unreadable rule count, stale dry-run baseline) | fix TE-001, record AR-001, close the open items | Confirmed. 2026-12-24: "go with your recs and finish the review as well as what remains open" | Trivial | Widens the plan's Out of Scope on those three items only. Does not cover a paid model run |
| D6 | Whether the 20 injection-pattern hits in the changed files are ordinary code | they are ordinary: the detector's own patterns, its test fixtures, a quoted example in a spec, one docstring; the diff added none | Confirmed. 2026-12-24: "go with your recs and finish the review as well as what remains open" | Trivial | The review tool's verdict stays `insufficient_context`; this answer is the resolution of it, not a change to it |

## Implementation choices

Made by the builder inside the room the rows above left. Free to overturn.

| # | Choice | Alternative not taken | Why |
|---|---|---|---|
| I1 (Q2) | New test PRD `AGENT_CLEARLY_OUTVOTES_ML` (agent 4, ml 2) for the gate-1 "other track signal" test | Drop the test | The old PRD (agent 3, ml 2) no longer routes by rule after D1; the payload test still needs a rule-routed agent with ML hits. Proposed to Ramsey with D4 and not answered separately, so it stays a builder choice |
| I2 | The refusal reaches gate 1 as one new state key, `track_refusal`, holding text written by code ("model answered agent; refused: ...") | Pass the model's own `reason` text to the gate | The model's free text is unchecked; the gate shows only what code can stand behind. The model's reason stays in the trace |
| I3 | `track_refusal` is `None` when the model's answer stood, and when the model itself answered `unknown` | Show the model's own reason for `unknown` | Same as I2: an `unknown` from the model is not a refusal by code |
| I4 | An unreadable rule count (`track_signals` or `ml_hits` missing or not an integer) refuses an `agent` answer; `ml` still stands | Treat missing as zero (the old behaviour) | Contract 6: a check that cannot run does not wave through the expensive direction. `ml` is the cheap direction and was never blocked on this ground |
| I5 | `mktemp "${TMPDIR:-/tmp}/<name>.XXXXXX"` in the two plan hooks | `mktemp -t <name>` | The short form works on macOS and fails on GNU mktemp, which is what CI runs; both hooks then blocked every write in `make test-hooks` |
| I6 | The race fix in `tests/prototyper/test_fault_injection.py` shipped in the routing commit (`02e312b`) | A commit of its own | It was already pushed when the review raised it (IN-001); rewriting pushed history costs more than the mixed commit |
| I7 | One reader for the rule's counts, `rule_hits(state, key)` in `src/prototyper/state.py`, used by `resolve_track`, `gate1_payload` and `draft_requirements`. Gate 1 shows an unreadable count as null; in `draft_requirements` an unreadable count keeps the ML flag on | Leave `gate1_payload` and `draft_requirements` reading a missing count as 0 (what I4 alone left behind); or let the flag take nothing from an unreadable count (the first version of this row, in `2d01879`) | Round-2 review finding AR-001: one fact had three readers and two meanings. Null at gate 1 tells the person the count was not read. Round-3 finding SI-001 reversed the flag: `or 0` read None as zero again, on the side that drops the ML sections. A count nobody read cannot rule ML out, so the flag stays on, the same direction as a tie (contract 6). `route_track` always writes integers, so no run through the graph reaches this today; `test_an_unreadable_count_keeps_the_ml_sections_on_in_requirements` pins it |

## Not verified

- No paid or live model run: every behaviour above is checked with the scripted model only.
- D2's limit is real and unmeasured: whether a model writing an ML design uses the agent section it is given.
