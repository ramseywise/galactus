# Assumption audit: ledger-assistant (DESIGN + spec)

Date: 2026-11-08
Targets: `.claude/docs/DESIGN-finance-assistant.md`, `.claude/docs/specs/2026-11-08-ledger-assistant.md`
Context read: `.claude/docs/plans/2026-11-08-finance-assistant-prototype.md` (Part A `[I]`/`[C]` tags)
Mode: report only. No target was edited.
Verified cheaply: `runs/ai/marketing-comms/evals/run.py` (read grep), `agent-uncertainty.md`, `agent-eval.md:180`, one web search (e-invoicing calendar).

Claims ranked impact-major, confidence-minor, cheapest check as tiebreak. Eight survived; others (SQLite vs Postgres stand-in, LangGraph deferral, the 8-step cap) failed the "what stops working" test and were dropped.

---

## AA-001 The F0 stop/go rule is measurable on ~200 planted items

```yaml
id: AA-001
source: assumption-audit
job: frame
claim:
  title: 200 planted items can resolve "agent tail coverage at 99.5% precision > heuristic + 5 points"
  statement: The tail slice of a ~200-item eval is large enough that coverage at >=99.5% precision, and a 5-point gap, are estimable.
  basis: spec Scale "About 200 planted items per eval run"; F0 and Measurement "> heuristic + 5 points"; DESIGN Evaluation "Coverage at >=99.5% precision, per rung"
  if_wrong: F0 (the agent kept or dropped from matching) is decided by noise. With a tail of ~50-60 items, one error is 98% precision, so "99.5% precision" collapses to "zero errors". Zero errors in 200 predictions still only bounds the error rate at ~1.5% (95%). The SE on a 5-point difference at n~60 is ~6-9 points. The demo's precision-coverage curve is a handful of steps. LLM nondeterminism adds a second variance source with no repeat-run plan.
confidence: speculative   # arithmetic says it fails; the per-stratum item counts are not stated anywhere
decision_impact: fatal    # the whole "I measured the gap" interview claim rests on it
check:
  method: Paper power calculation first (10 min): given the stratum counts, compute the Clopper-Pearson upper bound for zero errors at n, and the paired-difference SE for +5 points. Then decide: grow the tail slice to >=300 (the generator is cheap; the agent cost is only paid on the tail), report intervals not points, run the agent 3x per item.
  cost: minutes
  settles: If the tail slice has <~300 items, the 99.5% bar cannot be demonstrated and the +5 rule must be restated as a bootstrap interval that excludes 0. Falsified (claim holds) only if the tail is >=300 and the gap interval excludes 0.
recommendation:
  action: test
  description: Size the generator by the statistics, not by "about 200". Put CIs in the demo, and say so aloud.
```

## AA-002 The synthetic gap transfers

```yaml
id: AA-002
source: assumption-audit
job: derisk
claim:
  title: "The gaps and failure modes are what transfer" from synthetic to real
  statement: A heuristic-vs-agent gap measured on data Ramsey generated, with ground truth Ramsey planted, says something about real ledgers.
  basis: DESIGN K2 Weakness and Spoken: "the absolute numbers mean little; the gaps and the failure modes are what transfer"; K8 "Synthetic FEC + bank feed with planted cases"
  if_wrong: The generator, the heuristic, the candidate generator, the planted truth and the agent prompt share one author. The agent can only win where the generator planted a signal that code ignores but an LLM reads (free-text refs). The gap is therefore a measure of how much LLM-readable signal was planted, not of reality. The "tail slice" is also defined by what the heuristic defers, so it is circular. K2's headline claim ("measured, not argued") becomes "argued, with a number".
confidence: speculative
decision_impact: fatal   # for the prototype's purpose (evidence for the interview narrative); recoverable for the design itself
check:
  method: Sensitivity run: make the planted-signal mix a generator parameter (share of cases with a readable free-text ref, share with no counterpart, share with a typo'd ref). Report the gap as a function of that mix. If the sign of the gap flips inside a plausible range, the finding is "it depends on X", which is the honest answer. Optionally have a second person (or a separate Claude session given only the schema) write 20 cases blind.
  cost: hours
  settles: The gap keeps its sign across plausible mixes -> the transfer claim is defensible as a shape. Sign flips -> drop "transfers", say "here is the dependence".
recommendation:
  action: mitigate
  description: Reword K2 Spoken to "transfers as a sensitivity curve, not a number", and build the mix parameter into commit 1.
```

