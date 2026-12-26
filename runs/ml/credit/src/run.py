"""Credit default — the gate-3 run script.

Written from `ml/workflows/classification.py`; nothing here reimplements the
pipeline. The workflow already fits every transformer inside the fold, scores
each row with a model that did not train on it, calibrates on those out-of-fold
probabilities, and asserts the no-leakage claim. This file supplies the
*decisions* from the gate-1a/gate-2 interview and nothing else.

Gate-1a config (confirmed with the operator):

    family/output   classification / binary — P(default) per account
    calibrate       true — the score feeds a decision, not a ranking, so the
                    probability has to mean what it says
    models          logistic (baseline, always) + random_forest + catboost
    cost posture    FN > FP — approving someone who then defaults is the
                    expensive error

Still open, and deliberately not defaulted:

    splitter        gate 1b — needs the EDA answer on recurrence/time structure
    cost ratio      a *direction* was given, not a ratio; see COST_FN/COST_FP

The frame itself (source, licence, horizon, column decisions) is `credit_frame.py`.

Run:  uv run python runs/ml/credit/src/run.py [--models logistic,catboost]
      --frame standin   the archived 800-row sample; prints only, writes nothing
      --dry-run         synthetic frame; summary and record go to a temp directory

A real run on the UCI frame writes `docs/summary.json` and one record in `runs/_index/`.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

# `pythonpath` in pyproject.toml is pytest-only, so a plain `python run.py` cannot see
# `runs/` at the repo root or `ml/` in the template scaffold. Same convention as the other runs here
# (marketing-comms/evals/run.py, ml/lending/src/run.py): prepend the root.
#
# The `remove` is load-bearing, not tidying. Python puts the script's own directory
# on sys.path first, and `runs/ml/` — having no __init__.py — is a *namespace*
# package named `ml`. It therefore satisfies `import ml` while containing none of
# the real modules, so `ml.evaluation` fails with a ModuleNotFoundError that reads
# like a missing dependency rather than a shadowed package.
# parents[4], not [3]: src → credit → ml → runs → <root>. Getting this wrong lands on
# `runs/`, whose `ml/` subdirectory then satisfies `import ml` as a namespace package
# while containing none of the real modules.
_ROOT = Path(__file__).resolve().parents[4]
# `ml` and `experiments` live in the template scaffold, not at the repo root.
_TOOLKIT = _ROOT / "template" / "_scaffold" / "{{ py_project_root }}"
if not (_TOOLKIT / "ml" / "__init__.py").exists():
    raise RuntimeError(f"expected the ml/ package at {_TOOLKIT}/ml — not found")

_HERE = str(Path(__file__).resolve().parent)
if _HERE in sys.path:
    sys.path.remove(_HERE)
sys.path.insert(0, str(_ROOT))
sys.path.insert(0, str(_TOOLKIT))
# The sibling `credit_*` modules, appended so nothing here can shadow the root packages.
sys.path.append(_HERE)

from credit_learning import mlp_learning_check  # noqa: E402
from ml.evaluation.splitting import RANDOM_STATE, make_splitter  # noqa: E402
from ml.persistence import build_metadata, save_model  # noqa: E402
from ml.workflows.base import DEFAULT_TIE_TOLERANCE  # noqa: E402
from ml.workflows.classification import run_classification  # noqa: E402

import credit_synthetic  # noqa: E402
from credit_frame import (  # noqa: E402
    DOI,
    HORIZON,
    HORIZON_SOURCE,
    LICENSE,
    TARGET,
    load_frame,
    load_standin,
    prepare_frame,
    provenance,
)
from credit_record import assemble_credit_record  # noqa: E402
from credit_summary import summarise  # noqa: E402
from runs._shared.leakage import single_feature_auc_alarm  # noqa: E402
from runs._shared.parity import persist, record_destination  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)-8s %(message)s")
logger = logging.getLogger("credit")

SUMMARY_PATH = Path(__file__).resolve().parents[1] / "docs" / "summary.json"
MODELS_ROOT = Path(__file__).resolve().parents[1] / "models"  # git-ignored

MODELS = ["logistic", "random_forest", "catboost", "mlp"]
DRY_RUN_MODELS = ["logistic"]

# --- Gate 1b: unresolved, and the run says so ------------------------------
# The operator flagged that a subject may recur — pay off one loan, then take
# another — which would make prior history legitimate signal and demand a
# group-aware or temporal split. Neither a group key nor a date column has been
# confirmed in this frame yet, so the split stays stratified k-fold and the run
# is marked provisional. Set these once the notebook answers gate 1b.
GROUP_COL: str | None = None
TIME_COL: str | None = None

# --- Gate 1a: cost direction is known, the ratio is not --------------------
# "Approving someone who then defaults" is the expensive error → FN costs more
# than FP. A *direction* is not a ratio, and 1:1 would be a strong claim nobody
# made, so both stay None: `run_classification` then reports no threshold at
# all rather than presenting 0.5 as a decision. Fill these in and the pipeline
# chooses a cost-minimising operating point.
COST_FP: float | None = None
COST_FN: float | None = None


def _trials(text: str) -> int:
    """argparse type: a positive trial count, so a bad value is a parser error."""
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be at least 1, got {value}")
    return value


def main(argv: list[str] | None = None) -> Path | None:
    """Run the comparison. Returns the record path, or `None` for the stand-in."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--frame", choices=["uci", "standin"], default="uci")
    parser.add_argument(
        "--dry-run", action="store_true", help="synthetic UCI-shaped frame, outputs to a temp path"
    )
    parser.add_argument(
        "--models",
        default=None,
        help=f"comma-separated candidate list (default: {','.join(MODELS)}; "
        f"dry run: {','.join(DRY_RUN_MODELS)})",
    )
    parser.add_argument("--n-splits", type=int, default=5)
    parser.add_argument(
        "--tune", action="store_true", help="add a tuned row per model (nested search)"
    )
    parser.add_argument(
        "--tune-trials",
        type=_trials,
        default=20,
        help="candidates per search, per outer fold (default: 20)",
    )
    parser.add_argument(
        "--tune-jobs", type=int, default=1, help="parallel workers for the search (default: 1)"
    )
    args = parser.parse_args(argv)
    if args.dry_run and args.frame == "standin":
        parser.error("--dry-run uses the synthetic UCI twin; it cannot be combined with standin")

    if args.dry_run:
        df = prepare_frame(credit_synthetic.raw_frame(RANDOM_STATE))
    elif args.frame == "standin":
        df = load_standin()
    else:
        df = load_frame()
    default_models = DRY_RUN_MODELS if args.dry_run else MODELS
    models = args.models.split(",") if args.models else default_models
    models = [m.strip() for m in models if m.strip()]

    positives = int(df[TARGET].sum())
    per_fold = positives / args.n_splits
    logger.info("frame: %d rows x %d cols", *df.shape)
    logger.info("positives: %d (%.2f%%)", positives, 100 * df[TARGET].mean())
    logger.info("~%.1f positives per fold at n_splits=%d", per_fold, args.n_splits)

    if per_fold < 10:
        logger.warning(
            "FEW POSITIVES PER FOLD (~%.1f). Cross-validated metrics carry "
            "fold-to-fold variance far larger than any model difference you are "
            "likely to see here. Read the spread, not the mean.",
            per_fold,
        )

    # Before any fit: a lone column that nearly separates the label is a leak, and a
    # leak aborts the run.
    single_feature_auc_alarm(df, target=TARGET)

    split_plan = make_splitter(
        n_splits=args.n_splits,
        group_col=GROUP_COL,
        time_col=TIME_COL,
    )
    logger.info("split: %s — %s", split_plan.kind, split_plan.reason)
    if GROUP_COL is None and TIME_COL is None:
        logger.warning(
            "PROVISIONAL SPLIT: gate 1b (recurrence / time structure) is unresolved, "
            "so this is a plain stratified k-fold. If subjects recur, this split puts "
            "the same subject on both sides and every score below is optimistic."
        )

    result = run_classification(
        df,
        target=TARGET,
        output="binary",
        models=models,
        splitter=split_plan,
        calibrate=True,
        cost_fp=COST_FP,
        cost_fn=COST_FN,
        seed=RANDOM_STATE,
        tune=args.tune,
        tune_trials=args.tune_trials,
        tune_jobs=args.tune_jobs,
    )
    result.assert_no_transform_outside_pipeline()

    report(result, frame="synthetic" if args.dry_run else args.frame)
    if args.frame == "standin":
        logger.info("stand-in frame: no summary or record written")
        return None

    summary_path = SUMMARY_PATH
    frame_block = provenance()
    if args.dry_run:
        summary_path = Path(tempfile.mkdtemp(prefix="credit-dry-run-")) / "summary.json"
        frame_block = {"name": "synthetic"}
    # The served model: the best pipeline, fitted on the full frame and NOT calibrated
    # (calibration here only produces an out-of-fold assessment). The sidecar stores the
    # training contract that the serving guard checks. After the standin return above,
    # so a standin run never saves a model.
    if result.best is not None:
        model_dir = (
            summary_path.parent / "model"
            if args.dry_run
            else MODELS_ROOT / datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        )
        model_file = save_model(
            result.best.estimator,
            model_dir / "model.joblib",
            metadata=build_metadata(result, frame=df),
        )
        logger.info("model: %s", model_file)
    mlp_learning = None
    if any(m.name == "mlp" for m in result.models):
        mlp_learning = mlp_learning_check(
            df, result, target=TARGET, split_plan=split_plan, seed=RANDOM_STATE
        )
        report_learning(mlp_learning)
    summary = summarise(result, frame=frame_block, n_positives=positives, mlp_learning=mlp_learning)
    summary_path.write_text(json.dumps(summary, indent=1) + "\n", encoding="utf-8")

    record = assemble_credit_record(
        result,
        df,
        seed=RANDOM_STATE,
        n_splits=args.n_splits,
        dry_run=args.dry_run,
        cost_fp=COST_FP,
        cost_fn=COST_FN,
        tune=args.tune,
        tune_trials=args.tune_trials,
    )
    written = persist(
        record,
        dry_run=args.dry_run,
        target=record_destination(
            dry_run=args.dry_run,
            frame_hash=record.data.frame_hash,
            now=datetime.now(UTC),
            report_path=summary_path,
        ),
    )
    logger.info("summary: %s", summary_path)
    logger.info("run record: %s", written)
    return written


