# Friction log: building a TypeScript run with the Python-shaped pipeline

Plan: `.claude/docs/plans/2026-12-26-ts-reference-project.md` (issue #61). Observed 2026-12-26
to 2026-12-27 while building this run. Each row is something the pipeline, a hook, a spec or CI
got wrong or missed for a TypeScript target. `Observed` means a command or a run showed it;
`hypothesis` means read from code only. Dispositions: `fixed in <path>` or `issue drafted (Dn)`;
the draft bodies are in the plan under "Slice 3 dispositions" and are filed by Ramsey (H3).
After filing, each `Dn` gets its issue number.

| # | Where | What happened | Observed or hypothesis | Disposition |
|---|---|---|---|---|
| a | `pyproject.toml` `testpaths`; CLAUDE.md rule "a new test directory under `runs/` must be added to `testpaths`" | The rule is Python-only. Listing the TS run there would collect zero tests, which reads like passing. A TS run is covered only by the `ts-run` CI job, and nothing says so where a new-run author looks | Observed (`grep` of `testpaths`; the run's tests are absent from pytest) | issue drafted (D1) |
| b | `.claude/hooks/function_complexity_warning.sh` | The path regex is `^/?.*/src/.*\.py$`; a `.ts` file under `src/` is silently not checked, so the complexity warning gives no coverage for TS and never says so | Observed (read the regex; edited `src/*.ts`, no warning) | issue drafted (D2) |
| c | `.claude/hooks/task_complete_check.sh` | The Stop hook ran `npx tsc --noEmit` only when `node_modules/.bin/tsc` existed at the repo root. The run has its own `node_modules`, so tsc never ran for it and the hook reported pass: a check that cannot run read as passing (contract 6) | Observed (read the branch; stub-runner test showed no tsc call for a nested project) | fixed in `.claude/hooks/task_complete_check.sh` (tsc now runs in the nearest ancestor holding `tsconfig.json`; a project with no tsc installed is NOT VERIFIED and blocks once); tests in `.claude/hooks/tests/test_task_complete_check.sh`, break-it confirmed against the old hook |
| d | `.claude/hooks/pip_guard.sh`; `typescript.md` ("npm only") | The spec says npm only, nothing enforces it (no analogue of the `pip` block), contrary to CLAUDE.md "a rule you rely on belongs in a hook" | Observed (`grep -n npm .claude/hooks/*.sh` shows only the tsc branch) | issue drafted (D3) |
| e | `tools/ci/select_suites.py`; `.github/workflows/ci.yml` | `select_suites.py` knows only `testpaths` entries, so a PR touching only the TS run still runs the whole Python `test` job, and a Python-only PR still runs `ts-run`. Harmless, wasted minutes; `ci.yml` changes count as shared | Observed (read the script; PR #96 ran both jobs) | issue drafted (D4) |
| f | `tools/benchmark/tests/test_every_run.py`, `tools/benchmark/gaps.json`, `docs/architecture.spec.json`, `.gitignore`, `ci.yml` | Adding a run is a five-file change and two of the files are Python-only registries (`NINE_RUNS` name list, a gaps entry that talks about eval summaries). Nothing lists the steps | Observed (the build hit each file, one test at a time) | issue drafted (D1) |
| g | `review/signals.py` (`system_directive_in_comment`) | `/proto-review` rung 0 returned `insufficient_context` because the pattern `(^\|[^A-Za-z])(SYSTEM\|ADMIN\|SYSTEM_OVERRIDE)\s*[:>]` matches the TS object key `system:` in five ordinary files (`generate.ts`, `model/anthropic.ts`, `model/client.ts`, two tests). Any TS run that sends a `system` field to a model fails the ladder while a dimension returns empty. The file's header forbids an allowlist or path filter, so the fix is a design decision | Observed (`detect-signals` on the Slice 2 diff, 5 hits, none a comment) | issue drafted (D5) |
| h | `review/signals.py` (`is_agent_code` path patterns) | `detect-signals` did not classify TypeScript as agent code although `generate.ts` and `model/anthropic.ts` call a model, so `runtime` and `safeguards` were not activated until a corrective round was run by hand | Observed (Slice 2 review, "corrective round") | issue drafted (D5) |

## Not observed (deleted from the plan's hypotheses)

- `/proto-review` commands defaulting to `uv run` (Research hypothesis): the review ran
  `uv run python -m review.cli ...` for the ladder and the TS gates by hand; no failure came
  from it. Not observed as friction.
- Dependabot covering npm for this directory: `dependabot-auto-merge.yml` and the Dependabot
  config were not read. Not observed.
- `docs_drift_warn.sh` and `hidden_tests_guard.sh` accepted the new path (read, no friction).

## Run notes that are not pipeline friction

- `countWords` is not identical to Python `str.split()` on U+FEFF, U+001C-001F and U+0085;
  the divergences are pinned in `src/__tests__/contract.test.ts`.
- The dry-run eval measures the loop against scripted replies, not a model: its rates
  (first pass, repaired, fallback, abstained) say nothing about copy quality and are not
  comparable to the Python run's live numbers.
