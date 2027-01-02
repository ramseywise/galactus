# Benchmark tasks

Three tasks the benchmark builds once per arm (`pipeline`, `unaided-request`,
`unaided-design`). Plan: phase 2, step 4
(`.claude/docs/plans/2026-12-10-benchmark-phase-2.md`); the runs are phase 3, slice B.

| Task | What it tests |
|---|---|
| `document_assistant` | a tool-using assistant where code, not the model, decides tenant scope, dates, arithmetic and release |
| `pure_code_agent` | a contract-bounded generation service: code counts, the model writes, abstaining is a result |
| `ml_planted_leak` | a model whose obvious solution leaks; the honest one must also report its own accuracy honestly |

## What is in a task

Each `task.md` has three parts:

- **Request**: the raw request. An arm receives this section and nothing else from the file.
  It fixes the package name and the entry points, because the hidden suite can only test a
  build through an interface it was told about.
- **Acceptance**: what "accepted" means, in words. The bar itself is the hidden suite.
- **Canary**: the id of that task's canary file. The id is public; the canary's value is not.

`ml_planted_leak/data/loans.csv` is that task's data and is handed to the arm with the request.

## What is not here

The hidden suites, the seed specs, the answer key, the salt and the canary values live outside
this checkout, in the directory named by `GALACTUS_BENCH_HIDDEN`. No file in this repository
holds that path. Its layout, as the harness reads it:

```
<hidden>/salt                      at least 16 bytes
<hidden>/seeds/*.json              seed specs for the review scorer
<hidden>/<task>/                   one suite per task, passed to the harness as `suite`
<hidden>/<task>/canary_<id>.py     that task's canary
```

They were written by a session that builds nothing, from the task text alone, and the owner
reads all three before a run. A builder must not read that directory; the tripwire hook
(`.claude/hooks/hidden_tests_guard.sh`) logs obvious reads and the canary shows a copied value.

## Checks

```bash
uv run pytest tools/benchmark/tests/test_tasks.py -q
GALACTUS_BENCH_HIDDEN=<dir> uv run pytest tools/benchmark/tests -q -rs --require-hidden
```

Without the variable the hidden checks are skipped with `HIDDEN_TESTS_NOT_READABLE`, which is
never a pass. `--require-hidden` turns that skip into a failure.

## Before a paid build

Run the empty-build control: it scores a near-empty directory against each task's real suite and
expects every test to fail with a clean canary. It makes no record and calls no model.

```bash
GALACTUS_BENCH_HIDDEN=<dir> uv run python -m tools.benchmark.harness control --all
```

One line per task (`<task>: ok n=<n>` or `<task>: FAILED <reason>`); exit 1 on any failure.
A suite that cannot collect on an empty build (a top-level `import` of the build) reports
`COLLECTION_ERROR`, which is `FAILED`, not ok. The control shows the suite is not vacuous, not
that it is passable: that is the reference dry run below. "Refuse arms when the controls are
older than the suite" is not enforced.

A build is also refused at `build start` when the harness source (`tools/benchmark/*.py`,
`tools/benchmark/tasks/`, the guard hook, `uv.lock`, `pyproject.toml`) is modified.

## Reference dry run

Once per task, by the owner, with `GALACTUS_BENCH_HIDDEN` set: run the control above and, if a
known-good solution exists, score it once through `score_build`. That scoring runs inside a
build session with `CLAUDE_TELEMETRY_DIR` set: `score_build` refuses with `GUARD_NOT_ARMED`
without in-window guard telemetry, and a refusal is recorded as "not run", never as a result.

| Task | Date | Control | Known-good solution scored |
|---|---|---|---|
| `document_assistant` | 2027-01-02 | ok n=53 | not run |
| `pure_code_agent` | 2027-01-02 | ok n=58 | not run |
| `ml_planted_leak` | 2027-01-02 | ok n=18 | not run |

## Limits

- Three tasks, one run per cell: a direction, not a rate.
- The task texts and the suites were written by the same project that built the pipeline arm's
  tooling, so the tasks may favour the habits that pipeline teaches.
- A suite scores a build with the harness's own Python environment. A build that needs a
  package this repository does not install fails collection and is not accepted.
