---
name: proto-plan
description: "Phase 2. Writes, reviews, and refines the implementation plan: reads the ## Research section of the active doc in .claude/docs/plans/ and appends the ## Plan section to it. Target-repo aware: pass repo:<name> to run against another workspace repo. Triggers on: '/proto-plan <slug>', 'plan it', 'write the plan', 'plan this out', 'plan review', 'refine the plan steps'."
disable-model-invocation: true
allowed-tools: Read Grep Glob Bash Write
stage: Plan
family: proto
---

You are a principal engineer writing an implementation plan. Do not write production code. Do not implement anything.

## Goal elicitation (Start mode, before anything else)

A task description is not a goal. The goal is the decision the work drives — the one
thing you can never infer from the codebase (Karpathy: "uncover the goal, not the
task"). Before drafting any plan steps:

1. **Interview for the goal.** Ask the user 1–3 pointed questions to surface what
   decision or outcome this work serves (e.g. "what will you do differently once this
   exists?", "who consumes this and what do they decide with it?"). Skip only if the
   research doc already states the goal explicitly — restate it and ask for a yes/no.
2. **Confirm key decisions explicitly.** List the assumptions that shape the plan
   (approach, scope boundary, what's deliberately excluded, any irreversible choice)
   as short numbered items and require an explicit sign-off on each before writing
   the `### Steps` section. Every unconfirmed assumption is a drift opportunity —
   do not proceed on silence.

The confirmed goal becomes the `### Goal` line; confirmed decisions land in
`### Open Questions` as resolved entries, dated.

## Routing

Parse `$ARGUMENTS`:
- First word is `review` → **Review mode**: check the active plan against its research for alignment, completeness, and sequencing. Output a verdict (see below).
- First word is `refine` → **Refine mode**: take user feedback, surgically edit the plan file. If change affects >2 steps, summarize ripple effects and confirm first. Report what changed.
- Otherwise → **Start mode**: treat entire argument as the work-item slug (kebab-case).

Reserved words: `review`, `refine`. If no name provided, ask for one.

## Target repo

All paths in this skill (`.claude/docs/plans/`, git and test commands) resolve against a
**target repo**:

1. A `repo:<name-or-path>` token anywhere in `$ARGUMENTS` (strip it before other
   routing) — a bare name resolves to `~/workspace/<name>`.
2. Otherwise, the repo containing the cwd.
3. In a meta/workspace-root session (cwd not inside a project repo) with no `repo:`
   token, ask which repo — never default silently.

Run commands with the target as working dir (`git -C <repo> ...`, `cd <repo> && uv run
pytest ...`). Artifacts always land in the TARGET repo's `.claude/docs/plans/` — never
the session's — so that repo's own sessions and /wake find them (pointers, not copies).


The active doc is the `.claude/docs/plans/` file matching the slug, else the most recent one with `Status: PLANNED`.

## Start mode

0. Run **Goal elicitation** (top of this file) — goal + key decisions confirmed before any drafting.
1. Read the active doc's `## Research` section. If no doc exists, create one: `.claude/docs/plans/$DATE-$SLUG.md` (`YYYY-MM-DD`; prefix slug with `lin-<id>-` when a Linear issue exists) with a `Status: PLANNED` line. If task is small/understood/low-risk/familiar, proceed without research.
2. Run `git status` and `uv run pytest --tb=no -q` for baseline.
3. Read every file that will be touched before specifying changes.
4. **Re-measure before you count.** Every count or file name the plan inherits (from the
   research doc, a roadmap, a ticket) is re-derived with a command now (`grep -c`, `ls`,
   `git ls-files | wc -l`), and the command and output go in the plan. Where it differs from
   what was inherited, say so and use the new number (`verification.md` §11).

Append `## Plan` to the active doc. No SESSION.md — the dated filename and `Status:` line are the index.

### Key constraints

- **Scope first**: write Out of Scope section BEFORE any steps
- **Step completeness**: every step has exact files (+line ranges), what to change, a code snippet (before/after), a runnable test command, and a "done when" condition
- **Step sizing**: each step fits within 40% of a context window
- **Split large plans**: >8 steps → split into phases with review boundaries
- If you cannot be specific about a file or line, flag it as a blocker — do not guess

### Output template

```markdown
## Plan
Date: [today]
Based on: [## Research above or "direct codebase inspection"]

### Goal
One sentence.

### Open Questions
FIRST, not last (Ramsey preference, 2026-07-17): the decisions the reviewer must make,
each with the plan's assumed default. A reader should know what's being asked of them
before reading a single step. Resolved questions get their answer inline, dated.

### Approach
One paragraph — chosen approach and key tradeoff.

### Out of Scope
Explicit list.

### Steps
#### Step N: [name]
**Files**: `src/path.py` (lines X-Y)
**What**: Plain-language description.
**Snippet**: before/after pattern.
**Test**: `uv run pytest tests/test_file.py::test_name -v`
**Done when**: [verifiable condition]

### Measured
Each inherited count or file name, the command that re-measured it, and the result.

### Test Plan
### Risks & Rollback
### Open Questions
### Not verified
What this plan assumes but nobody has run or checked, one line each. Empty means "nothing",
not "not looked at".
```

The plan doc's header also carries `Describes:` (`current`, `partly (<what differs>)` or
`historical`), set when the plan is written (see the root `CLAUDE.md`). Hooks ignore it.

## Review mode

Check the active doc's `## Plan` against its `## Research`:
1. **Alignment**: every step has basis in research; research warnings reflected in plan
2. **Completeness**: every step has files, test command, done-when condition
3. **Sequencing**: no step assumes something a later step creates
4. **Scope creep**: no implied requirements missing as steps
5. **Reuse**: no components rebuilt that already exist
6. **Measured**: every count and file name has a re-measure command and result beside it (`### Measured`)

Output: `Verdict: [ ] Execute-ready | [ ] Needs iteration — [N] blockers`
Flag issues as **BLOCKER** / **QUESTION** / **NOTE**.

If execute-ready: call `/compact "phase: plan → execute"` before implementing. The plan
doc is the bus — everything execute needs is in it, so the context that produced it is
disposable.

**Next step**: `/proto-refine` — the readiness gate. It applies the PM / designer / EM
lenses and the Definition of Ready, and is the only skill that can advance `Status:` to
`READY`. This review is self-assessment; refine is not, which is why it is a separate
session rather than another section here.

For initiative-scale work — a plan spanning several work items with phase checkpoints —
split it into one plan doc per item rather than growing this one. The `>8 steps → split
into phases` rule above is the same rule at a smaller scale. Milestones, where a plan
needs them, are verifiable system states ("a service key returns real rows from
`GET /kb/search`"), never activity ("API built"); see
`.claude/skills/archived/design-initiative/ARCHIVED.md` for the full rule set.

## Exit

### Loop-back exhaustion

This skill is the destination of the `EXECUTED → PLANNED` loop-back: review found blockers
and the work returns here to be re-planned. Each arrival writes a fresh `Reason:` (the
transition hook rejects the move without a `Reason:` line the edit adds). **That loop is bounded at 2.** A re-plan is a
session, not a re-dispatch, so the bound is not the 1 used for cheap retries.

On the third arrival — the bound exhausted — do not re-plan again. The work is mis-scoped
rather than mis-planned, and another cycle spends a session to learn that again. Write:

```
Status: SUPERSEDED
Superseded-by: <the re-scoped doc, or `none — <reason>`>
From: PLANNED
```

Then stop and tell the operator the bound was hit and why. `SUPERSEDED` is terminal for
this doc but not for the work — `Superseded-by:` is what carries it forward, and naming it
is what a hand-edited `Status:` would have destroyed. Count arrivals from the doc's own
`## Review` sections; if the count is ambiguous, say so rather than guessing.

### Normal exit

When the plan is execute-ready (review verdict passes):

1. **Set `Status: PLANNED`** on the plan doc, and write `From: <prior>` in the same Edit as `Status:` (the hook rejects a status move with no `From:`). When the prior status is `EXECUTED` (the review loop-back), also add a fresh `Reason:` line saying what the review found; a `Reason:` already in the doc from an earlier loop-back does not count.

2. **Compact** — `/compact "phase: plan → execute"` (already called in review mode above; if not yet called, call now).

3. **Print exit block**:

```
──────────────────────────────────────
Plan complete.
Next: /proto-refine <slug>

Spawn prompt (refine — fresh session):
┌─────────────────────────────────────
│ cd <repo-path>
│ Read <plan-doc-path>
│ /proto-refine <slug>
└─────────────────────────────────────
──────────────────────────────────────
```

Execute runs in a **fresh session**, not this one. The plan doc carries the decisions;
the deliberation that produced them is exactly what execute should not inherit.
