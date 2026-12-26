"""Fine-tuned DistilBERT against a TF-IDF baseline on one text set, with the cost beside it.

    HF_HUB_OFFLINE=1 uv run python runs/ml/text-encoder/run.py --source newsgroups
    HF_HUB_OFFLINE=1 uv run python runs/ml/text-encoder/run.py --source tiny --out /tmp/x.json
    uv run python runs/ml/text-encoder/run.py --source newsgroups --probe     # size the run

Plan: .claude/docs/plans/2026-12-25-template-text-encoder-finetune.md (amendments X1-X17).
Nothing here downloads. The 20 newsgroups archive is fetched once, by hand, into
`data/sklearn_home/`; the loader refuses to fetch. The model loads from the local hub cache
with `local_files_only=True`. A model that errors, is skipped, hits its budget or does not
learn is recorded as such and never carries a score.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "template" / "_scaffold" / "{{ py_project_root }}"))

from ml.text.baseline import dedupe_and_check, make_tfidf_baseline, train_val_split  # noqa: E402
from ml.text.compare import (  # noqa: E402
    Deadline,
    assert_all_classes_present,
    check_learning,
    classify_import,
    macro_f1,
    paired_bootstrap,
    validate_summary,
)
from ml.text.data import STRIPPED, MissingDataError, load_newsgroups  # noqa: E402

DATA_HOME = HERE / "data" / "sklearn_home"  # absolute, so every loader call hits the one cache
DEFAULT_OUT = HERE / "docs" / "summary.json"
TFIDF_BAND = (0.3, 0.95)  # a stripped 20 newsgroups TF-IDF is neither near-perfect nor near chance
INT8_DEGRADED = -0.02


def _json_default(o: Any) -> Any:
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    return str(o)


def write_summary(summary: dict[str, Any], out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(summary, indent=2, default=_json_default))
    tmp.replace(out)


def tiny_data(
    seed: int = 0,
) -> tuple[list[str], list[int], list[str], list[int], list[str], list[str]]:
    """Generated strings: three classes that each own a word, plus shared words and ids."""
    rng = np.random.default_rng(seed)
    owned = {0: ["aa"], 1: ["bb"], 2: ["cc"]}
    common = ["x", "the", "a"]

    def make(n: int, tag: str) -> tuple[list[str], list[int]]:
        xs, ys = [], []
        for c, words in owned.items():
            for i in range(n):
                xs.append(f"{words[0]} {rng.choice(common)} {tag}{c}{i}")
                ys.append(c)
        return xs, ys

    tr_x, tr_y = make(40, "u")
    te_x, te_y = make(15, "v")
    # two texts on both sides, to exercise the dedupe guard
    te_x[0], te_y[0] = tr_x[0], tr_y[0]
    te_x[1], te_y[1] = tr_x[45], tr_y[45]
    words = ["aa", "bb", "cc", *common]
    return tr_x, tr_y, te_x, te_y, ["a", "b", "c"], words


def load_data(args: argparse.Namespace) -> dict[str, Any]:
    if args.source == "newsgroups":
        tr_x, tr_y, names = load_newsgroups(DATA_HOME, "train", STRIPPED)
        te_x, te_y, _ = load_newsgroups(DATA_HOME, "test", STRIPPED)
        return {
            "tr_x": tr_x,
            "tr_y": tr_y,
            "te_x": te_x,
            "te_y": te_y,
            "names": names,
            "words": None,
        }
    tr_x, tr_y, te_x, te_y, names, words = tiny_data()
    return {"tr_x": tr_x, "tr_y": tr_y, "te_x": te_x, "te_y": te_y, "names": names, "words": words}


def stratified_subsample(y: np.ndarray, n: int, seed: int) -> np.ndarray:
    from sklearn.model_selection import train_test_split

    idx = np.arange(len(y))
    keep, _ = train_test_split(idx, train_size=n, random_state=seed, stratify=y)
    return np.sort(keep)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("--source", choices=["newsgroups", "tiny"], default="newsgroups")
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--deadline-minutes", type=float, default=70.0)
    ap.add_argument("--max-seconds", type=float, default=3600.0)
    ap.add_argument("--epochs", type=int, default=None, help="default 3 (newsgroups) or 15 (tiny)")
    ap.add_argument("--max-length", type=int, default=64)
    ap.add_argument(
        "--batch-size", type=int, default=None, help="default 16 (newsgroups) or 8 (tiny)"
    )
    ap.add_argument(
        "--max-train", type=int, default=None, help="stratified subsample of the cleaned train rows"
    )
    ap.add_argument("--n-boot", type=int, default=1000)
    ap.add_argument("--latency-n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument(
        "--seeds",
        type=int,
        default=None,
        help="seeds for the neural_bag and neural_gru rows only (default 3; 2 on tiny)",
    )
    ap.add_argument(
        "--neural-epochs", type=int, default=None, help="default 8 (newsgroups) or 15 (tiny)"
    )
    ap.add_argument(
        "--probe", action="store_true", help="time 20 real steps, print the projection, exit"
    )
    ap.add_argument(
        "--break-encoder",
        nargs="?",
        const="missing",
        choices=["missing", "raise"],
        help="simulate torch absent (missing, expects skipped) or another import failure (raise, expects error)",
    )
    args = ap.parse_args(argv)
    tiny = args.source == "tiny"
    args.epochs = args.epochs or (15 if tiny else 3)
    args.batch_size = args.batch_size or (8 if tiny else 16)
    args.seeds = args.seeds or (2 if tiny else 3)
    args.neural_epochs = args.neural_epochs or (15 if tiny else 8)
    args.neural_max_length = args.max_length
    deadline = Deadline(args.deadline_minutes)
    t_run = time.monotonic()

    try:
        raw = load_data(args)
    except MissingDataError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    names = raw["names"]
    k = len(names)
    tr_x, tr_y, te_x, te_y, dd = dedupe_and_check(
        raw["tr_x"], raw["tr_y"], raw["te_x"], raw["te_y"]
    )
    assert_all_classes_present(te_y, k)
    assert_all_classes_present(tr_y, k)
    subsampled = False
    if args.max_train is not None and args.max_train < len(tr_x):
        keep = stratified_subsample(tr_y, args.max_train, args.seed)
        tr_x, tr_y = [tr_x[i] for i in keep], tr_y[keep]
        subsampled = True
    val_fraction = 0.1
    fit_idx, val_idx = train_val_split(tr_y, val_fraction, args.seed)

    summary: dict[str, Any] = {
        "status": "partial",
        "meta": {
            "source": args.source,
            "seed": args.seed,
            "device": "cpu",
            "interval_note": (
                "intervals cover test-sample noise only, not training variance; neural_bag and "
                f"neural_gru add a seed_spread over {args.seeds} seeds; DistilBERT is one seed"
            ),
            "hf_hub_offline": os.environ.get("HF_HUB_OFFLINE"),
            "deadline_minutes": args.deadline_minutes,
            "epochs": args.epochs,
            "max_length": args.max_length,
            "batch_size": args.batch_size,
            "subsampled_train": subsampled,
            "label": "harness check on a generated set: no encoder-versus-baseline claim"
            if args.source == "tiny"
            else "20 newsgroups, headers/footers/quotes removed, by-date split",
        },
        "data": {
            "n_classes": k,
            "n_train_clean": len(tr_x),
            "n_train_fit": len(fit_idx),
            "n_val": len(val_idx),
            "n_test": len(te_x),
            "dedupe": dd,
        },
        "models": {},
    }
    print(
        f"data: train {len(tr_x)} (fit {len(fit_idx)}, val {len(val_idx)}), test {len(te_x)}, dedupe {dd}"
    )

    status, reason = classify_import(lambda: _load_encoder_module(args.break_encoder))
    enc_mod = importlib.import_module("ml.deep.text_encoder") if status == "ok" else None

    te_y_arr = np.asarray(te_y)
    preds: dict[str, np.ndarray] = {}
    models = summary["models"]

    if args.probe:
        if enc_mod is None:
            print(f"probe: encoder unavailable ({status}: {reason})", file=sys.stderr)
            return 3
        src, _ = _model_source(args, raw)
        cut = _neural_cut(args, tr_x, tr_y, val_fraction, deadline)
        print("neural:", json.dumps(cut))
        spb = enc_mod.probe_step_seconds(
            tr_x,
            tr_y,
            n_steps=20,
            model_source=src,
            max_length=args.max_length,
            batch_size=args.batch_size,
            random_state=args.seed,
            val_fraction=val_fraction,
        )
        steps_epoch = -(-len(fit_idx) // args.batch_size)
        proj = steps_epoch * args.epochs * spb / 60.0
        print(
            json.dumps(
                {
                    "s_per_step": spb,
                    "steps_per_epoch": steps_epoch,
                    "epochs": args.epochs,
                    "projected_minutes": proj,
                }
            )
        )
        return 0

    # ── phase 1: baseline, on exactly the rows the encoder trains on (X4) ─────────
    if deadline.expired():
        models["tfidf"] = {"status": "skipped", "macro_f1": None, "reason": "deadline"}
    else:
        t = time.monotonic()
        try:
            pipe = make_tfidf_baseline(args.seed).fit([tr_x[i] for i in fit_idx], tr_y[fit_idx])
            preds["tfidf"] = np.asarray(pipe.predict(te_x))
            models["tfidf"] = _scored(
                preds["tfidf"],
                te_y_arr,
                k,
                n_train=len(fit_idx),
                n_test=len(te_x),
                fit_seconds=time.monotonic() - t,
            )
            t = time.monotonic()
            full = make_tfidf_baseline(args.seed).fit(tr_x, tr_y)
            preds["tfidf_full"] = np.asarray(full.predict(te_x))
            models["tfidf_full"] = _scored(
                preds["tfidf_full"],
                te_y_arr,
                k,
                n_train=len(tr_x),
                n_test=len(te_x),
                fit_seconds=time.monotonic() - t,
            )
            models["tfidf_full"]["note"] = "more data than the encoder; not the comparison"
        except Exception as exc:  # noqa: BLE001 - recorded, not hidden
            models.setdefault(
                "tfidf",
                {"status": "error", "macro_f1": None, "reason": f"{type(exc).__name__}: {exc}"},
            )
    if args.source == "newsgroups" and models.get("tfidf", {}).get("status") == "ok":
        f1 = models["tfidf"]["macro_f1"]
        if not TFIDF_BAND[0] <= f1 <= TFIDF_BAND[1]:
            summary["meta"]["flag"] = (
                f"tfidf macro-F1 {f1:.3f} is outside {TFIDF_BAND}: check leakage and label mapping before reporting"
            )
            print("FLAG:", summary["meta"]["flag"])
    write_summary(summary, args.out)

    # ── phase 2-3: encoder fit, predict ──────────────────────────────────────────
    enc = None
    if enc_mod is None:
        for name in ("encoder_float", "encoder_int8"):
            models[name] = {
                "status": status,
                "macro_f1": None,
                "reason": reason,
                "stopped_by_budget": False,
            }
    elif deadline.expired():
        models["encoder_float"] = {
            "status": "skipped",
            "macro_f1": None,
            "reason": "deadline",
            "stopped_by_budget": False,
        }
    else:
        try:
            src, _ = _model_source(args, raw)
            enc = enc_mod.TorchTextClassifier(
                model_source=src,
                max_length=args.max_length,
                epochs=args.epochs,
                batch_size=args.batch_size,
                lr=2e-3 if args.source == "tiny" else 5e-5,
                patience=99 if args.source == "tiny" else 1,
                val_fraction=val_fraction,
                max_seconds=min(args.max_seconds, deadline.remaining()),
                random_state=args.seed,
            )
            enc.fit(tr_x, tr_y)
            if not (
                np.array_equal(enc.train_idx_, fit_idx) and np.array_equal(enc.val_idx_, val_idx)
            ):
                raise RuntimeError("encoder and baseline did not train on the same rows")
            st, why = enc_mod.classify_fit(enc)
            rec: dict[str, Any] = {
                "status": st,
                "macro_f1": None,
                "reason": why,
                "n_train": int(enc.n_train_),
                "n_test": len(te_x),
                "fit_seconds": enc.fit_seconds_,
                "steps": enc.steps_,
                "epochs_run": len(enc.history_),
                "history": enc.history_,
                "stopped_by_budget": bool(enc.stopped_by_budget_),
                "first_loss": enc.first_loss_,
                "last_loss": enc.last_loss_,
            }
            models["encoder_float"] = rec
            write_summary(summary, args.out)
            if st == "ok" and deadline.expired():
                rec.update(status="skipped", reason="deadline")
            elif st == "ok":
                p = enc.predict_proba(te_x)
                pred = p.argmax(axis=1)
                learn = check_learning(te_y_arr, pred, k, enc.first_loss_, enc.last_loss_)
                rec["learning"] = learn
                if learn["passed"]:
                    preds["encoder_float"] = pred
                    rec.update(
                        _scored(
                            pred,
                            te_y_arr,
                            k,
                            n_train=int(enc.n_train_),
                            n_test=len(te_x),
                            fit_seconds=enc.fit_seconds_,
                        ),
                        history=enc.history_,
                        stopped_by_budget=False,
                        learning=learn,
                        steps=enc.steps_,
                        epochs_run=len(enc.history_),
                        first_loss=enc.first_loss_,
                        last_loss=enc.last_loss_,
                    )
                else:
                    rec.update(
                        status="no_learning",
                        macro_f1=None,
                        reason=f"did not clear the learning check: {learn}",
                    )
        except Exception as exc:  # noqa: BLE001
            models["encoder_float"] = {
                "status": "error",
                "macro_f1": None,
                "stopped_by_budget": False,
                "reason": f"{type(exc).__name__}: {exc}",
            }
    write_summary(summary, args.out)

    # ── phase 4: int8 ─────────────────────────────────────────────────────────────
    q = None
    if enc_mod is not None:
        ef = models["encoder_float"]
        if ef["status"] != "ok":
            models["encoder_int8"] = {
                "status": "skipped",
                "macro_f1": None,
                "stopped_by_budget": False,
                "reason": f"encoder_float is {ef['status']}",
            }
        elif deadline.expired():
            models["encoder_int8"] = {
                "status": "skipped",
                "macro_f1": None,
                "stopped_by_budget": False,
                "reason": "deadline",
            }
        else:
            try:
                q = enc_mod.quantize_dynamic_int8(enc)
                if q.status == "error":
                    models["encoder_int8"] = {
                        "status": "error",
                        "macro_f1": None,
                        "stopped_by_budget": False,
                        "reason": q.reason,
                    }
                else:
                    pred = q.predict_proba(te_x).argmax(axis=1)
                    preds["encoder_int8"] = pred
                    models["encoder_int8"] = _scored(
                        pred,
                        te_y_arr,
                        k,
                        n_train=int(enc.n_train_),
                        n_test=len(te_x),
                        fit_seconds=None,
                    )
                    models["encoder_int8"]["stopped_by_budget"] = False
                    delta = models["encoder_int8"]["macro_f1"] - models["encoder_float"]["macro_f1"]
                    summary["int8_minus_float_macro_f1"] = delta
                    if delta < INT8_DEGRADED:
                        models["encoder_int8"]["status"] = "degraded"
            except Exception as exc:  # noqa: BLE001
                models["encoder_int8"] = {
                    "status": "error",
                    "macro_f1": None,
                    "stopped_by_budget": False,
                    "reason": f"{type(exc).__name__}: {exc}",
                }
        write_summary(summary, args.out)

    # ── phase 4b: from-scratch neural rows, several seeds (cheap models only) ────
    _neural_rows(
        args, summary, preds, tr_x, tr_y, te_x, te_y_arr, fit_idx, val_idx, val_fraction, deadline
    )
    write_summary(summary, args.out)

    # ── phase 5: paired bootstrap, filling the intervals ─────────────────────────
    if preds and not deadline.expired():
        boot = paired_bootstrap(te_y_arr, preds, k, n_boot=args.n_boot, seed=args.seed)
        for name, b in boot["models"].items():
            models[name].update(macro_f1=b["macro_f1"], ci_low=b["ci_low"], ci_high=b["ci_high"])
        summary["differences"] = boot["differences"]
        summary["n_boot"] = boot["n_boot"]
    else:
        for name in preds:
            models[name].update(
                status="skipped", macro_f1=None, reason="deadline", ci_low=None, ci_high=None
            )
    ef, tf = models.get("encoder_float", {}), models.get("tfidf", {})
    verdict = "no_comparison"
    if ef.get("status") == "ok" and tf.get("status") == "ok" and "differences" in summary:
        d = summary["differences"].get("encoder_float__minus__tfidf")
        if d is not None:
            verdict = (
                "encoder_better"
                if d["ci_low"] > 0
                else "tfidf_better"
                if d["ci_high"] < 0
                else "no_detectable_difference"
            )
    summary["verdict"] = verdict
    learn_ref = (models.get("encoder_float") or {}).get("learning") or (
        models.get("neural_bag") or {}
    ).get("learning")
    if learn_ref:
        summary["meta"]["majority_floor"] = {
            "majority_f1": learn_ref["majority_f1"],
            "floor": learn_ref["floor"],
        }
    write_summary(summary, args.out)

    # ── phase 6: latency table ───────────────────────────────────────────────────
    variants: dict[str, Any] = {}
    if enc_mod is not None and enc is not None and ef.get("status") == "ok":
        variants = {"float": enc}
        if q is not None:
            variants["int8"] = q
    variants.update({f"neural_{a}": e for a, e in _NEURAL_FITTED.items() if e is not None})
    if variants:
        from ml.deep.text_encoder import latency_table

        summary["latency"] = latency_table(
            variants, te_x, n=args.latency_n, warmup=10, deadline=deadline
        )
    else:
        summary["latency"] = {}
    write_summary(summary, args.out)

    # ── diagnostic, not the comparison: the same baseline with headers kept ───────
    if (
        args.source == "newsgroups"
        and not deadline.expired()
        and models.get("tfidf_full", {}).get("status") == "ok"
    ):
        try:
            h_tr, h_ytr, _ = load_newsgroups(DATA_HOME, "train", ())
            h_te, h_yte, _ = load_newsgroups(DATA_HOME, "test", ())
            a, b, c, d_, _ = dedupe_and_check(h_tr, h_ytr, h_te, h_yte)
            hp = make_tfidf_baseline(args.seed).fit(a, b).predict(c)
            f_h = macro_f1(d_, hp, k)
            summary["diagnostic_headers_kept"] = {
                "label": "leakage-sensitivity diagnostic, not part of the comparison",
                "tfidf_full_macro_f1_headers_kept": f_h,
                "tfidf_full_macro_f1_stripped": models["tfidf_full"]["macro_f1"],
                "gap": f_h - models["tfidf_full"]["macro_f1"],
                "n_test_headers_kept": len(c),
            }
        except Exception as exc:  # noqa: BLE001
            summary["diagnostic_headers_kept"] = {
                "status": "error",
                "reason": f"{type(exc).__name__}: {exc}",
            }

    summary["status"] = "complete"
    summary["meta"]["run_seconds"] = time.monotonic() - t_run
    validate_summary(summary)
    write_summary(summary, args.out)
    print(
        json.dumps(
            {
                n: (m["status"], None if m.get("macro_f1") is None else round(m["macro_f1"], 4))
                for n, m in models.items()
            }
        ),
        "verdict:",
        verdict,
    )
    return 0


_NEURAL_FITTED: dict[str, Any] = {"bag": None, "gru": None}
NEURAL_ARCHS = ("bag", "gru")


def _neural_kwargs(args: argparse.Namespace, val_fraction: float) -> dict[str, Any]:
    tiny = args.source == "tiny"
    return {
        "max_length": args.neural_max_length,
        "epochs": args.neural_epochs,
        "batch_size": 8 if tiny else 32,
        "lr": 1e-2 if tiny else 3e-3,
        "patience": 99 if tiny else 2,
        "val_fraction": val_fraction,
    }


def plan_neural_cut(
    sec_per_epoch: float, epochs: int, max_length: int, seeds: int, remaining_s: float
) -> dict[str, Any]:
    """Cut epochs (floor 2), then max_length (halving, floor 16), until the GRU fits half the time left."""
    budget = remaining_s * 0.5
    e, m = epochs, max_length
    proj = lambda: sec_per_epoch * (m / max_length) * e * seeds  # noqa: E731
    while proj() > budget and e > 2:
        e -= 1
    while proj() > budget and m > 16:
        m = max(16, m // 2)
    return {
        "sec_per_epoch": sec_per_epoch,
        "projected_seconds": proj(),
        "epochs": e,
        "max_length": m,
        "cut": (e, m) != (epochs, max_length),
        "fits": proj() <= budget,
    }


def _neural_cut(args, tr_x, tr_y, val_fraction, deadline) -> dict[str, Any]:
    """Time the GRU, apply any cut to `args`, and say so (`CUT: ...`)."""
    from ml.deep.text_neural import probe_epoch_seconds

    kw = _neural_kwargs(args, val_fraction)
    kw.pop("epochs")
    spe = probe_epoch_seconds(tr_x, tr_y, "gru", n_steps=20, random_state=args.seed, **kw)
    plan = plan_neural_cut(
        spe, args.neural_epochs, args.neural_max_length, args.seeds, deadline.remaining()
    )
    if plan["cut"]:
        args.neural_epochs, args.neural_max_length = plan["epochs"], plan["max_length"]
        print(f"CUT: neural epochs {plan['epochs']}, max_length {plan['max_length']}")
    return plan


def _neural_rows(
    args, summary, preds, tr_x, tr_y, te_x, te_y_arr, fit_idx, val_idx, val_fraction, deadline
):
    """neural_bag and neural_gru: seed `args.seed` is the scored row, later seeds the spread."""
    try:
        from ml.deep.text_encoder import classify_fit
        from ml.deep.text_neural import NeuralTextClassifier, assert_vocab_from_fit_only
    except Exception as exc:  # noqa: BLE001 - recorded, not hidden
        for arch in NEURAL_ARCHS:
            summary["models"][f"neural_{arch}"] = {
                "status": "error",
                "macro_f1": None,
                "reason": f"{type(exc).__name__}: {exc}",
            }
        return
    models, k = summary["models"], summary["data"]["n_classes"]
    if not deadline.expired():
        try:
            summary["meta"]["neural_cut"] = _neural_cut(args, tr_x, tr_y, val_fraction, deadline)
        except Exception as exc:  # noqa: BLE001
            summary["meta"]["neural_cut"] = {
                "status": "error",
                "reason": f"{type(exc).__name__}: {exc}",
            }
    summary["meta"]["neural"] = {
        "epochs": args.neural_epochs,
        "max_length": args.neural_max_length,
        "seeds": args.seeds,
    }
    for arch in NEURAL_ARCHS:
        name = f"neural_{arch}"
        if deadline.expired():
            models[name] = {"status": "skipped", "macro_f1": None, "reason": "deadline"}
            continue
        per_seed: list[float] = []
        try:
            for j in range(args.seeds):
                if j > 0 and deadline.expired():
                    break
                est = NeuralTextClassifier(
                    arch=arch,
                    max_seconds=min(args.max_seconds, deadline.remaining()),
                    random_state=args.seed + j,
                    **_neural_kwargs(args, val_fraction) | {"epochs": args.neural_epochs},
                )
                est.fit(tr_x, tr_y)
                if j == 0:
                    if not (
                        np.array_equal(est.train_idx_, fit_idx)
                        and np.array_equal(est.val_idx_, val_idx)
                    ):
                        raise RuntimeError(
                            f"{name} and the baseline did not train on the same rows"
                        )
                    assert_vocab_from_fit_only(
                        est.vocab_,
                        [tr_x[i] for i in est.train_idx_],
                        [tr_x[i] for i in est.val_idx_] + list(te_x),
                        min_count=est.min_count,
                    )
                st, why = classify_fit(est)
                if st != "ok":
                    if j == 0:
                        models[name] = {
                            "status": st,
                            "macro_f1": None,
                            "reason": why,
                            "stopped_by_budget": bool(est.stopped_by_budget_),
                        }
                        break
                    continue
                p = est.predict_proba(te_x).argmax(axis=1)
                per_seed.append(float(macro_f1(te_y_arr, p, k)))
                if j == 0:
                    learn = check_learning(te_y_arr, p, k, est.first_loss_, est.last_loss_)
                    if not learn["passed"]:
                        models[name] = {
                            "status": "no_learning",
                            "macro_f1": None,
                            "reason": f"did not clear the learning check: {learn}",
                            "stopped_by_budget": False,
                        }
                        break
                    preds[name] = p
                    _NEURAL_FITTED[arch] = est
                    models[name] = _scored(
                        p,
                        te_y_arr,
                        k,
                        n_train=int(est.n_train_),
                        n_test=len(te_x),
                        fit_seconds=est.fit_seconds_,
                    ) | {
                        "stopped_by_budget": False,
                        "learning": learn,
                        "history": est.history_,
                        "steps": est.steps_,
                        "epochs_run": len(est.history_),
                        "first_loss": est.first_loss_,
                        "last_loss": est.last_loss_,
                        "vocab_size": len(est.vocab_),
                    }
            if name in models and models[name]["status"] == "ok" and per_seed:
                models[name]["seed_spread"] = {
                    "n": len(per_seed),
                    "mean": float(np.mean(per_seed)),
                    "min": float(np.min(per_seed)),
                    "max": float(np.max(per_seed)),
                    "per_seed": per_seed,
                }
        except Exception as exc:  # noqa: BLE001
            preds.pop(name, None)
            _NEURAL_FITTED[arch] = None
            models[name] = {
                "status": "error",
                "macro_f1": None,
                "stopped_by_budget": False,
                "reason": f"{type(exc).__name__}: {exc}",
            }


def _scored(
    pred: np.ndarray, y: np.ndarray, k: int, n_train: int, n_test: int, fit_seconds: float | None
) -> dict[str, Any]:
    f1 = macro_f1(y, pred, k)
    return {
        "status": "ok",
        "macro_f1": f1,
        "ci_low": f1,
        "ci_high": f1,
        "n_test": n_test,
        "n_train": n_train,
        "fit_seconds": fit_seconds,
    }


def _load_encoder_module(break_mode: str | None) -> None:
    if break_mode == "missing":
        raise ModuleNotFoundError("No module named 'torch'", name="torch")
    if break_mode == "raise":
        raise RuntimeError("simulated broken import")
    importlib.import_module("ml.deep.text_encoder")


_TINY_DIR: str | None = None


def _model_source(args: argparse.Namespace, raw: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The checkpoint to fine-tune: the cached hub model, or a tiny random one for `--source tiny`."""
    global _TINY_DIR
    if args.source != "tiny":
        return "distilbert-base-uncased", {}
    if _TINY_DIR is None:
        from ml.deep.text_encoder import write_tiny_checkpoint

        _TINY_DIR = write_tiny_checkpoint(
            tempfile.mkdtemp(prefix="tiny-encoder-"), raw["words"], len(raw["names"])
        )
    return _TINY_DIR, {}


if __name__ == "__main__":
    raise SystemExit(main())
