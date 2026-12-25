"""Metric, paired bootstrap, learning check and run-record validator for text runs.

A model that errored, was skipped, hit its budget or did not learn carries no score:
`validate_summary` rejects a record that says otherwise, so a failure can never read as
a low number.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from itertools import permutations
from typing import Any

import numpy as np

SCORED = frozenset({"ok", "degraded"})
UNSCORED = frozenset({"skipped", "error", "budget_stopped", "no_learning"})
STATUSES = SCORED | UNSCORED
# Amendment X15: a learned model clears the majority class and chance by this margin.
LEARNING_MARGIN = 0.10


def macro_f1(y_true: Any, y_pred: Any, n_classes: int) -> float:
    """Macro-F1 over labels 0..n_classes-1 (every class counted, absent ones score 0).

    Equal to `f1_score(average="macro", labels=range(n_classes), zero_division=0)`.
    """
    yt = np.asarray(y_true, dtype=int)
    yp = np.asarray(y_pred, dtype=int)
    tp = np.bincount(yt[yt == yp], minlength=n_classes).astype(float)
    pred = np.bincount(yp, minlength=n_classes).astype(float)
    true = np.bincount(yt, minlength=n_classes).astype(float)
    denom = pred + true
    f1 = np.divide(2 * tp, denom, out=np.zeros(n_classes), where=denom > 0)
    return float(f1.mean())


def assert_all_classes_present(y_test: Any, n_classes: int) -> None:
    """Amendment X9: the run fails if a class has no cleaned test row."""
    missing = sorted(set(range(n_classes)) - {int(v) for v in np.asarray(y_test)})
    if missing:
        raise ValueError(f"classes with no cleaned test row: {missing}")


def paired_bootstrap(
    y_true: Any,
    preds: Mapping[str, Any],
    n_classes: int | None = None,
    n_boot: int = 1000,
    seed: int = 0,
) -> dict[str, Any]:
    """Resample test rows with replacement, the same rows for every model.

    Returns per-model point estimate with 2.5/97.5 percentiles, and for every ordered
    pair the difference (first minus second) with its interval and `p_better`.
    Resamples test-sample noise only; training variance is not in it.
    """
    yt = np.asarray(y_true, dtype=int)
    k = n_classes if n_classes is not None else int(yt.max()) + 1
    names = list(preds)
    arr = {n: np.asarray(preds[n], dtype=int) for n in names}
    rng = np.random.default_rng(seed)
    boots = {n: np.empty(n_boot) for n in names}
    for b in range(n_boot):
        idx = rng.integers(0, len(yt), len(yt))
        for n in names:
            boots[n][b] = macro_f1(yt[idx], arr[n][idx], k)

    def pct(v: np.ndarray) -> tuple[float, float]:
        return float(np.percentile(v, 2.5)), float(np.percentile(v, 97.5))

    models = {}
    for n in names:
        lo, hi = pct(boots[n])
        point = macro_f1(yt, arr[n], k)
        models[n] = {"macro_f1": point, "ci_low": min(lo, point), "ci_high": max(hi, point)}
    diffs = {}
    for a, b in permutations(names, 2):
        d = boots[a] - boots[b]
        lo, hi = pct(d)
        diffs[f"{a}__minus__{b}"] = {
            "point": models[a]["macro_f1"] - models[b]["macro_f1"],
            "ci_low": lo,
            "ci_high": hi,
            "p_better": float((d > 0).mean()),
        }
    return {"models": models, "differences": diffs, "n_boot": n_boot, "n_test": len(yt)}


def check_learning(
    y_true: Any,
    y_pred: Any,
    n_classes: int,
    first_loss: float | None = None,
    last_loss: float | None = None,
) -> dict[str, Any]:
    """Amendments X2 and X15: did the model learn something on these rows?

    Passes when it predicts at least `n_classes // 2` distinct classes and its
    macro-F1 exceeds `max(majority-class macro-F1, 1/n_classes) + 0.10`. The loss pair
    is recorded for information and is not part of the verdict.
    """
    yt = np.asarray(y_true, dtype=int)
    yp = np.asarray(y_pred, dtype=int)
    majority = int(np.bincount(yt, minlength=n_classes).argmax())
    majority_f1 = macro_f1(yt, np.full(len(yt), majority), n_classes)
    floor = max(majority_f1, 1.0 / n_classes) + LEARNING_MARGIN
    observed = macro_f1(yt, yp, n_classes)
    distinct = len(np.unique(yp))
    min_distinct = n_classes // 2
    return {
        "passed": bool(distinct >= min_distinct and observed > floor),
        "n_pred_classes": distinct,
        "min_pred_classes": min_distinct,
        "macro_f1": observed,
        "majority_f1": majority_f1,
        "floor": floor,
        "margin": LEARNING_MARGIN,
        "first_loss": first_loss,
        "last_loss": last_loss,
    }


@dataclass
class Deadline:
    """One wall-clock deadline for a whole run (amendments X7, X17)."""

    minutes: float
    start: float | None = None

    def __post_init__(self) -> None:
        if self.start is None:
            self.start = time.monotonic()

    def remaining(self) -> float:
        return max(0.0, self.minutes * 60.0 - (time.monotonic() - float(self.start)))

    def expired(self) -> bool:
        return self.remaining() <= 0.0


def classify_import(
    load: Callable[[], Any], absent: tuple[str, ...] = ("torch", "transformers")
) -> tuple[str, str | None]:
    """('ok'|'skipped'|'error', reason). Skipped only when a named package is absent.

    Any other failure to import, a RuntimeError from a broken install included, is an
    error and keeps its exception class in the reason (amendments X11, X16).
    """
    try:
        load()
    except ModuleNotFoundError as exc:
        top = (exc.name or "").split(".")[0]
        if top in absent:
            return "skipped", f"{top} not installed"
        return "error", f"{type(exc).__name__}: {exc}"
    except Exception as exc:  # noqa: BLE001 - any fit failure is recorded as an error row
        return "error", f"{type(exc).__name__}: {exc}"
    return "ok", None


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and np.isfinite(v)


def validate_summary(summary: Mapping[str, Any]) -> None:
    """Raise ValueError unless the run record is internally honest."""
    data = summary.get("data")
    models = summary.get("models")
    if not isinstance(data, Mapping) or not isinstance(models, Mapping) or not models:
        raise ValueError("summary needs a `data` record and a non-empty `models` record")
    n_test = data.get("n_test")
    scored_n: set[int] = set()
    for name, rec in models.items():
        status = rec.get("status")
        if status not in STATUSES:
            raise ValueError(f"{name}: unknown or missing status {status!r}")
        is_encoder = name.startswith("encoder")
        if status in SCORED:
            f1, lo, hi = rec.get("macro_f1"), rec.get("ci_low"), rec.get("ci_high")
            if not (_num(f1) and _num(lo) and _num(hi)):
                raise ValueError(f"{name}: {status} record needs numeric macro_f1, ci_low, ci_high")
            if not lo <= f1 <= hi:
                raise ValueError(f"{name}: interval [{lo}, {hi}] does not contain {f1}")
            scored_n.add(int(rec.get("n_test", -1)))
            if name.startswith("neural_"):
                spread = rec.get("seed_spread")
                if not isinstance(spread, Mapping) or not all(
                    _num(spread.get(k)) for k in ("n", "mean", "min", "max")
                ):
                    raise ValueError(f"{name}: ok record needs a numeric seed_spread")
                if spread["n"] < 1 or not spread["min"] <= spread["mean"] <= spread["max"]:
                    raise ValueError(f"{name}: seed_spread needs n >= 1 and min <= mean <= max")
                if rec.get("stopped_by_budget") is not False:
                    raise ValueError(f"{name}: an ok record cannot have stopped_by_budget true")
            if is_encoder:
                if not isinstance(rec.get("stopped_by_budget"), bool):
                    raise ValueError(f"{name}: stopped_by_budget must be a bool")
                if rec["stopped_by_budget"]:
                    raise ValueError(f"{name}: an ok record cannot have stopped_by_budget true")
                if name == "encoder_float":
                    learning = rec.get("learning")
                    keys = ("n_pred_classes", "macro_f1", "majority_f1", "floor", "passed")
                    if not isinstance(learning, Mapping) or any(k not in learning for k in keys):
                        raise ValueError(f"{name}: ok record needs learning fields {keys}")
                    if learning["passed"] is not True:
                        raise ValueError(f"{name}: ok record whose learning check did not pass")
        else:
            if rec.get("macro_f1") is not None:
                raise ValueError(f"{name}: {status} record must carry macro_f1 None")
            if not str(rec.get("reason") or "").strip():
                raise ValueError(f"{name}: {status} record needs a reason")
    if scored_n and (len(scored_n) != 1 or (n_test is not None and scored_n != {int(n_test)})):
        raise ValueError(f"scored models disagree on n_test: {sorted(scored_n)} vs data {n_test}")
    a, b = models.get("tfidf", {}), models.get("encoder_float", {})
    if (
        a.get("status") in SCORED
        and b.get("status") in SCORED
        and a.get("n_train") != b.get("n_train")
    ):
        raise ValueError("tfidf and encoder_float were not fitted on the same number of rows")