## AA-003 Candidate recall is high enough that the agent's safety holds, and the eval can see it

```yaml
id: AA-003
source: assumption-audit
job: derisk
claim:
  title: Planted cases exercise candidate-generation misses
  statement: The same author writes the generator and the candidate windows, so recall@5 on the planted set is near 1.0 by construction and will not expose the real failure.
  basis: DESIGN "What Breaks First" #1; K3 Flip "if candidate recall were poor"; spec Measurement "a target is set after the first run"
  if_wrong: K3 ("cannot hallucinate a match, picks from a menu") is safe only relative to the menu. A measured recall of ~1.0 is read as "K3 holds" and reported in the interview. Real data has amounts outside the window, payments that arrive weeks early or late, payers named differently from customers, and invoices not yet imported. Those are the cases where the menu lacks the truth and the agent picks a wrong one that balances.
confidence: speculative
decision_impact: costly
check:
  method: Add a planted stratum "truth not in candidate set" (about 15% of the tail) generated by an independent perturbation of the truth (date shifted beyond the window, amount off by a plausible fee, counterparty alias). Expected outcome is `abstained`; any pick is a silent-wrong. Fix the recall target before running, not after.
  cost: hours
  settles: Recall on that stratum, and the agent's defer rate on it. A pick rate above 0 is the finding.
recommendation:
  action: test
  description: Pre-register the target (say recall@5 >= 0.9 overall, report the stratum separately).
```

## AA-004 The discriminator rule (F4/R4) is well-defined once F1's treatments exist

```yaml
id: AA-004
source: assumption-audit
job: design
claim:
  title: "Equal residual" and "code-verified discriminator" are both unambiguous
  statement: F1 and F4 compose: candidates with treatments (`c1+fee`, `c1+partial`) and a rule that triggers on >=2 candidates with equal residual.
  basis: spec F1 "treatments ... as separate candidate ids"; F4 "when code detects >=2 candidates with equal residual"; F4 types `exact_ref_match`, `iban_match`, `counterparty_exact`
  if_wrong: (a) After F1, every treatment candidate balances, so residual is 0 for all of them and the "tie" condition fires on every item with treatments, or must be redefined at invoice level. (b) Choosing between `fee` and `partial` for the same invoice has no code-verified discriminator type, so it always forces `abstained`, which erases the F1 scenario the spec was fixing. (c) `iban_match` is not unique evidence: a group treasury, an accountant paying for clients, or a payment platform's shared IBAN all pay many customers. (d) `exact_ref_match` needs token-boundary semantics: spec's own example is "2026-118" vs "2026-1180". Failing these produces either 100% abstention (agent never earns anything) or a wrong "verified" pick.
confidence: speculative
decision_impact: costly
check:
  method: Write the validator and 6 unit tests before any agent code: equal-residual defined at invoice level; treatment choice as a separate decision; IBAN shared by two customers; reference substring vs token match; Scenario 1 and Scenario 3 from the spec as fixtures.
  cost: minutes
  settles: Any scenario where the rule's output differs from the spec's intended output (S1 should be pickable, S3 should pick c2 via iban_match, or defer if IBAN is shared).
recommendation:
  action: test
  description: This is a commit-1 test, so it costs nothing extra.
```

## AA-005 The ~30% "tail" is adjudicable by a judge that picks among candidates

