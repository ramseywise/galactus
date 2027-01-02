"""Three-seed comparison on the synthetic documents: raw-pixel LR, HOG LR, 1-NN and a small CNN.

Run `python -m ml.deep.vision_compare` for the printed report. The metric is macro-F1 on a test
split generated from its own seed, never seen by any fit. Each arm records a `status`; a
winner is named only when every arm in every seed is `ok` (a budget stop or an error is not a
loss). Preprocessing per arm: raw-pixel LR and 1-NN use `X / 255.0` flattened with no scaler;
HOG LR uses `hog_features` with no scaler; the CNN normalises with per-pixel statistics from
its own training rows. Torch is pinned to one thread for the run and restored afterwards.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

import numpy as np
import torch
from sklearn.linear_model import LogisticRegression
from sklearn.neighbors import KNeighborsClassifier

from ml.deep import synthetic_docs as sd
from ml.deep.vision_cnn import ConvDocClassifier, classify_vision_fit, hog_features, majority_floor
from ml.text.compare import macro_f1

ARMS = ("raw_lr", "hog_lr", "knn1_raw", "cnn")
ARM_LABELS = {
    "raw_lr": "raw-pixel LR",
    "hog_lr": "HOG + LR",
    "knn1_raw": "1-NN raw (control)",
    "cnn": "CNN",
}
N_WARMUP, N_LATENCY = 20, 200
DEFAULT_CNN_SECONDS = 240.0


def _flat(X: np.ndarray) -> np.ndarray:
    return (np.asarray(X, dtype=np.float64) / 255.0).reshape(len(X), -1)


def _latency_ms(predict_one: Callable[[np.ndarray], Any], Xte: np.ndarray) -> tuple[float, float]:
    """p50 and p95 of batch-1 calls from a raw uint8 image to a label, after warm-up."""
    for i in range(N_WARMUP):
        predict_one(Xte[i % len(Xte)])
    times = []
    for i in range(N_LATENCY):
        img = Xte[i % len(Xte)]
        t = time.perf_counter()
        predict_one(img)
        times.append((time.perf_counter() - t) * 1000.0)
    return float(np.percentile(times, 50)), float(np.percentile(times, 95))


def _run_arm(
    arm: str,
    Xtr: np.ndarray,
    ytr: np.ndarray,
    Xte: np.ndarray,
    yte: np.ndarray,
    cnn_kwargs: dict[str, Any],
    seed: int,
) -> dict[str, Any]:
    row: dict[str, Any] = {"arm": arm, "seed": seed, "status": "ok", "reason": None}
    try:
        t0 = time.monotonic()
        if arm == "raw_lr":
            est = LogisticRegression(max_iter=2000).fit(_flat(Xtr), ytr)
            one: Callable[[np.ndarray], Any] = lambda im: est.predict(_flat(im[None]))  # noqa: E731
            pred = est.predict(_flat(Xte))
            size = est.coef_.nbytes + est.intercept_.nbytes
        elif arm == "hog_lr":
            est = LogisticRegression(max_iter=2000).fit(hog_features(Xtr), ytr)
            one = lambda im: est.predict(hog_features(im[None]))  # noqa: E731
            pred = est.predict(hog_features(Xte))
            size = est.coef_.nbytes + est.intercept_.nbytes
        elif arm == "knn1_raw":
            est = KNeighborsClassifier(n_neighbors=1).fit(_flat(Xtr), ytr)
            one = lambda im: est.predict(_flat(im[None]))  # noqa: E731
            pred = est.predict(_flat(Xte))
            size = int(_flat(Xtr).nbytes)  # it stores the training set
        else:
            kwargs = {"random_state": seed, "max_seconds": DEFAULT_CNN_SECONDS, **cnn_kwargs}
            est = ConvDocClassifier(**kwargs).fit(Xtr, ytr)
            status, reason = classify_vision_fit(est)
            row["status"] = {"error": "errored"}.get(status, status)
            row["reason"] = reason
            one = lambda im: est.predict(im[None])  # noqa: E731
            pred = est.predict(Xte)
            size = (
                sum(p.numel() * p.element_size() for p in est.model_.parameters())
                + est.mean_.nbytes
                + est.std_.nbytes
            )
        row["fit_seconds"] = time.monotonic() - t0
        row["macro_f1"] = macro_f1(yte, pred, len(sd.CLASSES))
        row["p50_ms"], row["p95_ms"] = _latency_ms(one, Xte)
        row["state_bytes"] = int(size)
    except Exception as exc:  # recorded as an errored arm, never read as a loss
        row.update(status="errored", reason=f"{type(exc).__name__}: {exc}")
        row.setdefault("macro_f1", None)
    return row


def summarise(rows: list[dict[str, Any]]) -> dict[str, dict[str, float]]:
    """Mean and sample std of macro-F1 per arm over the rows that have a score."""
    out: dict[str, dict[str, float]] = {}
    for arm in {r["arm"] for r in rows}:
        v = [r["macro_f1"] for r in rows if r["arm"] == arm and r.get("macro_f1") is not None]
        if v:
            out[arm] = {
                "mean": float(np.mean(v)),
                "std": float(np.std(v, ddof=1)) if len(v) > 1 else 0.0,
                "n": len(v),
            }
    return out


def compare_vision(
    seeds: tuple[int, ...] = (0, 1, 2),
    n_train: int = 800,
    n_test: int = 400,
    cnn_kwargs: dict[str, Any] | None = None,
    total_seconds: float = 900.0,
    difficulty: sd.Difficulty | None = None,
    seed_fn: Callable[[int], tuple[int, int, int]] = sd.split_seeds,
    verbose: bool = False,
) -> dict[str, Any]:
    """Run every arm on every seed; return rows, floors and the run settings.

    `seed_fn` is the split-seed rule (an injection point so a test can show a shared seed is
    rejected). Raises `TimeoutError` (listing the completed seeds) if `total_seconds` passes.
    """
    d = sd.DEFAULT_DIFFICULTY if difficulty is None else difficulty
    prev_threads = torch.get_num_threads()
    torch.set_num_threads(1)
    start = time.monotonic()
    rows: list[dict[str, Any]] = []
    floors: dict[int, float] = {}
    done: list[int] = []
    try:
        for seed in seeds:
            s_tr, _, s_te = seed_fn(seed)
            Xtr, ytr, ktr = sd.make_documents(n_train, s_tr, difficulty=d)
            Xte, yte, kte = sd.make_documents(n_test, s_te, difficulty=d)
            sd.assert_splits_disjoint(layout_keys={"train": ktr, "test": kte}, train=Xtr, test=Xte)
            floors[seed] = majority_floor(yte, len(sd.CLASSES))
            for arm in ARMS:
                if time.monotonic() - start > total_seconds:
                    raise TimeoutError(
                        f"total_seconds={total_seconds:g} exceeded; seeds completed: {done}"
                    )
                rows.append(_run_arm(arm, Xtr, ytr, Xte, yte, cnn_kwargs or {}, seed))
            done.append(seed)
            if verbose:
                fits = ", ".join(
                    f"{r['arm']} {r.get('fit_seconds', float('nan')):.1f}s"
                    for r in rows
                    if r["seed"] == seed
                )
                print(f"seed {seed} done: fit seconds {fits}", flush=True)
            if time.monotonic() - start > total_seconds:
                raise TimeoutError(
                    f"total_seconds={total_seconds:g} exceeded; seeds completed: {done}"
                )
    finally:
        torch.set_num_threads(prev_threads)
    return {
        "seeds": list(seeds),
        "n_train": n_train,
        "n_test": n_test,
        "threads": 1,
        "difficulty": repr(d),
        "rows": rows,
        "floor": floors,
        "elapsed_seconds": time.monotonic() - start,
    }


def _verdict(rows: list[dict[str, Any]], summary: dict[str, dict[str, float]]) -> list[str]:
    for r in rows:
        if r["status"] != "ok":
            return [
                f"no verdict: {r['arm']} {r['status']} on seed {r['seed']}"
                + (f" ({r['reason']})" if r.get("reason") else "")
            ]
    ranked = sorted((a for a in ARMS if a in summary), key=lambda a: -summary[a]["mean"])
    lead, second = ranked[0], ranked[1]
    gap = summary[lead]["mean"] - summary[second]["mean"]
    pooled = float(np.sqrt((summary[lead]["std"] ** 2 + summary[second]["std"] ** 2) / 2))
    tol = max(2 * pooled, 0.02)
    if gap <= tol:
        lines = [
            f"no clear winner: {ARM_LABELS[lead]} leads {ARM_LABELS[second]} by {gap:.3f}, within tolerance {tol:.3f}"
        ]
    else:
        lines = [
            f"winner: {ARM_LABELS[lead]} leads {ARM_LABELS[second]} by {gap:.3f}, beyond tolerance {tol:.3f}"
        ]
    if lead != "cnn":
        cnn_gap = summary[lead]["mean"] - summary["cnn"]["mean"]
        lines.append(f"CNN does not beat {ARM_LABELS[lead]} (mean macro-F1 gap {cnn_gap:.3f})")
    else:
        lines.append("CNN beats every other arm by more than the tolerance")
    return lines


def render_report(result: dict[str, Any]) -> str:
    rows = result["rows"]
    summary = summarise(rows)
    floors = list(result["floor"].values())
    out = [
        f"Synthetic documents, seeds {result['seeds']}, n_train={result['n_train']}, n_test={result['n_test']}, "
        f"torch threads={result['threads']}",
        f"Difficulty (frozen): {result['difficulty']}",
        "Metric: macro-F1 on a test split from its own seed (mean +- sample std over seeds).",
        "",
        f"{'arm':<22}{'macro-F1':>16}{'fit s':>9}{'p50 ms':>9}{'p95 ms':>9}{'state KB':>10}  status per seed",
    ]
    for arm in ARMS:
        rs = [r for r in rows if r["arm"] == arm]
        if not rs:
            continue
        s = summary.get(arm)
        f1 = f"{s['mean']:.3f} +- {s['std']:.3f}" if s else "n/a"

        def avg(k: str) -> float:
            v = [r[k] for r in rs if r.get(k) is not None]  # noqa: B023 - called within the same loop iteration
            return float(np.mean(v)) if v else float("nan")

        status = ", ".join(f"{r['seed']}:{r['status']}" for r in rs)
        out.append(
            f"{ARM_LABELS[arm]:<22}{f1:>16}{avg('fit_seconds'):>9.1f}{avg('p50_ms'):>9.2f}{avg('p95_ms'):>9.2f}"
            f"{avg('state_bytes') / 1024:>10.1f}  {status}"
        )
    out.append(
        f"{'majority-class floor':<22}{np.mean(floors):>8.3f} +- {np.std(floors, ddof=1) if len(floors) > 1 else 0.0:.3f}"
    )
    out += [
        "",
        f"Latency: n={N_LATENCY} timed batch-1 calls per arm after {N_WARMUP} warm-up calls, each from a raw uint8 "
        "image to a label (HOG includes hog_features, the CNN includes normalisation).",
        "Control: 1-NN on raw pixels fits the training set only; a score near the CNN's would point to "
        "memorised layouts rather than learned structure.",
        "Layouts are drawn from continuous per-class distributions with no shared template set; "
        "pixel hashes and layout keys were checked disjoint between train and test.",
        "",
    ]
    out += _verdict(rows, summary)
    return "\n".join(out)


if __name__ == "__main__":
    res = compare_vision(verbose=True)
    print(render_report(res))
    print(f"wall seconds: {res['elapsed_seconds']:.1f}")
