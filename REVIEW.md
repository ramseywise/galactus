# REVIEW.md

What a reviewer needs from this repo, in one place. It restates `CLAUDE.md` for a reviewer
and adds nothing to it. **Where the two disagree, `CLAUDE.md` wins**, resolved in its
order (dated user decision, contract, hook/test/schema, narrower and stricter rule). A
difference found here is a bug in this file.

## Block on

A finding that breaks one of these is a `blocker`, and carries a `protects` naming it.

1. **Code counts, the model writes content.** A length, sum or balance the model emits
   when code could have computed and handed it over.
2. **No destructive or external action without a stored approval** the requester cannot
   grant.
3. **Credentials in the context window**, or tenant scope taken from a model argument
   instead of the session.
4. **The evaluator inside the agent's write boundary.**
5. **Abstaining treated as an error branch** instead of a legitimate terminal state.
6. **A check that cannot run widening access or destroying state.** An unreadable limit,
   auth lookup or setting must make spend and write paths refuse.
7. **Secrets in the diff** (keys, tokens, `.env` contents). `secrets_scan.sh` is the
   hook; a reviewer does not rely on it having run.
8. **A commit on `main`**, or `pip install` in place of `uv add`.
9. **A weakened hook, test or schema** (a deleted assertion, a widened allow-list, a
   skipped test) with no stated reason.

## Human approval required

Merge only after Ramsey has read the change, whatever the verdict says:

- Any change under `.claude/hooks/`.
- Any change to `.claude/settings.json`.
- Any change to a `template/**/guards*` file. The pattern also matches runtime code
  (`guards.py`, `guards.ts.jinja`), not only hooks; shipped hooks under
  `template/.claude/hooks/` are not covered by this line.
- A change to one of the six contracts, or to a spec's stated rule (a design change, not
  a refactor).
- Anything that spends money or acts outside the repo.

These paths also force the Full review scope (`review/scope.py`).

## Output format

- Findings use the canonical schema in
  `.claude/skills/review-shared/references/finding-schema.md`. A blocker carries
  `protects`.
- The verdict is computed by `uv run python -m review.cli verdict --run-gates`, never judged.
- State the highest verification rung reached and list what sits above it as not
  verified (`.claude/specs/verification.md`).
- Be terse: one or two sentences per finding, each quoting the source line it cites.
