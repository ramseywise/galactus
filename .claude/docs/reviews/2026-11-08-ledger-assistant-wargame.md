# War game: ledger-assistant

**Date:** 2026-11-08
**Target:** `.claude/docs/DESIGN-finance-assistant.md` + `.claude/docs/specs/2026-11-08-ledger-assistant.md`
(plan: `.claude/docs/plans/2026-11-08-finance-assistant-prototype.md`)
**Skill:** `/review-defense` (report only; the fold-in below is the operator brief's step 4, done
after this report, and is listed separately)

## The plan in three sentences

It builds a heuristic → agent → human cascade over typed accounting tools (match, categorise,
extract, chase, explain), plus an eval harness. The harness measures whether an LLM judge picking
among code-generated candidates beats the heuristic on the tail. It depends on a synthetic generator
with planted ground truth, the Anthropic SDK, and a proposal store whose approvals bind to a
content hash. It assumes that ~200 planted items can show the agent-vs-heuristic gap, that
code-verified evidence can break ties, and that the gaps it finds carry over to Pennylane's real
tail.

## Angles

| Angle | Dispatched | Result |
|---|---|---|
| Sequencing / eval validity | yes | 4 threats |
| Adversarial input | yes | 4 threats + 3 unknowns |
| Money and irreversibility (bespoke: the plan touches money and filed returns) | yes | 4 threats + 4 unknowns |
| Scale | yes | 4 threats |
| Hostile interviewer (bespoke: the plan is interview rehearsal) | yes | 5 threats |
| Independent `/assumption-audit` (corroboration source, not an attacker) | yes | 8 claims → `decisions/2026-11-08-ledger-assistant-assumptions.md` |

**Dropped:**
- **Dependency.** The only external dependency is the model API, and every exit already degrades
  to `defer`.
- **Operational.** No production run exists. The 3am question goes to the Rails integration,
  which is out of scope.
- **Human.** There is one author, and this is an interview prototype.

All attackers returned usable reports. None failed to dispatch.

## Threats (deduped by mechanism; ranked impact, then confidence)

