---
name: proto-review
description: "Phase 4 review — plan fidelity + multi-reporter code review + DoD assessment + merge verdict. Run BEFORE committing (pre-commit quality gate) so fixes avoid amend/fixup commits. Also usable for PR reviews. Triggers: 'review PR #42', '/proto-review', '/proto-review my-feature', 'check the PR', 'review the diff', 'code-pr 42'."
skills: [review-shared]
allowed-tools: Read Grep Glob Bash Agent mcp__librarian__read_page
stage: Review
family: proto
---

Review implementation against plan (if one exists) AND review code quality via
multi-reporter orchestration. Primary use: pre-commit quality gate after `/proto-execute`
(review before committing so fixes are clean, not amend/fixup). Also handles standalone PR reviews.

`$ARGUMENTS` — one of:
- A PR number or URL (`42`, `#42`, `https://...`) → PR review mode
- A work-item slug (`my-feature`) → plan-doc review mode
- Empty → discover: match `^Status:[[:space:]]*IN_PROGRESS`, else `gh pr list`

## Target repo

All paths resolve against a **target repo**:

1. A `repo:<name-or-path>` token anywhere in `$ARGUMENTS` (strip before routing)
   — bare name resolves to `~/workspace/<name>`.
2. Otherwise, the repo containing the cwd.
3. In a meta/workspace-root session with no `repo:` token, ask which repo.

Run commands with the target as working dir. Artifacts land in the TARGET repo's
`.claude/docs/plans/` so that repo's own sessions find them.

---

## Stage 0: Scope Detection

**First — the resolution path.** If the active plan doc is already `Status: EXECUTED` with
`Review: pending`, this is a *re-invocation to resolve a pending review*, not a request to
review again. Resolve it and stop:

```
Review: passed
Review-ref: self
Completed: YYYY-MM-DD
Status: COMPLETE
From: EXECUTED
```

Write all five lines in **one** Edit (`Review-ref:` is `self`, the path of the review you
ran, or a run id; the transition hook rejects `COMPLETE` without one, and rejects it while
a step the plan lists is neither `✓ DONE` nor `SKIPPED: <reason>`). The hook validates `COMPLETE` by value, not presence —
it rejects `COMPLETE` unless `Review:` reads `passed` and a `Completed:` date is present — so
an edit that lands `Status: COMPLETE` before flipping `Review:` is blocked rather than
leaving a doc that reads "done" over a review that never resolved.

Confirm the pending review's findings were addressed before writing `passed` — if they were
not, say so and leave `Status:` at `EXECUTED`. Never write `COMPLETE` in the same pass that
writes `EXECUTED`: a skill cannot write both ends of an edge it is the midpoint of, and the
`EXECUTED → COMPLETE` edge means "a human read the review and accepted it."

Otherwise, compute the review scope with the CLI. Do not apply rules by eye:

```bash
# stdin: changed paths, one per line (git diff --name-only main...HEAD)
git diff --name-only main...HEAD | uv run python -m review.cli scope \
  --branch "$(git branch --show-current)" \
  --plan-doc "$(find .claude/docs/plans/ -name "*<branch-slug>*" | head -1)" \
  --commit-types "<comma-separated types from git log main..HEAD>"
```

It prints `{"scope": "full" | "lightweight", "rule": "..."}`. Name the `rule` on the Stage 0
line of the report. The order lives in `review/scope.py`: no paths, then a sensitive path
(`.claude/hooks/`, `.claude/settings.json`, a `guards*` file under `template/`), then a
`bug/` or `spike/` branch, then a plan doc, then a `feat` commit; otherwise lightweight.
Shipped hooks under `template/.claude/hooks/` are not on the sensitive list. If the CLI
exits nonzero or prints nothing, use `full` and print `rule: scope-cli-failed`: a check
that cannot run does not choose the lighter review.

