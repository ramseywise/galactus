# Issue — Shape

**Durable question:** When a finding becomes a GitHub issue, how is it written so the next reader can tell a confirmed defect from a guess, knows what it waits on, and can accept it on one behaviour?

*For every skill that files or triages issues: `design-roadmap` in a generated project,
kiez `/next triage`, guacamayo `/portfolio-review` and its synthesis brief, and anyone
filing by hand after an audit. The proto/workflow phases read the labels this file
defines (§5). An issue tracks work; it is not a decision record (`decision-record-shape.md`)
and not a plan doc.*

---

## 1. Evidence: say how you know

Every issue carries an **Evidence** section in one of three states. The state decides the
label (§3), so it is never left out.

| State | Means | Written as |
|---|---|---|
| `reproduced` | A command, test or request was run on the default branch and showed the failure | The command and the failing output, quoted, with the commit it ran on |
| `read` | The cited lines were opened and say what the issue claims, but nothing was run | `path:line` and the quoted span. This is what an audit or review produces |
| `inferred` | Reasoning from the design, a doc or another repo; the lines may not even exist yet | The source and the reasoning, in one sentence |

`read` is not a weaker `reproduced`. It is a different claim. A loop that cannot exit
when you read it may still be fine in practice because of a guard elsewhere. Code reading
finds the candidate; only running it confirms the defect. An audit that files 12 `read`
findings has filed 12 hypotheses, and the label has to say so.

## 2. One acceptance boundary per issue

An issue holds one behaviour that can be checked. A PR may touch many files; an issue
should still pass or fail on one observable result.

- **Split by evidence, not only by file.** Edits that need different proof (a runnable
  test, a source citation, a measurement) go in different issues, even within one module.
- **A wrong example gets its own issue.** A technically incorrect code sample that needs a
  runnable test is never one bullet among documentation edits. Batched, it gets accepted
  along with the prose.
- **Batch only like with like.** Several instances of one missing guard make one issue
  with several locations. Seven course edits across five modules make five issues.
- **Ordered sub-steps are fine**, when one issue needs a sequence (for example, cancellation
  first, then stop rules, then judge calibration). Write them as an ordered list under
  `Done when`. If a step could be accepted alone, it is a separate issue.

## 3. Labels: maturity and sequence

The filer sets every **maturity** label that applies, beside `backlog`. When none applies, the
issue carries only `backlog`:

| Label | When | What may happen next |
|---|---|---|
| `needs-repro` | Evidence is `read` or `inferred` | Reproduce on the default branch first. Planning or fixing waits until the issue says `reproduced` or is closed as not a defect |
| `needs-decision` | A design choice, an open gate, or a promotion into template defaults is undecided | Nothing is built until the decision is recorded (dated, quoted: `decision-record-shape.md`) |
| `needs-measurement` | The claim or threshold rests on a number nobody has measured | The measurement is its own issue. Thresholds and quality claims wait for it |
| `ready` | Granted by triage after the definition-of-ready check, once no `needs-*` label is left | Can be planned and built |

The filer never sets `ready`. If filing could grant it, the readiness check would be a formality
(`design-roadmap` Step 5 says the same). Removing a `needs-*` label takes the evidence that
clears it: the reproduction output, the decision record, or the measurement.

`needs-owner` (an existing label in kiez, librarian and galactus) is separate and can sit
beside any of these. It means a human has to do the step.

**Sequence labels** `cycle-1`, `cycle-2` and `cycle-3` are set by triage, never by the
filer. They record where a backlog review put the issue. Filing an issue never decides its
priority.

Create the labels once per repo (idempotent):

```bash
for l in "needs-repro:C5DEF5:Finding was read, not run: reproduce on the default branch first" \
         "needs-decision:D4C5F9:Needs a design decision or an open gate resolved first" \
         "needs-measurement:BFD4F2:Rests on a number nobody has measured yet"; do
  IFS=: read -r name color desc <<<"$l"
  gh label create "$name" -R <owner>/<repo> --color "$color" --description "$desc" --force
done
```

guacamayo's board auto-fix removes only `in-progress` and `in-review` (`src/telemetry/actions.py`
`_UNAMBIGUOUS_FIX`). These labels are outside that set and survive it.

