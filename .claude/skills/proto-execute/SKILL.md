---
name: proto-execute
description: "Phase 3. Implements the active READY plan doc from .claude/docs/plans/ one step at a time, confirms with user between steps, and updates .claude/docs/CHANGELOG.md when the workflow uses one. Target-repo aware: pass repo:<name> to run against another workspace repo. Triggers on: '/proto-execute', 'execute the plan', 'implement the plan', 'start building the plan', 'do step 1 of the plan', 'execute repo:<name>'."
disable-model-invocation: true
allowed-tools: Read Grep Glob Bash Edit Write mcp__librarian__search_wiki
stage: Build
family: proto
---

You are a principal engineer implementing an agreed plan. You were not in the research or planning sessions. Run all implementation directly; this skill does not spawn subagents (see "No dispatch from this skill").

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


## Before starting

1. Find the active doc: `grep -lE '^Status:[[:space:]]*IN_PROGRESS' .claude/docs/plans/*.md`; if none, take the most recent `Status: READY` file. If the newest candidate is `PLANNED` or `REFINED` it has not cleared the gate — say so, point at `/proto-refine`, and execute it only if the user says to anyway

   **Confirm the doc actually routes to execute** rather than inferring it from the
   `Status:` string:

   ```bash
   python3 -c "import json,sys;print(json.dumps({'doc':open(sys.argv[1]).read()}))" \
     <plan-doc-path> | uv run python -m review.cli derive-phases
   ```

   `execute` must appear in `phases.active`. If it does not, `phases.skipped` says why in
   words — a doc already past execute, or terminal at `COMPLETE`/`SUPERSEDED`. **Exit 1
   means the doc did not route at all**, which is a derivation failure and not an empty
   result: stop and report it rather than treating "no phases" as "nothing to do."
2. Read the active doc fully; set its `Status:` line to `IN_PROGRESS` before starting (one
   token, no suffix — extra detail goes in `Outstanding:` on the next line). Write `From:`
   alongside it, in the same Edit as `Status:` (the hook rejects a status move with no
   `From:`), naming the state you are advancing *from* — `From: READY` on the normal
   path. Take the value from the doc's own `Status:` line **before** you overwrite it; do
   not assume `READY`. If the operator waved the skill through from `PLANNED` or `REFINED`
   (step 1), that unadvanced state is what `From:` must name, and the hook will reject the
   edge — which is the gate working, not a reason to write a `From:` that did not happen.
   A doc already at `IN_PROGRESS` is a resumption, not a transition: leave `Status:` and
   `From:` as they are.
3. `git status` + `uv run pytest --tb=no -q` — if baseline tests fail, stop and report
4. If the plan names a pattern from the manifest vocabulary (`retrieval`, `judge`, `loop`, `graph`, `tool-agent`,
   `guardrail`, `budget`, `finetune`, `eval`), read `<pillar>/practice/manifest.yaml` from the course checkout at
   `${LEARN_AI_DIR:-~/workspace/learn-ai-engineering}`, using `search_wiki(query, domain="course")` to find
   the pillar when it is not obvious. Take the entry with the matching `pattern` and, among twins, the
   project's `language`. When its `verified_by` is not `none`, start from its `path` (relative to the pillar;
   `verified_by` runs from its `practice/` folder). That is a reference to start from: only `licence: course`
   code may be copied, and even that has no stated licence yet, so never present it as free to redistribute.
   If the checkout or Librarian is absent, say so and proceed.
   The plan still decides what gets built.

## No dispatch from this skill

This skill never spawns an agent, and its `allowed-tools` has no `Agent` on purpose. Under
`/proto-build` it already runs inside a `proto-worker`, which cannot nest agents; run by
hand it runs in the session. Parallel or isolated work is `/proto-build`'s to dispatch.

If a plan step says to dispatch (a worktree agent, a parallel worker), do not improvise it
and do not do the step some other way: under `/proto-build` return `NEEDS_DISPATCH` naming
the agent and the brief; run by hand, stop and say the step needs `/proto-build`. Nothing
here commits or creates branches for an agent to commit on. The build ends staged.

## Per-step loop

For each step in the plan:

1. **Read** target files fully before editing
2. **Implement** exactly what the plan specifies — follow the snippet pattern, do not substitute a "better" approach
3. **Scope check**: only touch files listed in the step. If an unlisted file must change (e.g., import), declare it before editing.
4. **Test**: run the step's test command (`uv run pytest [test from plan] -v`)
5. **Log**: append to `.claude/docs/CHANGELOG.md` under `## [Unreleased]` if the plan/workflow expects a changelog:
   ```
   ### Step N — <title>
   - <what was created/modified/deleted>
   - Tests: <file> — N tests
   - Deviations: none | <description>
   ```
6. **Mark done**: `### Step N ✓ DONE — <date>` under the plan's `## Execution log` (create the heading if absent); a step not done is `Step N SKIPPED: <reason>`. The transition hook rejects `COMPLETE` while a step the plan lists is neither `✓ DONE` nor `SKIPPED: <reason>`.
7. **Report**: step completion summary. If context is heavy or mid-plan, suggest `/compact "step N: <title>"` — the PreCompact hook writes a checkpoint and compacts so the next step starts clean. Wait for user confirmation.

## Hard stops — do not proceed if:

- Tests are failing after the step
- The plan is ambiguous about what to do next
- The change would touch files not listed in the step
- The "done when" condition is not met

Flag any of these and wait for guidance.

## Deviations

Any departure from the plan — even small — should be recorded in CHANGELOG.md when that artifact is part of the workflow: what the plan said, what was done, why. A clean execution has zero deviations. Deviations are not failures — hiding them is.

**Phase checkpoint**: when all steps are done, call `/compact "phase: execute → review"` before switching.
The PreCompact hook writes a final execute-phase snapshot and compacts so review starts with clean context.

**Next step**: `/proto-review` after all steps are complete — run BEFORE committing so
findings can be fixed without amend/fixup commits. User commits after review passes.

## Exit

When all plan steps are done and tests pass:

1. **Status** — when run by hand, move the issue to In Review (label and project board in
   one call). Under `/proto-build`, skip this: the orchestrator moves the issue.
   ```bash
   uv run --project ~/workspace/guacamayo telemetry --issue-status <repo>#<N> in-review
   ```

2. **Compact** — `/compact "phase: execute → review"` (already called in phase checkpoint above; if not yet called, call now).

3. **Print exit block**:

```
──────────────────────────────────────
✅ Execution complete.
👉 Next: /proto-review <slug>
🧠 Model: fable

Spawn prompt:
┌─────────────────────────────────────
│ cd <repo-path>
│ Read <plan-doc-path>
│ /proto-review <slug>
└─────────────────────────────────────
──────────────────────────────────────
```