| Scope | What runs | What's skipped |
|-------|-----------|----------------|
| **Full** | All stages (1-8) | Nothing |
| **Lightweight** | Context brief (slim), lint/tests, worktree check, DoD, verdict | conditional dimensions, plan fidelity |

The review artifact is always written regardless of scope.

## Stage 0.5: Worktree & Branch Cleanup Check

Before reviewing code quality, verify the workspace is clean:

1. **Leftover worktrees**: `git worktree list` — any worktrees beyond the main checkout are leftovers from agent runs. Flag as `merge_impact: important` finding if they contain uncommitted changes, `nit` if empty.
2. **`worktree-agent-*` branches**: `git branch --list 'worktree-agent-*'` — these are auto-generated branches from `isolation: "worktree"` that bypassed the branch convention. Flag as `merge_impact: blocker` — commits on these branches must be cherry-picked onto a named `{PREFIX}-{NUM}-slug` branch before review can proceed.
3. **Unmerged agent branches**: check for branches matching the current work item that haven't been merged into the current branch (e.g. `GUA-18-*` branches when reviewing `GUA-23-*`). Flag unmerged branches as `merge_impact: blocker`.
4. **Stale tracking branches**: `git branch -vv | grep ': gone]'` — remote-deleted branches still tracked locally. Flag as `nit`.

Report findings in Stage 7 under a "Workspace Hygiene" subsection.

## Stage 1: Context Brief

Produce a context brief (per `review-shared/references/context-brief.md`). Gather:

1. **PR metadata** (if PR mode): `gh pr view <number> --json title,body,headRefName,baseRefName,labels,reviewRequests`
2. **Diff**: `gh pr diff <number>` (PR mode) or `git diff main...HEAD` (plan mode)
   Before dispatching, run `.claude/skills/review-shared/scripts/brief_size.sh main`: over the cap, split the review by path (size rule in `context-brief.md`).
3. **Changed files**: from PR or git diff
4. **Repo context**: read CLAUDE.md, check for SANYI.md, check for Refs: line
5. **CI status** (PR mode): `gh pr checks <number>`
6. **Callers of changed symbols**: Grep for function/class names from the diff
7. **Review profile**: infer `general` or `agent-system` from imports and file paths.
   Agent-system if any changed file imports LLM/agent frameworks or lives under `agents/`,
   `*_agent/`, `prompts/`.
8. **Plan doc** (if exists): find matching `.claude/docs/plans/*.md` by slug or branch name.
   If found, read `## Plan` section for fidelity check.

Fill the context brief template. Unknown fields = "unknown", not guessed.

## Stage 2: Plan Fidelity (conditional — skip if no plan doc)

For each plan step:

| Plan said | Code shows | Tests | Status |
|-----------|-----------|-------|--------|
| Step 1: ... | [actual] | PASS/FAIL | Match / Deviation / Missing / Missing (claimed done) |

A `Step N ✓ DONE` mark in the plan's execution log is a claim, not evidence. Re-derive
every status from the diff and the tests, whatever the marks say. A step marked done with
no matching code in the diff is `Missing (claimed done)`: a finding with
`merge_impact: blocker` and a non-empty `protects` naming the plan step.

Plan-fidelity findings go into the Stage 6 `findings` list, which requires a `reporter`.
They carry `reporter: intent` and an `IN-` id, so `review.cli verdict` accepts them and a
`Missing (claimed done)` blocker yields `request_changes`.

### Course grounding paths

When running Stage 2 course grounding or stub detection: read references/stage-2-grounding-and-stubs.md first.

## Stage 3: Dispatch Reporters

### Dimension scan

**First, compute which dimensions are active.** Do not decide this by reading the diff
yourself:

```bash
# stdin: the changed-file list as a JSON array of paths
echo '["path/one.py", "path/two.ts"]' | uv run python -m review.cli detect-signals
```

