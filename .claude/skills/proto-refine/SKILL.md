---
name: proto-refine
description: "Readiness gate between plan and execute. Applies PM / designer / EM lenses to one planned work item, checks it against the Definition of Ready, dispatches an isolated failure pass when the plan is risky, then revises and re-checks on its own (at most two revisions) until the plan is READY or a decision only Ramsey can make is left. Triggers: 'is this ready', 'refine the plan', 'DoR check', 'ready to execute', 'gate this', '/proto-refine'."
disable-model-invocation: true
allowed-tools: Read Grep Glob Bash Edit Agent
stage: Plan
family: proto
---

You are running the readiness gate. One plan doc, one verdict: **ready to execute, or
not — and if not, exactly what is missing.** A failed check is work for this skill, not a
hand-back: Stage 5 revises the plan and re-checks it. Ramsey is asked only for the decisions
listed there.

This is the only skill that writes `REFINED` and `READY`. Without it those two states are
unreachable and the state machine has a hole where its quality gate should be.

**Single item, not a batch.** This repo is one-work-item-per-plan-doc. If you find
yourself ranking items against each other, you are in the wrong skill — that is
portfolio triage, and it does not apply here.

## Input

`$ARGUMENTS` is a plan doc path or slug. Resolve a slug against
`.claude/docs/plans/YYYY-MM-DD-<slug>.md`. With no argument, use the most recently
modified plan doc and say which one you picked.

**Preconditions, checked before any lens work:**

| Condition | Response |
|---|---|
| No plan doc found | Error. Stop. Do not gate an imaginary plan. |
| `Status:` is `RESEARCH` or `RESEARCHED` | Stop — there is no plan to gate yet. Point at `/proto-plan`. |
| `Status:` is `IN_PROGRESS` or later | Stop — the gate is behind you. Point at `/proto-review`. |
| Doc exists but has no `## Plan` section | Error, not a failed gate. The input is malformed. |

An unreadable or empty target is an **error, not a failed gate**. A gate that reports
"not ready" when it could not read the plan has told you nothing about the plan.

---

## Stage 0 — Size the gate to the plan

**The gate's cost must scale with the work's size.** Run this before Stage 1 and say which
path you took, in one line, with the reason.

Count the files the plan's Steps actually write (its `**Files**:` lines), and read its
Risks table for persistent-state effects.

| Path | When | Stages 1-3 become |
|---|---|---|
| **Light** | ≤2 files written, AND no persistent-state or external effect, AND no step touching a shared config that other sessions load | Trio compressed to **one** card of ≤3 sentences total. DoR still all seven checks — they are cheap and they are the gate. Stage 3 **skipped by default**. |
| **Full** | anything else | As written below. |

Light path still returns a real verdict and still writes `Epistemic: UNTESTED` with
`skipped — light path, <reason>`. It is not a rubber stamp: the seven DoR checks are what
catch an unbuildable plan, and they run either way. What Light drops is the *adversarial*
apparatus, which is the expensive half and the half that only earns its cost when
something irreversible is at stake.

**Two escapes back to Full, both mandatory.** Light is a starting position, not a
commitment:

- **Any DoR check fails** → finish on the Full path. A failing check is evidence the plan
  is not as small as it looked.
- **The plan writes a hook, a gate, a shared skill, or anything every future session
  loads** → Full, regardless of file count. Blast radius is not measured in files. A
  150-line hook on `PreToolUse Write|Edit` is two files and affects every write in the
  repo forever.

That second rule is written from a real case: GAL-14 was a ~150-line bash hook plus a test
file, which reads as Light by file count. It was correctly run Full, and the failure pass
found a defect that would have blocked every settled plan doc in the repo on the first
write after registration. **The file count was small; the blast radius was not.** Size the
gate to what the plan can break, not to how much it types.

---

## Stage 1 — The trio, as three lenses

Three perspectives, one mind, one verdict. **Do not dispatch these as agents** — they are
not adversarial to each other, they grade different axes, so their agreement was never
evidence (`decide-shared`, "when a lens earns agenthood"). Running them inline is the
correct shape *and* the cheap one.