```yaml
id: AA-005
source: assumption-audit
job: size
claim:
  title: The below-threshold remainder is mostly "right answer exists but is ambiguous"
  statement: Of the ~30% not handled autonomously, a material share has a correct counterpart in the system for the agent to pick.
  basis: DESIGN Problem "The rest is the cost"; spec Scale "If ~30% fall below threshold, that is about 800k tail items/day"; K1 Narration "well under a third (Autopilot already claims ~70%)"
  if_wrong: A large part of non-automated lines are lines with no document at all (missing receipt: C5), no counterpart yet, personal expenses, or new-supplier categorisation (a different problem than matching). The judge has nothing to pick; value shifts to C5 (the chaser), which the design defers. Also an internal inconsistency: K1 says reasoning is needed for "well under a third", the spec then sizes the agent on the full 30%. The 70% figure is [C] and its denominator is unknown ("transactions handled autonomously" may count more than bank lines).
confidence: speculative
decision_impact: costly
check:
  method: (1) Interview: ask aloud "of the lines Autopilot does not handle, what share have a candidate document in the system?" (add as Part G Q3b). (2) In the prototype, make "no counterpart" an explicit parameter of the generator (it feeds AA-002's mix).
  cost: minutes
  settles: If the answer is "most have no document", reframe the pitch from "agent judges the tail" to "agent chases, then judges".
recommendation:
  action: mitigate
  description: State the split in the interview as an assumption, not a fact; fix the K1 "well under a third" wording against the 30%.
```

## AA-006 The production arithmetic (800k x 100 lines/month) is reliable

```yaml
id: AA-006
source: assumption-audit
job: size
claim:
  title: 100 bank lines per SME per month, uniformly
  statement: 800k SMEs x ~100 lines/month = 80M lines/month, 2.7M/day, ~800k tail/day, ~3B input tokens/day.
  basis: spec Scale "Production projection"
  if_wrong: The arithmetic is internally correct (80M/30 = 2.67M/day; 31/s mean). But 100 is an unsourced guess, SME size is heavy-tailed (micro firms have a few dozen lines; a handful of large ones have thousands), and 800k is a press figure for customers, not for active files. The 4k tokens/item is likely 3-4x too high for <=5 candidates plus evidence (~1k). Both errors push cost by 3-10x, but the conclusion (agent stays out of the batch path) holds in every case, so the design survives; only a number said aloud as fact would be wrong.
confidence: speculative
decision_impact: recoverable
check:
  method: Say it as a range with the structure shown ("order of 10^7 lines/month, tail on the order of 10^5-10^6/day"). Count the real token size of one rendered adjudication prompt in commit 1 and replace the 4k.
  cost: minutes
  settles: Prompt token count measured from the real template.
recommendation:
  action: accept
  description: Keep as an order-of-magnitude argument; do not quote 800k tail items/day as a figure.
```

## AA-007 Interview-facing company and domain facts

```yaml
id: AA-007
source: assumption-audit
job: report
claim:
  title: Several things Ramsey would say aloud are unverified or stale
  statement: The "Spoken" blocks and the question bank state some inferences as the interviewer's own facts.
  basis: K6 Spoken "Your control centre already holds per-firm policy, so that's where it lives"; K5 Spoken "The ledger stays in Rails and Postgres and is the only writer"; plan A4/A2 e-invoicing and PDP wording; spec Scenario 1 "fee 10.00 -> 627"
  if_wrong: (1) The control centre is described in the plan as a place to switch automations on or off "per rules, client and file" [V]; that it stores confidence thresholds is [I] (the plan's own tag). An interviewer can say "no, it's toggles". (2) Rails/Postgres as the ledger is [I] from a 2021 post and a job ad; they may have moved or sharded it. (3) E-invoicing: verified by search 2026-11-08: all VAT-registered firms must be able to RECEIVE from 2026-09-01; issuing starts 2026-09-01 for large firms and ETI and 2027-09-01 for PME and micro. The plan lists "from Sept 2026 (large and mid-size) and 2027 (everyone else)" without the receive obligation for all, and the date is now past, not upcoming. The term is now "plateforme agréée (PA)", not "PDP" (PDP is the older name; sources use PA). (4) A customer short-paying 10 EUR on a SEPA transfer is a discount (665), a dispute, or a processor net payout; "bank fee deducted" is typical of Stripe/PayPal/SWIFT payouts, less so of a plain SEPA transfer. (5) GoBD asks for immutability with traceable changes, not literally append-only; saying "GoBD implies append-only" is a stretch. Accounts 627, 401, 411, 512, 445xx, 6226 and the VAT rates 20/10/5.5/2.1 are correct.
confidence: likely
decision_impact: recoverable  # cheap to fix, costly only if said wrong in the room
check:
  method: Reword K6 and K5 Spoken as questions or "as I understand it". Update the e-invoicing line to the receive/issue split and the PA name. Change the S1 fixture to a processor payout (Stripe/PayPal net of fee) where 627 is realistic, keep a separate short-pay case that maps to partial/discount.
  cost: minutes
  settles: Re-read the Spoken blocks for any unqualified [I] claim.
recommendation:
  action: mitigate
  description: Edit the Spoken blocks before the interview.
```

