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
