# evals/proto-research

Scores the output of the `/proto-research` skill: does a research document stay within what
the task needs, and do its citations say what it claims they say. It is run over outputs from
before and after a change to the skill, and the two JSON files are compared.

This is not the eval for the LangGraph program in `src/prototyper/`. That one is
[../prototyper/](../prototyper/README.md). The two are linked in one direction:
`src/prototyper/baseline.py` loads `run.py` from this directory, read-only, to reuse its
citation and unsourced-number graders.

Until 2026-12-24 this directory was named `evals/prototyping`.

## Run

```bash
uv run python evals/proto-research/run.py --dry-run
uv run python evals/proto-research/run.py --outputs DIR
uv run python evals/proto-research/run.py --outputs DIR --judgments FILE_OR_DIR --json
uv run pytest evals/proto-research/tests -q
```

The metrics, what each can and cannot show, and the exit codes are in the docstring of
[run.py](run.py).

## What is here

| Path | What it is |
|---|---|
| `cases.jsonl` | Eight cases, each with a request and its minimum solution |
| `run.py`, `eval_*.py` | The runner, the deterministic metrics, the judge prompts and the report |
| `baseline-2026-11-04.json`, `baseline-outputs-2026-11-04/` | The one recorded baseline and the outputs it scored |
| `preflight-2026-11-04/`, `improvements-2026-11-04/` | A preflight on one case and a two-arm comparison on one case |
| `tests/` | Tests for the metrics and for judgment parsing |

## Limits

- Eight cases give a direction, not significance.
- The judges are experimental: their few-shot examples are hand-written and have never been
  calibrated against human labels.
- One baseline exists, from 2026-11-04. No run after a skill change has been recorded here.