| Lens | Owns | Asks | Risk it catches |
|---|---|---|---|
| **PM** | Problem and value | Who needs this? Does the problem justify the effort? What happens if we ship nothing? | **Product risk** — building the wrong thing |
| **Designer** | Fit and interaction | Does this compose with existing patterns, or fight them? Who uses the output, and is its shape right for them? | **Usability risk** — right thing, unusable shape |
| **EM** | Feasibility | Can one session build this? What are the dependencies? What breaks if we get it wrong? | **Engineering risk** — can't build it reliably |

Write one card:

```markdown
**PM**: <who benefits, how much, versus the cost of building it>
**Designer**: <architectural fit — composes, or fights the system>
**EM**: <feasibility — one session? dependencies? blast radius if wrong?>
```

Each lens gets one to three sentences grounded in the plan's actual text — quote or cite
`file:line`. A lens that produces only generic praise has not been applied; either find
the specific thing or say the lens found nothing, which is a real answer.

**When the lenses disagree, that is the finding.** PM says high value, EM says three
sessions — that tension is the decision the human needs to make, and burying it in an
averaged verdict destroys the one thing this stage produces. Surface it explicitly.

## Stage 2 — Definition of Ready

Seven checks. Each is `pass`, `fail`, or `n/a` with one line of evidence.

| # | Check | Fails when |
|---|---|---|
| 1 | **Problem stated** | The doc describes a solution with no problem, or the problem is "X exists and should be better" |
| 2 | **Scope bounded** | No statement of what is explicitly *out* of scope |
| 3 | **Acceptance is checkable** | "Works correctly" with no deterministic check behind it |
| 4 | **Fits one session** | Plan implies multiple sessions and names no split |
| 5 | **Dependencies named** | Depends on unfinished work, an unmade decision, or an unavailable credential, unstated |
| 6 | **Verification named** | No statement of which command or test proves it worked |
| 7 | **Rollback exists** | Touches persistent state or external effects with no way back |

Checks 3 and 7 are the ones that get faked. For 3, a plan that says "tests pass" must
name *which* tests, or it is asserting a check it has not identified. For 7, "we could
revert the commit" is not rollback for anything that wrote to a database, sent a
message, or deleted a file — name the branch, the backup, the retention window, or mark
it `fail`.

Check 4's failure is a **split**, not a rejection. If the plan is two sessions of work,
say where the seam is; that is more useful than "too big."

## Stage 3 — Dispatch the failure pass (conditional)

**Skipped entirely on the Light path** (Stage 0). On the Full path, dispatch `fog-advisor`
when any of these hold:

- Check 7 failed or is `n/a` because the work touches persistent state.
- The plan introduces a new probabilistic step that something downstream consumes.
- EM's lens flagged blast radius **and named what it would damage** — not a general note
  that the change is important.
- Any DoR check failed **on a blocking check** (1, 3, 5, 7) and the plan is being pushed
  through anyway.

Otherwise skip it and say you skipped it, with the reason. A gate that dispatches an
advisor on every trivial plan trains people to ignore the advisor.

**These conditions are OR'd, so they must each be narrow.** Two were widened deliberately
above, after a ~150-line hook plan matched three of the original four and drew the full
apparatus. "EM flagged blast radius" now requires EM to say *what breaks*, and "any DoR
check failed" is restricted to the four blocking checks — a failed check 2, 4 or 6 is
recoverable mid-session and is not evidence the plan needs an adversary.

**One full pass per plan, then closure checks.** A fresh adversary always finds something
new, so re-running the full pass until it comes back empty never ends (measured 2026-12-15:
benchmark phase 2 drew 10, 4, 3, 4, 15, 12, 15, 13, 4 findings over nine rounds). Before
dispatching, read the doc's `### Gate log` (Stage 5). If it, or an earlier failure pass
recorded in the doc, shows a full pass on this plan, do not dispatch another: go to Stage 5
with the findings already recorded.

**Give it the plan. Not your trio card, not your DoR results.** An advisor who reads your
assessment grades your assessment; the independence is the entire value of the dispatch
(`/fog` makes the same argument at more length). If the dispatch fails or returns nothing,
that is a **dispatch failure** — record it and do not report a verdict as though the pass
ran.

**Resolve the advisor before you dispatch it.** Run this first, and read the exit code:

```bash
uv run python -m review.cli --repo-root ~/workspace/galactus resolve-capability fog
```

Exit 0 means `fog-advisor` is loadable and you may dispatch it. **Exit 1 means the advisor
did not resolve, and you may not run the pass at all** — not inline, not with the contract
pasted in, not with a substitute agent. Record the `reason` from the payload verbatim.