| # | Threat (mechanism) | Sources | Impact / confidence | Mitigation |
|---|---|---|---|---|
| W1 | **The F0 gate cannot be resolved.** ~60 tail items with 0 errors bound the error rate at only ~5% (rule of three), so 99.5% and 95% look the same, and "+5 points" is 3 items, inside noise. The go/no-go would be decided by noise | sequencing #1, audit AA-001, interviewer #2 | **fatal** / certain (3 sources) | **Prevent.** Gate restated on intervals (see R5) |
| W2 | **The ground truth is self-authored.** One author writes the generator, the planted truth and the heuristic. The heuristic is tuned to the generator, so the gap is authored, not measured, and may not carry over | sequencing #2, audit AA-002 | **fatal** (audit) vs **costly** (sequencing): *disagreement kept*. Likely | **Prevent.** Freeze seed and strata at commit 1; heuristic written blind; held-out seed; planted-mix sensitivity curve (R6) |
| W3 | **The tail is circular, and dry-run measures nothing.** "Tail" is whatever the heuristic defers, so the heuristic is graded on its own output. `ScriptedEvalLLM` (`runs/ai/marketing-comms/evals/run.py:150`) scripts difficulty-driven behaviour, so a dry-run "gap" is authored | sequencing #3, audit AA-008 | costly / certain | **Prevent.** Tail = planted stratum; the harness refuses an F0 verdict under a scripted adapter (R6) |
| W4 | **F1 and F4 collide on treatment ties.** `c1+fee` and `c1+partial` have equal residual and identical evidence. Either F4 forces abstain on the nominal €10 case, or the tie check is cross-invoice only and a customer short-pay gets booked as a bank-fee expense, which closes the receivable so dunning never fires | money T3, audit AA-004 | costly / likely (2 sources) | **Prevent.** Treatment is chosen by code on asymmetric cost, not by the judge (R7) |
| W5 | **Discriminator evidence can be attacker-authored.** A client sets the payment reference, or uploads an invoice with chosen ref/IBAN, so `exact_ref_match`/`iban_match` holds for the pick only and F4 accepts it. A shared IBAN (group treasury, payment platform) is not unique. "2026-118" vs "2026-1180" breaks substring matching | adversarial T1, audit AA-004, money (unknown) | costly / likely | **Prevent + Detect.** Evidence carries provenance; payer-authored evidence alone cannot discriminate; exact-token match; planted stratum (R8) |
| W6 | **Injected text reaches the human or client through free-text channels.** The agent's `note ≤ 280` and the `ask` markdown are unvalidated. Bank references bypass F3 because they never go through extraction. The 400-char draft paragraph can carry URLs, payment redirection, or spelled-out figures ("quatre mille euros") and still pass "no digits" | adversarial T2, money T4 | costly / likely (2 sources) | **Prevent.** `note` → reason enum; bank-text fencing and limits; draft-paragraph validator widened (R9) |
| W7 | **Duplicate proposals for one bank line.** A re-run after timeout, or Autopilot plus `adjudicate`, produces two proposals with different hashes. Both are approvable, so the line is posted and lettered twice. The idempotency key `run_id+step_id+tool` changes on re-run | money T1 | costly / likely | **Prevent.** One live proposal per bank line; a new one supersedes the old (R10) |
| W8 | **Rollback does not undo filed periods or lettrage.** A reversing entry into a closed/filed period is refused or lands in the current period, so the filed CA3 stays wrong. A reversal also does not unletter or restore receipt-status side tables. K6's `reversibility` is undefined | money T2 | costly / likely (prod); recoverable (proto) | **Prevent + Recover.** Reversibility = f(period status); reversal handler unletters; filed period → rectification route (R11). **This is the plan's named rollback** |
| W9 | **"Your agent is a classifier with a loop."** Code builds the candidates, residuals and treatments; the action space is `candidates ∪ {defer}`. That is one structured call, not an 8-step loop | interviewer #1 | costly / likely | **Prevent.** `adjudicate` becomes one schema-constrained call with a code-built evidence pack, plus at most one code-driven evidence top-up. The loop remains only for `ask` (R12) |
| W10 | **Recall failures are hidden.** Recall@5 is ~1.0 by construction because the generator plants the truth among the candidates. Subset-sum over large invoice pools has no budget, and the ≤5 cap truncates silently; widening windows makes it worse | audit AA-003, scale #1 | costly / likely | **Prevent + Detect.** "Truth not in candidates" stratum by independent perturbation; pool cap; solver budget; `candidates_truncated` forces abstain (R13) |
| W11 | **The tail mix is assumed.** The ~30% tail is assumed to be mostly "counterpart exists but is ambiguous"; much of it may be missing documents (a chase problem, not a judge problem). K1 also says "well under a third" and then sizes the agent on 30% | audit AA-005 | costly / speculative | **Detect.** "No counterpart" share becomes a generator parameter, reported as a sensitivity; asked of the interviewer (R6, question bank) |
| W12 | **Spend is capped per firm, and the estimate is single-shot.** There is no global breaker. Multi-step re-sends multiply the 4k tokens. A cold-start cohort pushes the tail toward 100%. One client can drain the firm cap and starve 200 files | scale #2, adversarial T4 | costly / likely (prod); recoverable (proto) | **Prevent.** Global circuit breaker + per-client sub-cap; tokens measured per call, not assumed; W9 bounds calls per item to ≤ 2 (R14) |
| W13 | **K7 labels are anchored by pre-fills.** Acceptances of agent pre-fills feed the "≥ 2k human-reviewed decisions" trigger and training, which is the accept-bias loop | interviewer #2b | costly / likely | **Prevent.** Eval and calibration labels come only from the random audit sample; acceptances are training-only, weighted low, never eval (R15) |
| W14 | **Calibration on thin segments.** Isotonic per segment with an unstated minimum count cannot certify 99.5%; a new country inherits French calibration | scale #3 | costly / likely, **deferred with K7** | **Prevent (stated rule).** A segment certifies a bar only when its CP upper bound clears it; otherwise it uses the parent's bar *raised*, never auto-post; a new country never inherits auto-post (R15) |
| W15 | **Per-firm priors can be poisoned.** One client, or a tired collaborator accepting, skews the `(firm, supplier)` prior, and other clients in the firm get pre-fills toward that account and VAT code | adversarial T3 | costly / speculative | **Prevent.** Per-client contribution cap on prior share; planted skew stratum (R16) |
| W16 | **Firm-specific charts of accounts.** A global GBM cannot emit an unseen per-firm sub-account; a nightly prior refresh repeats a 10am correction's error all day | scale #4 | costly / speculative, deferred with K7 | **Prevent (design).** Target = normalised PCG class + per-firm mapping table; intraday correction override cache (R16) |
| W17 | **VAT coded per bank line is wrong.** Under TVA sur encaissements, VAT becomes due at payment for services and at invoicing for goods; it is a property of the document and the firm's regime. The bank line only fixes the date VAT becomes due | interviewer #4 | costly (interview credibility) / likely | **Prevent.** The categorisation target is the account; VAT code = f(matched document, firm regime); the bank line sets the date VAT becomes due (R17) |
| W18 | **Unhedged inferences in the spoken lines.** "Your control centre holds per-firm policy", Rails/Postgres, the build order assuming no ML exists, the scale inputs (800k, 30%, 300/s) unsourced, "PDP" (now "plateforme agréée"), e-invoicing dates already past | interviewer #3, #5, audit AA-006, AA-007 | recoverable / certain | **Prevent.** Every `[I]` fact gets an "if"; scale becomes a break-even argument; e-invoicing corrected (R18) |
| W19 | **The draft is stale at send.** The table is rendered at draft time; hours later a line is matched; the client is chased for a receipt already matched. Email cannot be recalled | money T4 | recoverable / likely | **Prevent.** The draft binds to a ledger version; re-render or void at send (R10) |
| W20 | **Partial states look like progress.** `runs/ai/ledger-assistant/tests` is absent from `testpaths` (`pyproject.toml:116-124`), so tests collect as zero and read as passing; commits have no stated end-state claim | sequencing #4 | recoverable / likely | **Prevent.** Testpath in commit 1; each commit states its claim ("commit 1: harness validated, no rung measured") (R6) |

