# credit — tabular ML prototype

Reference POC for the **ML branch** of `/new`, the way
`runs/ai/marketing-comms/` is the reference for the AI branch.

Binary classification: predict credit default from aggregated account history.

## Data

The active frame is UCI's "Default of Credit Card Clients". Licence CC BY 4.0. Cite as: Yeh, I-C.
(2009), UCI Machine Learning Repository, DOI `10.24432/C55S3H`. The file is gitignored (`*.csv`), so
a fresh clone needs to fetch it:

```bash
curl -fL https://archive.ics.uci.edu/static/public/350/data.csv \
  -o runs/ml/credit/data/uci_default_of_credit_card_clients.csv
```

| Property | Value | Consequence |
|---|---|---|
| rows | 30,000 raw; 29,965 after dropping 35 duplicates | `ID` is ignored when finding duplicates, then dropped |
| positives | 6,630 (22.13%) | PR-AUC, with a floor of 0.221 |
| label horizon | one month | Features cover April to September 2005, the label October 2005 |
| leakage columns | none | `BILL_AMT1`, `PAY_AMT1` and `PAY_0` are the closest to the label; all are known when the score is made |
| repayment columns | `PAY_0`, then `PAY_2` to `PAY_6` | There is no `PAY_1` |

Some codes are missing from UCI's data dictionary: -2 and 0 in the `PAY_*` columns, 0, 5 and 6 in
`EDUCATION`, 0 in `MARRIAGE`. They are kept as they are, never merged into a documented level. `PAY_*`
stays numeric because it is ordered. `SEX`, `EDUCATION` and `MARRIAGE` are unordered, so each code is
its own category.

Hashes and counts are in `docs/PROVENANCE.md`.

### The archived stand-in

`data/credit_default.csv` is the 800-row sample this run started on. It has 14 positives, about three
per fold, and two columns (`has_paid`, `recovery_debt`) that may have been recorded after the outcome.
No score on it is a finding. `--frame standin` still runs it and writes nothing. The file is also
gitignored; its origin is in `docs/PROVENANCE.md`.

## Run

```bash
uv run python runs/ml/credit/src/run.py                   # UCI frame, about 2.5 minutes
uv run python runs/ml/credit/src/run.py --dry-run         # synthetic rows, outputs to a temp directory
uv run python runs/ml/credit/src/run.py --frame standin   # prints only
uv run pytest runs/ml/credit/tests -q
```

The UCI run writes `docs/summary.json` and one record in `runs/_index/`.

### Result, 2026-12-17

| Model | PR-AUC | ROC-AUC | Brier (after calibration) |
|---|---|---|---|
| catboost | 0.552 | 0.777 | 0.1352 (0.1342) |
| random_forest | 0.536 | 0.765 | 0.1381 (0.1362) |
| logistic (baseline) | 0.504 | 0.724 | 0.1449 (0.1407) |

catboost beats the baseline by 0.047, above the 0.01 tie tolerance. Two limits apply:

- **The split is provisional** (gate 1b). It treats every row as a separate client. If clients recur,
  these scores are too high.
- **No threshold is reported** (gate 1a). A missed default costs more than a false alarm, but the ratio
  has not been set.

## Layout

```
notebooks/01-eda.ipynb   EDA narrative — thin cells that call eda.py and show
                         the output inline; bivariate-first, templated from the
                         operator's own 2020 lebanese-blonde exploration notebook
notebooks/eda.py         the EDA functions themselves — load / analyze / plot
src/run.py               run script (gate 3 output)
src/credit_frame.py      source, licence, horizon, column decisions, loaders
src/credit_summary.py    aggregate summary
src/credit_record.py     run record for runs/_index/
src/credit_synthetic.py  synthetic rows for tests and --dry-run
tests/                   synthetic; checks on the real files skip when they are absent
docs/                    PROVENANCE.md, summary.json
data/                    gitignored
```

**The notebook and `eda.py` were written for the stand-in** and have not been moved to the UCI frame.
Their column names and commentary describe the 800-row sample.

**The notebook holds narrative, not logic.** A markdown cell says what a step is for,
a code cell makes one call into `notebooks/eda.py`, and the output renders under it. The
analysis lives in the module where it is diffable, importable, and testable — a
notebook that carries its own logic can only be reviewed by re-running it.

`notebooks/eda.py:column_plan` wraps `ml.transform.columns.infer_column_types` rather than
re-deriving dtypes, so the notebook's view of the columns and `run.py`'s view come
from one implementation and cannot drift apart.

```bash
cd runs/ml/credit/notebooks && uv run jupyter lab   # then open 01-eda.ipynb
```

Shipped with outputs stripped. Re-running it top to bottom is the check that it still
works against the current frame.

Its **last cell is the handoff**: `CATEGORICAL` / `NUMERIC` / `ORDINAL` / `EXCLUDED`, with
a reconciliation check (`eda.reconcile`) that names any column you did not decide about.
41 unaccounted on a fresh run is correct — that is the gate, not a bug.

## Pipeline

The modelling code is **not written here** — it comes from `ml/` at the repo root, vendored
from `ai-project-template`. It already handles per-fold fitting, out-of-fold prediction, calibration, threshold choice, and asserts the
no-transform-leakage claim.

```bash
uv run python -c "
from ml.selection.registry import get_specs
for s in get_specs('classification', 'binary'):
    print(f'{s.name:14} baseline={s.is_baseline} available={s.available}')
"
```

`lightgbm` is registered but not installed. `uv add --group ml lightgbm` enables it.

## Serving

`run.py` saves the best pipeline to `models/<utc time>/model.joblib` (git-ignored; a
temp directory under `--dry-run`; nothing under `--frame standin`) with a sidecar that
stores the training contract and a hash of the model file. `src/serve.py` scores a
frame as one batch partition and sends one row to the online endpoint, both through
the same skew guard (`ml/api/guard.py`).

- The served model is a **full-data refit**, not a cross-validation fold model
  (`classification.py`, the last fit in `_fit_one`).
- The served probability is **not calibrated**: `calibrate=True` only produces an
  out-of-fold assessment; it does not wrap the estimator. Every reply says
  `calibrated: false`.
- There is **no threshold** (gate 1a, no cost ratio), so every decision is `"none"`.
  `"none"` means no decision was made; it does not mean "not flagged".
- Tested for logistic only; catboost and mlp parity is not checked.

## Prior art

`~/workspace/lebanese-blonde` is the end-to-end precedent: EDA + model-development
notebooks, Flask endpoint, Docker, Elastic Beanstalk. The 2020 notebooks are in HEAD, with
a richer set in commit `4391492` (including separate LabelEncoding / OrdinalEncoding
annexes). Its EDA structure is what `01-eda.ipynb` is templated from — three API changes were
ported forward into `notebooks/eda.py` (`np.object`/`np.bool`, `sns.distplot`, a single-column
`get_dummies` that silently mangled its assignment).