It returns `{signals, active, skipped, injection_hits}` — the active dimension list, a
`skipped` map of `dimension → reason`, and any injection hits found in the changed files.
**Keep `injection_hits`**: Stage 6 needs it, and it is not recomputed there. Seven
dimensions are always on (`intent`, `correctness`, `silent_failure`, `testing`, `safety`,
`architecture`, `performance`); `runtime` and `safeguards` activate on agent-system signal,
`contracts` on a `SANYI.md` at the repo root, and `leakage` on an ML-code signal. **Carry the
skipped map forward verbatim** — Stage 7 §11 must account for all eleven dimensions, and a skip
without its reason is indistinguishable from an omission.

**Then dispatch `review` once per active dimension — every dispatch in a single message,
`run_in_background: false`.** One message is what makes them concurrent; the foreground
qualifier is what makes you wait for them. Background dispatches let Stage 4 merge before
the reporters return, which reads as a clean review of findings that had not arrived yet.

Each dispatch gets **exactly one** `review-*` dimension, named explicitly, plus the
Stage 1 context brief. Never load two dimensions into one dispatch — the ID prefix is what
proves which skill loaded, and a dispatch carrying two has no unambiguous prefix.

| Input to each dispatch | Value |
|---|---|
| Dimension | exactly one `review-*` name (table below); the reporter reads `review-shared/dimensions/<name>.md` |
| Files | the changed-file list — **the pre-screened subset** for conditional dimensions |
| Diff | from Stage 1; the reporter never re-derives it |
| Repo context | review profile + repo-context facts from Stage 1 |

The eleven dimensions, their files under `review-shared/dimensions/`, and what activates each:

| Dimension | File to load | Active when |
|---|---|---|
| intent | `review-intent` | always |
| correctness | `review-correctness` | always |
| silent_failure | `review-silent-failure` | always |
| testing | `review-testing` | always |
| safety | `review-safety` | always |
| architecture | `review-architecture` | always |
| performance | `review-performance` | always |
| runtime | `review-runtime` | agent-system signal |
| safeguards | `review-safeguards` | agent-system signal |
| contracts | `review-contracts` | `SANYI.md` at repo root |
| leakage | `review-leakage` | ML-code signal |

`detect-signals` decides the right-hand column — do not re-derive it by eye. The file
name is hyphenated even where the dimension is underscored: `silent_failure` loads
`review-silent-failure`.

Conditional dimensions get the file subset that triggered them, not the full list:
`runtime` and `safeguards` see the agent-system files, `contracts` sees the files covered
by contract entries. Handing a conditional dimension the whole diff invites findings from
outside the remit that activated it.

This is a fan-out/fan-in: N nodes with distinct remits, different context, and read-only
tools, joined by this skill. The separation is the point — **the reporters never see each
other's findings, and none of them grades its own work.** You are the orchestrator; you do
not also report.

**When the diff exceeds 25 changed files**, say so in the report and treat dimension
coverage as degraded: per-dimension attention thins as the file count grows, so an
`approve` on a large diff is a weaker claim than the same verdict on a small one. Consider
splitting the review rather than raising the ceiling.

### Recording dispatch outcomes

When running recording dispatch outcomes or a bounded corrective round: read references/dispatch-outcomes-and-corrective-round.md first.

### Lint and tests
Run `make lint` / `make test` if available; fallback to stack-specific commands
(`uv run pytest --tb=short -q`, `npx tsc --noEmit`, etc.).
Record pass/fail. Test failures become findings with `merge_impact: blocker`.

## Stage 4: Merge

1. Collect findings from every reporter that returned.
2. **Dedupe by `(file, lines, claim.title)`.** Two reporters flagging the same line is
   corroboration, not two problems — keep one finding and record both sources. Never
   drop a finding whose location merely *overlaps* another; only exact-location matches
   on the same claim collapse.
3. Prepend plan-fidelity findings from Stage 2 (`reporter: intent`, `IN-` ids; they are
   produced in-session, not dispatched).