## 4. Body

```markdown
## Problem
<what is wrong or missing, for someone who has not read the audit>

## Evidence
<reproduced | read | inferred>: <command + output, or path:line + quoted span, or source + reasoning>

## Done when
<one observable result; for a guard, the test that fails when the guard is removed>

## Depends on
<#N / owner/repo#N with what it provides, or "none">

## Shared policy
<the contract section this follows, or "none" (see §6)>

## Template capability            (galactus and generated projects only; omit elsewhere)
<copier flag, default-on or opt-in, and the catalog's "not verified" note it inherits>

## Not verified
<what this issue claims but nobody has checked, one line each, or "nothing">
```

`Depends on` always appears, even as `none`. A blank looks like nobody checked; `none`
says somebody did.

## 5. Rules triage and the phases apply

- **A guard issue proves the guard can fail.** `Done when` names a test that goes red if
  the guard is removed or bypassed. A gate with no active check must fail, not pass. The
  galactus template tests `test_render_skip_fails.py` and `test_eval_gates_fail_closed.py`
  are the pattern.
- **Paid runs come last and are separate.** Write the no-spend contract tests first. The
  live run is its own issue, labelled `needs-decision`, with a cost ceiling the owner
  approves (contract 2 in galactus `CLAUDE.md`).
- **The phases read the maturity label.** `/proto-research` and `/workflow-research` begin
  a `needs-repro` issue by reproducing it, and stop at the reproduction result. They do not
  start on a `needs-decision` issue. See their start sections.
- **Umbrella issues stay in step.** An umbrella's checklist links each box to the issue
  that does the work. A box is ticked only when the linked issue closes, and the phase that
  closes the issue ticks the box (`/proto-review` and `/workflow-review` exits). When an
  umbrella item has no detailed issue, the item is the unit of work and says so.

## 6. Shared policies: link, don't redefine

Some issues are about a policy that galactus, kiez and librarian share. These link to the
shared reliability contract ([ramseywise/galactus#81](https://github.com/ramseywise/galactus/issues/81)) under `Shared policy`, and do not write their
own version:

- error categories and which are retryable
- one deadline across retries and fallback
- tool errors kept distinct from results
- spend reservation, settlement, release and recovery
- cancellation on disconnect
- eval failures never counted as scores
- human approval for paid actions and production changes

The same goes for untrusted text entering a model (retrieved, scraped or repository-supplied),
which shares one threat model ([ramseywise/galactus#67](https://github.com/ramseywise/galactus/issues/67)). Each repo still tests its own
implementation; what it shares is the rule.

## 7. Template capabilities (galactus)

An issue about a capability in `template/` (anything with a copier flag in
`template/.claude/skills/add-capability/references/capabilities-catalog.md`) also states:

- **The flag and its default.** Whether the capability is on in every generated project or
  opt-in. Changing that default is `needs-decision`, never a refactor. It changes what
  every rendered repo inherits.
- **What the catalog says is unverified.** Catalog entries record limits such as "tested
  with a stub SQS client only, no live AWS run" (job-queue) or "the router's parse rate
  has not been measured on a live model" (agent-topology). Each limit is a
  `needs-measurement` issue or a line under `Not verified`. It is never dropped.
- **Flags copier does not record.** A flag with `when: false` (for example `agent_topology`)
  is absent from `.copier-answers.yml`, so `copier update` without it removes the files.
  An issue that depends on such a flag says so.

---

## Not verified

- No hook or test enforces this shape yet. A `gh issue create` guard that rejects a body
  with no `## Evidence` or no maturity label would be the strongest layer (galactus
  `CLAUDE.md`: hook > instruction). Not written.
- guacamayo's consistency checks do not yet flag an umbrella box ticked while its linked
  issue is open. Not written.
- The labels exist as of 2026-12-26: `needs-repro`, `needs-decision` and
  `needs-measurement` in galactus, kiez, librarian and guacamayo; `cycle-1` to `cycle-3` in
  galactus, kiez and librarian. No repo has yet applied `needs-measurement` to an issue.