def report(result, *, frame: str = "uci") -> None:
    """Print the comparison, then the three things that decide whether it means
    anything: the margin over the baseline, the class balance, and the open gates."""
    print(f"\n{'model':<16}{'PR-AUC':>18}{'ROC-AUC':>10}{'Brier':>9}  calibration")
    print("-" * 72)
    for run in result.models:
        metrics = run.metrics
        pr = f"{metrics.average_precision:.3f}" if metrics.average_precision is not None else "—"
        roc = f"{metrics.roc_auc:.3f}" if metrics.roc_auc is not None else "—"
        brier = f"{metrics.brier:.4f}" if metrics.brier is not None else "—"
        cal = run.calibration
        if cal:
            # `improved` is the honest field: calibration is not guaranteed to help,
            # and a report that only ever says "calibrated" teaches nothing.
            arrow = "better" if cal.improved else "WORSE"
            cal_note = f"{cal.method} {cal.brier_delta:+.4f} ({arrow})"
        else:
            cal_note = "none"
        flag = "  [baseline]" if run.is_baseline else ""
        print(f"{run.name:<16}{pr:>18}{roc:>10}{brier:>9}  {cal_note}{flag}")

    for name, why in result.skipped.items():
        print(f"{name:<16}{'skipped':>18}  {why}")

    report_tuning(result)

    baseline, best = result.baseline, result.best
    print()
    if baseline and best:
        best_pr = best.metrics.average_precision
        margin = best_pr - baseline.metrics.average_precision
        print(f"best: {best.name} (PR-AUC {best_pr:.3f})")
        print(f"margin over baseline: {margin:+.4f}")
        print(
            f"beats baseline by more than noise: {result.beats_baseline()}"
            "   (tolerance 0.01 — a smaller margin is a coin flip, not a finding)"
        )
    else:
        print("no baseline or no scored model — nothing to compare")

    print("\n--- caveats this run carries ---")
    print(f"class balance: {result.class_balance}")
    print(f"features used: {result.n_features}")
    if GROUP_COL is None and TIME_COL is None:
        print("split:         PROVISIONAL — gate 1b unresolved (see warning above)")
    if COST_FP is None or COST_FN is None:
        print("threshold:     NOT REPORTED — cost ratio unknown; direction is FN > FP.")
        print("               A 0.5 cutoff is a convention, not a decision.")
    if frame == "uci":
        print(f"label horizon: {HORIZON} ({HORIZON_SOURCE})")
        print(f"data:          UCI, {LICENSE}, DOI {DOI}")
    elif frame == "synthetic":
        print("data:          SYNTHETIC — no score here is a finding")
    else:
        print("label horizon: not stated for the stand-in; no score here is a finding")