4. Prepend lint/test failure findings.
5. Re-rank: blockers, important, suggestion, nit.

Preserve each finding's `severity.source_native` verbatim through the merge. You may
adjust `merge_impact` when cross-reporter context changes the picture — a `hypothesis`
from one reporter corroborated by another's `verified` finding is stronger than either
alone. Say so in the report when you do; a silently adjusted severity is unreviewable.

A `contracts` finding is the one exception: its `merge_impact` is fixed by its
`violation_code` through `_MERGE_IMPACT` in `review/validate.py` and is not adjustable
here. Arguing a `BY-2` down to a nit is exactly what that table exists to prevent.

The merged list is **session state.** Per-round summaries are written to
`.claude/notes/review-history/` only (git-ignored), never findings JSONL in the repo. After
the merge, pipe each finding's `id`, `file`, `quoted_span`, `merge_impact` as a JSON list to
`uv run python -m review.cli carry --slug <slug> --round <N>`: it saves
`round-N.jsonl` and returns `new`, `still_open` and `span_gone` against round N-1. `span_gone`
is not `addressed`: a rewritten or moved defect also loses its span.

## Stage 5: DoD Assessment

When running Stage 5 (DoD assessment): read references/stage-5-dod.md first.

### Stage 5b: Issue completion (when the work has an issue)

A review that passes the code and never opens the issue is how a PR merges with work left
over. Find the issue number (the plan doc, the branch name, the PR's closing reference);
with none, write "no issue" in the DoD section and skip this.

```bash
uv run --project ~/workspace/guacamayo telemetry --issue-ready <N> --repo <repo> --criteria
```

It prints the issue's done items, its Verify command and every unticked checkbox in the
body. Mark each item `met` (with the evidence: a `file:line` in the diff, a test that asserts
it, or command output from this run), `unmet`, or `not-checked` (visible only after merge or
deploy; say what would check it). Run the Verify command and record its exit code. Code that
looks as if it would work is not evidence. Exit 1 from the command means the issue does not
say when it is done: report that as an `important` finding.

Each `unmet` item is an `important` finding. End with exactly one link line, for the commit
message and the PR body: `Closes #<N>` when every item is `met` and Verify passed, otherwise
`Part of #<N>` followed by the remaining items.

## Stage 6: Judge — Merge Verdict

The verdict is **computed, not judged** — and computed by *running* the ladder, not by
reading it and deciding for yourself:

```bash
uv run python -m review.cli verdict < review.json
```

where `review.json` is the payload you assemble from the stages above:

```json
{
  "findings": [ ... ],             // the Stage 4 merged list
  "dispatch": [ ... ],             // one entry per dimension — see the entry shape below
  "injection_hits": [ ... ],       // carried from Stage 3's detect-signals — not recomputed
  "validation_failures": 0         // an integer: dimensions that failed validation twice
}
```

Each `dispatch` entry uses the field names in `ReporterDispatchEntry`
(`review/models.py`) — not the prose labels this skill uses elsewhere:

```json
{
  "reporter": "safety",            // the dimension name, not "dimension"
  "status": "completed",           // completed | skipped | failed | dropped — not "state"
  "finding_count": 0,              // findings this dimension contributed after validation
  "skip_reason": null              // required, non-empty, when status is "skipped"
}
```

All eleven dimensions get a row every run, including the skipped ones — an eleven-row table is
what Stage 7 reports, and rung 1 reads `status` across every row. `validation_failures` is
a **count**, not a list; passing a list crashes the CLI rather than being rejected cleanly.

It returns `{"merge_decision": "...", "would_downgrade": [...], "evidence": {"anchored": N,
"unanchored": M, "unanchored_ids": [...]}}`. `merge_decision` is the verdict. Write it into
the report as returned.

`would_downgrade` lists blockers that carry no `protects` (`apply_protects_rule` in
`review/validate.py`, `report` mode: the verdict is not changed by it). Once
`PROTECTS_MODE` is `enforce` the key is `downgraded` and those findings were already
`important` when the ladder ran. Either way, list the ids in Stage 7 and print each
blocker's `protects` verbatim.

`evidence` says how many findings had their quote matched against a cited line. An
unanchored finding (no start line, such as one about a missing file) is kept, but nothing
checked its quote: list each `unanchored_ids` entry in the report as **unverified
evidence**, apart from the anchored findings, and never describe the review's evidence as
checked without that count beside it.

**Do not reimplement the ladder in prose here, and do not adjust its output.** The rungs
live in `review/verdict.py` as a pure function precisely so the decision is reproducible
and testable rather than re-derived by a model each run. Rung 0 in particular — the
conjunction of an injection hit *and* at least one completed-but-empty dispatch — is not
something to eyeball; that is the whole reason it is code.

If the CLI errors or the payload will not validate, the review is `insufficient_context`.
A verdict you could not compute is not an approval.

You do not get to weigh the findings against each other here. If you believe a blocker is
overstated, the fix is to argue it down to `important` in Stage 4 — visibly, with a
reason — not to compute `approve` over the top of it.

## Stage 7: Report

When running Stage 7 (the report): read references/stage-7-report.md first.

## Stage 8: Action (read-only default)

When running Stage 8 (action): read references/stage-8-action.md first.

## Boundaries

- Never commit, push, or merge — Ramsey commits.
- Never auto-fix findings — report only. Fixes are the operator's call.
- Read-only by default; GH review submission requires explicit authorization.
- Per-reporter failures are reported (not retried infinitely), noted in dispatch summary.
- Review rounds are counted by `review.cli round-policy`, not by you: after each verdict, pipe
  one entry (`{round, verdict, blockers:[{reporter,file}], kind}`) into
  `uv run python -m review.cli round-policy --slug <slug>` and act on its `action`. `escalate`
  (a blocker theme recurring, or the third counted round) goes to the user. Exit 2 is
  `escalate`. When its output says `"history": "none"`, Stage 7 prints "no review history
  found; round count starts here". The history is machine-local (`.claude/notes/` is
  git-ignored).