**Unknowns raised by attackers (not threats: no beneficiary or no mechanism named), resolved as
design decisions in the fold-in:**
- Does the proposal hash cover what the approver sees, or only the entries? Raised by adversarial
  and money. → R10: the hash covers the rendered approval view.
- Is the ledger version global or scoped? Raised by adversarial and money. → R10: scoped to the
  accounts and lines a proposal touches.
- VAT cent allocation across partial/split/FX over time (money). → Parked in Open Questions:
  per-rate, per-invoice rounding; avoirs not in v1.
- The C5 mailbox reply path widens the injection surface (adversarial). → Deferred with the chase
  graph.

## Rollback

W8 names the rollback: a reversing-entry proposal through the same gate. The reversal event handler
unletters and restores side tables. For a filed or closed period it routes to the accountant with a
rectifying-return note instead of posting. Before this war game the plan's rollback stopped at "a
reversing entry", which does not undo what actually binds.

## The read (computed)

1. Any attacker failed? **No.**
2. Any `fatal` with no prevent/recover? **No.** W1 and W2 both have **Prevent** mitigations.
3. Any `costly` unmitigated *in the plan as written*? **Yes**: W4 to W17 are mitigated only by
   changes this report proposes.

**Read: `proceed-with-changes`.**

The changes are R5 to R18, folded into the spec and DESIGN.md after this report.

## Fix first

**W1, the F0 gate.** Every other result is read through it. If it is not fixed, "I measured the
gap" is a sentence the numbers cannot support, and an interviewer gets there in two questions
(interviewer #2 did).

## What this war game could not evaluate

- **Dropped angles:** Dependency, Operational, Human (reasons above).
- **Pennylane internals:** the real tail mix, control-centre settings, ledger store, existing ML,
  vendors. Every fact about them is `[I]` or `[C]`.
- **Token pricing:** deferred to the `claude-api` reference at execute time.
- **Real invoice-pool distributions:** the solver complexity in W10 is unmeasured.
- **The code:** no code exists under `runs/ai/ledger-assistant/`.
- **The Librarian:** the MCP server was unavailable all session.
- **Primary sources:** the PCG and GoBD points come from model knowledge; e-invoicing dates were
  checked by one web search.