def report_learning(learning: dict) -> None:
    """The MLP's per-fold learning record, so the two stipulated thresholds can be
    revisited on evidence rather than on their say-so."""
    print(f"\nmlp learning check: {learning['status']}")
    print(f"  fold PR-AUC      {learning['fold_pr_auc']}")
    print(f"  fold prob std    {learning['fold_prob_std']}")
    print(f"  fold constant    {learning['fold_constant_pr_auc']}")
    print(f"  pooled OOF PR-AUC {learning['oof_pr_auc']} vs constant {learning['constant_pr_auc']}")
    if learning["failing_folds"]:
        print(f"  failing folds: {learning['failing_folds']}")
    for label in learning["labels"]:
        print(f"  {label}")


def report_tuning(result) -> None:
    """Tuned versus untuned PR-AUC on the same folds, with the budget that bought it.
    Every number comes from the result objects."""
    by_name = {m.name: m for m in result.models}
    tuned = [m for m in result.models if m.tuning is not None]
    if not tuned:
        return
    print(
        f"\n{'tuned vs untuned':<24}{'untuned':>9}{'tuned':>9}{'diff':>9}  beats untuned by > noise"
    )
    print("-" * 72)
    for row in tuned:
        base = by_name.get(row.name.removesuffix("_tuned"))
        if base is None:
            continue
        before, after = base.metrics.average_precision, row.metrics.average_precision
        diff = after - before
        verdict = "yes" if diff > DEFAULT_TIE_TOLERANCE else "no"
        print(f"{base.name:<24}{before:>9.3f}{after:>9.3f}{diff:>+9.4f}  {verdict}")
    first = tuned[0].tuning
    total = sum(m.tuning.n_fits for m in tuned)
    print(
        f"budget: {first.n_trials} trials x {first.inner_splits} inner folds per outer fold, "
        f"scored by {first.scoring}; {total} fits across {len(tuned)} tuned models"
    )


if __name__ == "__main__":
    main()