## Exit

When the review verdict is **approve**:

1. **Status** — make sure the issue is In Review (a no-op when it already is):
   `uv run --project ~/workspace/guacamayo telemetry --issue-status <repo>#<N> in-review`
   Do not close the issue: a PR whose body says `Closes #<N>` closes it on merge.

2. **Compact** — call `/compact "phase: review → ship"` to shed review context.

3. **Print exit block**:

```
──────────────────────────────────────
✅ Review complete — approved.
👉 Next: git commit, then make ship
🧠 Model: n/a (user action)

Commit message ends with:  Closes #<N>      ← or: Part of #<N> (remaining: <items>)
  make ship copies that line into the PR body; the merge then closes the issue.

After merge:
  Umbrella: if an open issue's checklist links #<N>, tick that box (see below)
──────────────────────────────────────
```

**Umbrella reconciliation** (`.claude/specs/issue-shape.md` §5). When the issue closes, find
any open umbrella issue whose checklist links it:

```bash
gh issue list --state open --search "#<N> in:body" --json number,title
```

For each match, tick only the box that links `#<N>`, and keep the rest of the body unchanged:
fetch the body, change that one line from `- [ ]` to `- [x]`, and write it back with
`gh issue edit <U> --body-file`. Never tick a box whose linked issue is still open, and never
close an umbrella that still has unticked boxes. Print each umbrella you changed.

When the verdict is **request_changes**:

1. **Label sync** — keep `in-review` (changes are part of the review cycle).

2. **No compact** — stay in the same session to fix findings.

3. **Print exit block**:

```
──────────────────────────────────────
🔄 Review complete — changes requested.
👉 Next: fix findings, then /proto-review <slug>
🧠 Model: (same session)
──────────────────────────────────────
```
