# deep-research (thin run)

A demo of the template's deep research loop, not a result. It loads the template's real graph
(`agents/deep_research/graph.py`) and runs it over twelve synthetic documents in
`fixtures/corpus/` with a scripted model. No network, no spend, no live search.

```bash
uv run python runs/ai/deep-research/evals/run.py                 # 25 offline cases, exits non-zero on a failure
uv run python -m deep_research.cli --question "What was Northwind revenue in 2023?"   # needs src on the path; see below
uv run pytest runs/ai/deep-research/tests -q
```

The module form needs `runs/ai/deep-research/src` on `PYTHONPATH` (pytest gets it from
`pyproject.toml`). `--live` is not implemented and refuses.

## What the loop does

`plan -> search -> read -> (search again | cite) -> cite -> verify`. Code decides the loop and
the budget; the model only writes claims, each with the source id and an exact quote. Code then
checks that every quote is present in the text shown to the model, and cuts the rest.

## Limits (read before trusting an answer)

- The check proves **quote presence in the text shown to the model**. It does not prove the source
  is true, and it does not prove the claim follows from the quote (no entailment check). Kept
  claims are printed as "Quoted from these sources", with source id, quote and offset. Nothing is
  called verified.
- The sanitiser is a **best-effort filter, not a control**. A paraphrased injection passes it. One
  eval case shows that: the injected sentence is quoted by the scripted model and is displayed,
  labelled, with its source id and offset. That is accepted residue, not a fix.
- The claim check is token and sentence overlap, not meaning. A claim that recombines words from
  one sentence can pass; an honest claim in another word form is cut (no stemming).
- The caps (0.05 USD, 8 steps, 20000 input and 1000 output tokens) and the bytes-per-token
  estimate are unmeasured defaults.
- Offline only. Live search is an operator opt-in in the template and is never run here.

## Files

- `src/deep_research/paths.py` puts the template root on `sys.path` and loads the graph, the price
  table and the trajectory grader by file path; a missing file fails with its path.
- `src/deep_research/pipeline.py`, `cli.py`, `grading.py`, `prices.py`.
- `evals/cases.json` and `evals/run.py`: each case is graded on outcome, abstain reason and node
  order (the template's `grade_trajectory`, mode `exact`).
- The corpus sits under `fixtures/`, not `data/`: the repo ignores every `runs/**/data/*` path.
