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
