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

## D1 harness

D1 runs the skill in three arms and scores them together: `baseline` (no retrieval, no tools),
`grounded` (course retrieval through `search_wiki` and `read_page`) and `no-grounding` (no
retrieval, the same prompt as grounded). This slice is offline: the model adapter is not built,
so `--approve-spend` exits 2. Everything below is exercised against fakes.

**Run layout.** `--outputs ROOT` is the run root. It holds one `ledger.jsonl` and one directory
per arm (`ROOT/<arm>/`), each with `<case>.md`, `<case>.transcript.txt` and
`<case>.sidecar.json`. A non-empty root with no ledger is refused.

**Flags** (all need `--arm` except `--sidecars`, which also works when scoring; `--arm` cannot be combined with `--dry-run`, `--emit-prompts` or
`--judgments`):

| Flag | Meaning |
|---|---|
| `--cap-usd N` | One cap for the whole run across all arms. Required, finite, above 0. |
| `--prices FILE` | The operator's price and limits JSON. Required. |
| `--retrieval-log FILE` | The Librarian `retrieval.jsonl`. Required with `--approve-spend`. |
| `--approve-spend` | Absent means a dry run: no call, nothing written, the plan is printed. |
| `--resume-after-stop` | Reopen a ledger that ends in a stop line. |
| `--sidecars DIR` | Where the scorer reads sidecars (default: beside the outputs). |

**Price file.** JSON with `model`, `as_of` (ISO date), `input_per_mtok`, `output_per_mtok`,
`context_limit_tokens`, `max_output_tokens`, `max_turns`, `max_retries`, and optionally
`cache_write_per_mtok` and `cache_read_per_mtok`. Unknown keys are refused. The reservation per
case is `(1 + max_retries) * max_turns * (context_limit_tokens * the dearest of input, cache
write and cache read + max_output_tokens * output) / 1e6`.

**Ledger and resume.** Each case writes a `reserve` line (fsynced) before the call and a
`settle` line after it; a cost that cannot be computed settles at the reservation, marked
`estimated`. A call is made only if spent plus one reservation fits the cap. A ledger that ends
in a stop line is refused unless `--resume-after-stop`. On rerun a case with no sidecar is
called; one whose sidecar matches its output is skipped; an unreadable or foreign sidecar, or an
output edited after its sidecar, refuses the run before any call.

**Resume lock.** The ledger's `start` line carries a settings fingerprint (model, the four
rates, `max_output_tokens`, `max_turns`, `max_retries`, `context_limit_tokens`, and a hash of
`eval_prompts.py`); each `reserve` line carries the case's prompt hash and the arm's tool
fingerprint (tool names and descriptions). A rerun against an existing ledger, a dry run
included, refuses before any call when one differs: `settings changed since the run started:
<key names>`, `prompt changed for <case>`, or `ledger has no settings fingerprint` for a
ledger written before the lock. It deliberately ignores the cap and `as_of`: raising a cap to
continue after a `cap` stop is what `--resume-after-stop` is for. A settings change needs a
new output root, and a new root starts with zero counted spend, so set its cap to the
remaining budget, not the original cap.

**Sidecar.** Records arm, run id, output hash, retries, query lines, the log rows in the call's
window, the window, tokens and cost. After a paid call the order is: ledger settle line, then
`.md` and transcript, then sidecar. If the cost, the log read or the window end fails, a
refused sidecar is written and the run stops `refused`. A refused case is never called again.
The one way out is to delete that sidecar on purpose; the case is then paid for again.
`--resume-after-stop` does not clear it.

**Gates** (each failing case stays in the denominator and the run exits 1): 1 a zero-hit course
query; 2 a query line with no log row; 3 a malformed query line; 4 a DEGRADED marker or row; 5 a
grounded case with no retrieval; 6 retrieval evidence in an arm that cannot retrieve; 7 a
grounded case with no transcript; 8 a foreign (`caller` not `proto-eval-<run id>`) or untimed
log row.

**Matching rule.** A query line matches a log row when the row's `tool` is `search_wiki`, its
`query` (stripped) equals the line's query exactly, its `domain` equals the line's domain, its
`n_results` equals the line's hit count, and its `ts` is timezone-aware and inside the call's
window. Matching is one to one: a row serves one line.

**What the harness cannot see.** The log cannot tell "course not indexed" from "no match"
(FA-003), so gate 1 fails both. Rows from another process in the same window are caught only
when they carry a different `caller`. The reader reads the live `retrieval.jsonl`; a window that
crosses a log rotation loses rows and fails closed. A claim citing a `course/` path that does
not resolve is scored `UNRESOLVED_COURSE` and never graded, so a run is not comparable with
the 2026-11-04 baseline on `CANNOT_GRADE`. Extras and deferred components are reported together
(`components_together`) because a relabelled component moves between them.

## What is here

| Path | What it is |
|---|---|
| `cases.jsonl` | Eight cases, each with a request and its minimum solution |
| `run.py`, `eval_*.py` | The runner, the deterministic metrics, the judge prompts and the report |
| `eval_runner.py`, `eval_sidecar.py` | The D1 three-arm runner, ledger, sidecar and outage gates |
| `baseline-2026-11-04.json`, `baseline-outputs-2026-11-04/` | The one recorded baseline and the outputs it scored |
| `preflight-2026-11-04/`, `improvements-2026-11-04/` | A preflight on one case and a two-arm comparison on one case |
| `tests/` | Tests for the metrics and for judgment parsing |

## Limits

- Eight cases give a direction, not significance.
- The judges are experimental: their few-shot examples are hand-written and have never been
  calibrated against human labels.
- One baseline exists, from 2026-11-04. No run after a skill change has been recorded here.
