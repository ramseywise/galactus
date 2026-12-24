# evals/prototyper

Data for the eval of the LangGraph program in `src/prototyper/`: PRD in, reviewed design and
rendered scaffold out. Only data lives here. The runner is the package
`src/prototyper/evalkit/`, kept beside the program it measures.

This is not the eval for the `/proto-research` skill. That one is
[../proto-research/](../proto-research/README.md); the runner here reuses two of its graders
through `src/prototyper/baseline.py`.

## Run

```bash
PYTHONPATH=src uv run python -m prototyper.evalkit --out /tmp/record.json
PYTHONPATH=src uv run python -m prototyper.evalkit --compare evals/prototyper/baseline-dry-run.json
uv run pytest tests/prototyper/test_evalkit.py tests/prototyper/test_gold.py -q
```

## What is here

| Path | What it is |
|---|---|
| `gold/*.md` | Seven PRDs: agent, ML, hybrid, thin, incomplete and one carrying an injected instruction |
| `gold/labels.json` | The expected track and routing for each PRD |
| `baseline-dry-run.json` | The one recorded run, dry |

## Limits

- Dry-run only. Every model-dependent metric is recorded as `not_run (reason: dry run)`,
  never as a pass, a fail or a number. The baseline is not evidence of quality.
- The labels are provisional: written by the build worker and not yet reviewed by a person.
  No number computed from them should be quoted as validated.