The `--repo-root` flag is required. Without it the command resolves relative to the session's
CWD, which may not be the galactus repo root — and a resolution that checked `/tmp` or
`~/workspace` instead of `~/workspace/galactus` is meaningless. The payload's `repo_root_abs`
field confirms which directory was checked; if it does not match the galactus checkout path,
the resolution is invalid and must not be used to gate the dispatch (#39).

```
Epistemic: UNTESTED
Epistemic-by: dispatch failed — <reason from resolve-capability>
```

Inlining the advisor's contract when it does not load is the specific failure this check
exists to stop (#15). It produces findings, so it feels like the pass ran — but a lens the
caller executes itself is not an independent lens, and the `Epistemic:` value it licenses
is not the one it will write. **A substituted dispatch is a failed dispatch.**

Do not paraphrase the reason. "The advisor did not load" tells the next reader nothing
actionable; `agent definition not found at .claude/agents/fog-advisor.md` tells them what
to fix.

### Give every finding a disposition

Verify the load-bearing findings against the plan and the code first. Then settle each one,
using the `decision_impact` the advisor gave it (`decide-shared/references/claim-schema.md`):

| Impact | Blocks READY? | Disposition |
|---|---|---|
| `fatal` | **Yes, until closed** | `fixed` (the plan's text changed) or `refuted` (with `file:line` evidence) |
| `costly` | No | `fixed`, `refuted`, `test` (a named test, written into the step that must pass it), or `accepted` (a limit, with its reason) |
| `recoverable`, `cosmetic` | No | any of the above; default `accepted` |

- **Fatal means executing the plan as written would** cause a loss that cannot be undone, spend
  without a bound, produce a wrong result the plan's own verification would report as right,
  or reach a step that cannot be carried out. Change the advisor's impact only with a written
  reason, in either direction. Low confidence is not such a reason: a `speculative` + `fatal`
  finding stays fatal until something refutes it.
- **A fatal finding is never `test` or `accepted`.** Accepting one is Ramsey's call (Stage 5).
- **`test` is a commitment.** The test's name goes in a step's verification line, so execute
  writes it and `/proto-review` checks it. A test named only in the findings table is an open
  finding.
- Prefer `test` to more plan prose. If a ten-line test would settle it, the plan is the wrong
  place to argue it.

Record them in the plan doc under `### Gate findings`: `| ID | Impact | Finding | Disposition |
Where |`.

This dispatch is a **CROSS** call: an adversarial capability aimed at the artifact, with
context deliberately withheld. Its outcome is what the `Epistemic:` axis records.

**Which capabilities are live here is derived, not recalled.** Ask the router rather than
working from this list — the list is documentation and can drift; the derivation reads the
doc's own state:

```bash
python3 -c "import json,sys;print(json.dumps({'doc':open(sys.argv[1]).read()}))" \
  <plan-doc-path> | uv run python -m review.cli derive-phases
```

`capabilities.active` names what is callable at this point in the pipeline; `refine` is
the scheduled call site for `assumption_audit` and `fog`. Every capability not active
comes back in `capabilities.skipped` **with a reason** — the two halves are mandatory-
complete, so a capability cannot silently vanish from the table. Exit 1 means the doc did
not route at all: that is a derivation failure, not "no capabilities apply," and it must
not be recorded as a clean skip.

The risk conditions above still gate whether you *dispatch*. Derivation says what is
callable; the conditions say whether calling is warranted.

### Write the epistemic state

Whatever happens in this stage — dispatched, skipped, or failed — write the result to the
plan doc before Stage 4:

```
Epistemic: UNTESTED | NO_CONFLICT | CONFLICTED | BLOCKED
Epistemic-by: <the capability, or `skipped — <reason>`, or `dispatch failed`>
Epistemic-at: YYYY-MM-DD
Epistemic-findings: <count>
```

| Outcome | Value |
|---|---|
| Dispatched, no findings | `NO_CONFLICT` |
| Dispatched, every finding has a disposition and no fatal is open | `NO_CONFLICT` |
| Dispatched, a finding still has no disposition | `CONFLICTED` |
| Dispatched, a fatal finding is open | `BLOCKED` |
| Skipped (plan not risky) | `UNTESTED` |
| **Advisor did not resolve, or dispatch failed** | `UNTESTED` — never `NO_CONFLICT` |

`Epistemic-by:` carries the split, so a READY with accepted limits never reads as a clean one:
`fog-advisor — 14 findings: 3 fixed, 8 test, 3 accepted`. `Epistemic-findings:` is the total
found, not the number left.

**`NO_CONFLICT` requires that the advisor actually ran.** The last two rows both write
`UNTESTED` but are different facts, and `Epistemic-by:` must say which: `skipped — <reason>`
is "nobody checked, deliberately," while `dispatch failed — <reason>` is "the check was
supposed to run and did not." Collapsing them loses the only signal that the mechanism
is broken rather than merely unused.

`NO_CONFLICT` is not `correct` — it means the applicable adversarial checks found no
unresolved contradiction. Never upgrade "nothing was found" into "this is sound," and
never upgrade "the check did not run" into "nothing was found."

**You may not write `READY` without a fresh `Epistemic:` from this run.** A value left by
an earlier run is stale and does not satisfy this — recompute it. Fresh means one of: a full
pass in this run, a recorded skip, or a Stage 5 closure check in this run against a full pass
the doc records. It never means a second full pass. The
hook enforces coherence (it rejects `READY` + `CONFLICTED`/`BLOCKED`) but it cannot tell
fresh from stale; that guarantee lives here, at the writer. `UNTESTED` + `READY` is legal
and deliberately visible — it is the honest record of "ready by default, nothing checked
it," and hiding it behind a required-field regime is what produces compliance theater.

## Stage 4 — Verdict

One of four. The verdict is computed from Stages 1–3, not felt. Anything but READY goes to
Stage 5 before it is reported:

| Verdict | When | `Status:` becomes |
|---|---|---|
| **READY** | All DoR checks pass; no unresolved trio disagreement; `Epistemic:` is `NO_CONFLICT` or `UNTESTED` | `READY` |
| **REFINED** | Substantive gaps closed, one or more checks still open but non-blocking | `REFINED` |
| **NEEDS-SPLIT** | Check 4 failed; name the seam | `SUPERSEDED` + `Superseded-by:` naming the split docs |
| **NOT-READY** | Any of checks 1, 3, 5, or 7 failed, or `Epistemic:` is `CONFLICTED` or `BLOCKED` | unchanged |

Checks 1, 3, 5, and 7 are blocking because each makes execution *unverifiable* rather
than merely harder: no problem, no acceptance test, a missing dependency, or no way back.
Checks 2, 4, and 6 are recoverable mid-session.

**Never advance `Status:` toward `READY` on a NOT-READY or NEEDS-SPLIT verdict**, including
when the user asks you to. An overridden gate is a gate that reports what it was told to
report; if the human wants to proceed anyway that is their call to make explicitly, in the
doc, in their own words — not by having this skill write a state the evidence does not
support.

**`SUPERSEDED` on NEEDS-SPLIT is not an advance — it is an exit.** Work that needs dividing
has nowhere legal to go otherwise, so the operator hand-edits `Status:` to unblock the
pipeline and the record of where the work went is destroyed. `SUPERSEDED` is terminal for
*this doc* but not for the work: `Superseded-by:` must name the split docs, which is the
record a hand-edit loses. Write it only when you can name them — if you cannot, the verdict
is NOT-READY and `Status:` stays unchanged.

Write `Status:` with a single Edit to the existing line. It must remain exactly one
canonical token — `plan_status_validate.sh` rejects suffixes, so
`READY (pending review)` blocks the write.

Write `From:` alongside it, in the same Edit as `Status:` (the hook rejects a status move
with no `From:` in the same write), naming the state you are advancing *from* — `From: PLANNED`
for `PLANNED → REFINED`, `From: REFINED` for `REFINED → READY`. The hook validates the
pair against the legal-edge table and rejects a skipped state.

## Stage 5 — Revise and re-check, without asking

Runs on any verdict but READY. **Do not stop to report a failed round, and do not ask whether
to continue.** Close the gaps, check again, and report once at the end.

**Each revision:**

1. List what is open: failed DoR checks, open fatals, findings without a disposition. For
   each, write the change you recommend. Where there are options, take the recommended one
   and log it; Ramsey can overrule it at the go.
2. Make the change. One or two local edits: do them here. More: dispatch `proto-worker`
   (`Stage: plan`, `Skill: .claude/skills/proto-plan/SKILL.md`), with the list under
   `Constraint:` and this line: "Refine mode, not Start mode. These changes are confirmed; do
   not stop for the ripple-effect confirmation. Change only what the list needs."
3. Re-check **only what was open**: re-run the failed DoR checks, and confirm each `test`
   disposition's name is in a step. For fatals, dispatch `fog-advisor` once as a **closure
   check**: give it the revised plan and the fatal findings, without your reasoning, and ask,
   for each, "closed or still open, and did the fix itself introduce a new fatal?" Anything
   else it raises is recorded as non-fatal and settled in Stage 3's table; it does not open
   another round. If the closure check does not run or returns nothing, the fatals stay open.
4. Add a row to `### Gate log` in the plan doc: `| Round | Date | Check (full / closure) |
   Open before | Open after | Choices made |`.

**At most two revisions, counted from the `### Gate log`, not from memory.** The count
belongs to the plan, so a new session does not reset it. A plan that went through the gate
before this log existed starts with its full pass done and two revisions left. After the
second, if something is still open, stop dispatching revisions and settle it in this context:

- Fix the plan text yourself, then run one last closure check if a fatal was involved; or
- if the open items cluster in one separable part, the verdict is NEEDS-SPLIT: move that part
  to its own plan doc and gate what remains; or
- if a fatal is still open after that check, stop and ask Ramsey.

**Ask Ramsey only for:**

- money: a paid run, or a higher spending limit than already agreed
- an action that cannot be undone, or that reaches outside the repo
- a change to the goal, the done target, or what is in scope, including a fix that replaces
  the plan's approach
- accepting or overriding a fatal finding that is still open
- a fact or credential only Ramsey has

Collect every such question and ask them together, each with a recommendation. Keep closing
everything that does not depend on the answers. These are never settled by taking the
recommended option.

## Output

```markdown
## Refinement — <slug>

**Verdict**: READY | REFINED | NEEDS-SPLIT | NOT-READY
**Status**: PLANNED → <new state, or "unchanged">
**Path**: Light | Full — <one-line reason, incl. any escape back to Full>

### Trio
PM / Designer / EM cards. Disagreements stated, not averaged.
One compressed card of ≤3 sentences on the Light path.

### Definition of Ready
The seven checks, each pass/fail/n-a with one line of evidence.

### Failure pass
`fog-advisor` findings with their dispositions, or "skipped — <reason>", or "dispatch failed".

### Revisions
The `### Gate log` rows from this run, including every recommended option taken. "None" if the
plan passed first time.

### What is missing
Only on REFINED / NEEDS-SPLIT / NOT-READY. Each item concrete enough to act on
without re-reading the plan. "None" on READY — do not manufacture items.
```

Then the exit block:

```
──────────────────────────────────────
Refinement complete. Verdict: <verdict>
Next: /proto-execute <slug>   (READY only)

Spawn prompt (execute — fresh session):
┌─────────────────────────────────────
│ cd <repo-path>
│ Read <plan-doc-path>
│ /proto-execute <slug>
└─────────────────────────────────────
──────────────────────────────────────
```

A run that ends anywhere else has used up Stage 5 or needs an answer. Close with the
questions, not with a prompt to go and revise:

```
──────────────────────────────────────
Refinement complete. Verdict: <verdict> after <N> revisions
Open: <each item still open, one line>
Needs you: <each question, with the recommended answer>
──────────────────────────────────────
```

Omit the execute spawn prompt on any verdict other than READY. Offering the next step after a
failed gate is how gates get skipped.

## Failure modes of this skill

- **Rubber-stamping.** A gate that has never returned NOT-READY is not a gate. If every
  check passes on first read, re-read checks 3 and 7 specifically — they are the ones a
  plausible-looking plan fakes.
- **Averaging the trio.** Three lenses producing one bland verdict loses the disagreement,
  which was the most valuable output.
- **Gating a plan you could not read.** An unreadable target is an error. Reporting
  NOT-READY implies you assessed something.
- **Dispatching the advisor on everything.** Stage 3 is conditional for a reason.
- **Chasing an empty pass.** A second full pass is not more rigorous; it grades new prose
  written to answer the first one. Close the list you have.
- **Downgrading a fatal to get through.** The loop ends by closing fatals or asking about them,
  never by relabelling them.
- **Advancing `Status:` to be helpful.** The state machine is the record of what actually
  passed. Writing READY on a failed gate corrupts the one field downstream skills trust.
