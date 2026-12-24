# Spend decision: the first live build

**Status:** not taken. No live model call has been made. **Who decides:** Ramsey.

Everything up to here runs with `--dry-run` and costs nothing. A live build spends money on
two models and writes triples that `ask` will serve once promoted. This page is the gate:
tick it in order, and stop at the first box that fails.

## Limits

| Limit | Value | Where it is enforced |
|---|---|---|
| Build ceiling (pre-build estimate) | `KG_BUILD_CEILING_USD`, default $10 | `refuse_if_over` before any call |
| Runtime meter | same ceiling, on metered tokens | `build.py` meter halts the build mid-run |
| Band rate halt | `KG_BAND_RATE_HALT`, default 0.40 | `halt_if_over`, the build ends `halted` |
| Live guard | `KG_LIVE=1` | `kg build` without `--dry-run`, `propose`, `repeat`, `evals/run.py --judge claude` |

The dry-run estimate for the whole `eval/` domain is **$3.31** (80 pages, ~105k tokens;
proposer $0.07, judge $3.24), assuming 10 candidates per call, a 75% gate survival rate and 20%
repair retries. The judge dominates, so the survival rate is the assumption to check first.

A halted build serves nothing: only promoted builds are read, and only a complete build
promotes.

## Checklist

1. [ ] **Model ids.** One request to each of `KG_PROPOSER_MODEL` and `KG_JUDGE_MODEL`. A
   `model_not_found` not-run here costs cents and saves the build.
2. [ ] **One page.** Build a single page and compare metered cost and candidate count against
   the estimate's per-page share and its 75% survival assumption. Run
   `kg build eval --limit 1` (closed: `--limit N` builds the first N pages in corpus order;
   estimate, ceiling and report cover those pages only, and a limited build is never
   promotable).
3. [ ] **Threshold sides.** Judge one known-true and one known-false candidate (take them from
   the gold) and confirm the scores land above `t_hi` and below `t_lo`. At the default prices
   these are t_lo ≈ 0.448 and t_hi ≈ 0.881 (wrong accept 10, wrong reject 3, review 1,
   reviewer TPR 0.95 / FPR 0.05).
4. [ ] **Repeatability.** `kg repeat <page> --n 5`: Jaccard over canonical keys must be at
   least 0.8. Below that, a build is a sample, not a graph.
5. [ ] **Accept-tier precision.** Label 30 live proposer candidates and record the accept-tier
   precision with a Wilson interval in `docs/decisions/`. This is what unlocks
   `promote`. Record the counts by hand with `kg record-precision <build_id> --checked N
   --correct M --by <name>` (a terminal is required, which
   stops a script by accident but not a process that opens a pseudo-terminal); code computes the precision and the
   interval. `promote` refuses a live-proposer build until the record exists. *The pass
   threshold is the owner's rule and is still undecided: the record is required, but nothing
   checks its value or that 30 triples were checked: a sample of one is accepted.*
6. [ ] **Full build**, with every candidate routed to `review` until box 5 is recorded. Use
   `kg build eval --force-review` (closed: every verdict goes to review, nothing is
   auto-accepted, the band-rate halt is skipped because 1.0 is then the design, and the
   build promotes only after review decisions accept triples). *`promote` refuses this build
   until box 5 is recorded, whatever `kg review` accepted.* It is still a live build:
   `KG_LIVE=1`, the pack approval and the ceiling apply unchanged.

## Which code gaps are closed

| Gap | State |
|---|---|
| `kg build --limit` | closed |
| force-to-review switch (`kg build --force-review`) | closed |
| `promote` refuses without an accept-tier precision record (box 5) | closed for the record (`accept_precision` rows in `<decisions_dir>/<build_id>.jsonl`, written by `kg record-precision`; offline and fake builds are unaffected). **Open: the pass threshold and the minimum sample are undecided**, so a record of any value over any sample, even one triple, unlocks `promote`. |
| ceiling on live judge calibration (`evals/run.py --judge claude`) | open, out of scope here (see Not covered) |

Verify the closed gaps: `uv run pytest runs/ai/knowledge-graph/tests -q` (see
`tests/test_kg_spend_gaps.py`).

## Read these three numbers first

After any live build, before anything else in the report:

1. **Band rate**: the share of judged candidates routed to review. Near the 0.40 halt
   means the thresholds or the judge are wrong for this corpus.
2. **`not_run`**: pages and candidates that never got a verdict, with reasons. A large count
   is an outage or a schema problem, not a quiet corpus.
3. **Hard-negative precision**: from `evals/run.py` on the gold `test` split. Agreement is not
   precision; this is the number that says whether the judge separates a wrong relation from a
   right one.

## Not covered

Live retrieval evaluation (`evals/run.py --retrieval` without `--dry-run`) calls no paid
model but needs a promoted build to have anything to measure. Live judge calibration
(`--judge claude`) has no ceiling of its own beyond `KG_LIVE`. Decide its budget here when it
is first run.