## AA-008 `--dry-run` supports the demo claim

```yaml
id: AA-008
source: assumption-audit
job: derisk
claim:
  title: The dry-run adapter can show the rung comparison
  statement: The marketing-comms `--dry-run` shape can be reused so the suite runs with no API key and still shows a gap.
  basis: plan D4 "Use the `--dry-run` scripted adapter shape"; DESIGN Evaluation "The `--dry-run` scripted adapter runs with no API key"
  if_wrong: The shape exists and is verified: `ScriptedEvalLLM` at `runs/ai/marketing-comms/evals/run.py:150`, used via `--dry-run` at line 581-596. But its docstring (line ~316) says difficulty "drives behaviour so the dry-run metrics have a real spread". That is: the agent's per-stratum score in a dry run is authored by the script. Showing a dry-run curve and calling it the agent's measured gap in the 5-minute demo would be false.
confidence: certain   # the adapter exists; the misuse risk is the point
decision_impact: recoverable
check:
  method: Label dry-run output "scripted, not measured" in the report header; show the real run (with cost confirmed) for any gap number.
  cost: minutes
  settles: n/a (already verified by reading run.py).
recommendation:
  action: accept
  description: Use dry-run for plumbing and regression only.
```

---

## The one to check first

AA-001, then AA-002 (they interact). Check: do the 10-minute power calculation on the planned stratum counts before writing the generator. It is minutes, it can invalidate F0, the stop/go rule that the entire "I measured it" narrative rests on, and it changes how the generator is sized, so it is cheaper now than after commit 1.

## What I could not see

- Pennylane internals: the real tail composition, the control centre's actual settings, the ledger store, the vendors. All remain `[I]`/`[C]`; I did not search for them.
- The stratum counts: the spec says ~200 items in total, not per stratum, so AA-001 is stated from arithmetic with an assumed tail of ~50-60.
- No code exists under `runs/ai/ledger-assistant/`; every claim about the validator, generator and harness is about plans.
- Librarian was unavailable, so the spec's grounding is from local `agent-*.md` only; I did not re-read those specs beyond the cited lines.
- Web: one search only (e-invoicing calendar and PA naming). I did not verify the funding figures, the 63%/70% claims, or the Germany launch.
- Prices/token costs: not checked against the `claude-api` reference; the spec correctly defers that. At ~0.9M tokens a run, the EUR 10 ceiling looks comfortable at mid-tier pricing, but that is unverified.
- Domain depth: French PCG and GoBD details are from my own knowledge, not a primary source.

## Interview questions worth adding

1. "Of the lines Autopilot does not handle, what share has a candidate document in the system?" Suggested answer if asked back: "If most have none, the value is in chasing first and judging second; if most have one, a judge that picks from candidates or defers pays off, and I measure it on the lines where the heuristic defers."
2. "How many labelled tail decisions would you need before you trust an automation bar of 99.5%?" Suggested answer: "About 600 correct with no error before I can claim 99.5% at 95% confidence, so I report intervals and sample audits, not a point precision."
