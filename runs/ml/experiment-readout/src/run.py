"""Experiment readout on synthetic data: power, CUPED, sequential looks, IPW and matching,
DiD and RDD. Each section ends in one of three outcomes: an effect with its interval,
an ABSTAIN with the reason, or INCONCLUSIVE (interval spans 0 and power was too low to say
"no effect"). Nothing prints "balanced" or "clean": every observational estimate lists the
assumption no diagnostic here can check.

    uv run python runs/ml/experiment-readout/src/run.py --out <dir> [--seed 0] [--seed-sweep 20]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

_HERE = Path(__file__).resolve().parent
_ROOT = _HERE.parents[3]
sys.path.insert(0, str(_ROOT / "template" / "_scaffold" / "{{ py_project_root }}"))
sys.path.insert(0, str(_HERE))

import readout_data as rd  # noqa: E402
from ml.causal.quasi import (  # noqa: E402
    diff_in_diff,
    placebo_cutoff_check,
    regression_discontinuity,
)
from ml.causal.result import CausalResult  # noqa: E402
from ml.causal.weighting import adjust_effect  # noqa: E402
from ml.stats_testing.ab_test import mann_whitney_test, required_sample_size  # noqa: E402
from ml.stats_testing.cuped import cuped_adjust  # noqa: E402
from ml.stats_testing.power import (  # noqa: E402
    achieved_power_mean,
    required_sample_size_proportions,
)
from ml.stats_testing.sequential import (  # noqa: E402
    obrien_fleming_bounds,
    sequential_decision,
    srm_check,
)

# Frozen tolerances (plan, 2026-12-25). A miss is reported, not retuned.
TOL = {"cuped": 0.03, "ipw": 0.05, "match": 0.07, "rdd": 0.4}  # did: interval coverage, see gates()
MDE = rd.TRUE_RANDOMISED
MIN_POWER = 0.80
STOPPED_EARLY_NOTE = "stopped at look {k}: estimate biased away from zero; the interval is fixed-sample and under-covers"


def classify(ci: tuple[float, float], power_at_mde: float) -> str:
    if ci[0] > 0 or ci[1] < 0:
        return "effect"
    return "inconclusive" if power_at_mde < MIN_POWER else "no effect detected (adequately powered)"


def _sec(name, kind, **kw):
    return {"name": name, "kind": kind, **kw}


def readout_experiment(ds: rd.Dataset, n_looks: int = 5, expected_ratio: float = 1.0) -> dict:
    """Randomised arm: SRM gate first, then CUPED, power at the MDE, sequential looks."""
    df = ds.frame
    t = df.t.to_numpy()
    srm = srm_check(int(t.sum()), int((1 - t).sum()), expected_ratio)
    if srm.flagged:
        return _sec(
            ds.name, "abstain", reason="sample ratio mismatch", truth=ds.truth, srm_p=srm.p_value
        )
    res = cuped_adjust(df.y.to_numpy(), df[["x_pre"]], t, ds.timing)
    n_arm = int(min(t.sum(), (1 - t).sum()))
    d = MDE / float(df.y.std())
    power = achieved_power_mean(n_arm, d)
    verdict = classify((res.ci_low, res.ci_high), power)
    bounds = obrien_fleming_bounds(n_looks)
    zs = []
    step = len(df) // n_looks
    for k in range(1, n_looks + 1):
        part = df.iloc[: k * step]
        a, b = part[part.t == 1].y, part[part.t == 0].y
        zs.append(float((a.mean() - b.mean()) / np.sqrt(a.var() / len(a) + b.var() / len(b))))
    seq = sequential_decision(zs, bounds)
    mw = mann_whitney_test(df.spend[df.t == 1].to_numpy(), df.spend[df.t == 0].to_numpy())
    return _sec(
        ds.name,
        verdict,
        truth=ds.truth,
        effect=res.effect,
        ci=(res.ci_low, res.ci_high),
        naive_effect=res.naive_effect,
        variance_reduction=res.variance_reduction,
        n_per_arm_needed_means=required_sample_size(d),
        n_per_arm_needed_conversion=required_sample_size_proportions(0.10, 0.12),
        achieved_power_at_mde=power,
        srm_p=srm.p_value,
        sequential={
            "decision": seq.decision,
            "look": seq.look,
            "stopped_early": seq.stopped_early,
            "label": STOPPED_EARLY_NOTE.format(k=seq.look) if seq.stopped_early else None,
        },
        mann_whitney={"p": mw.p_value, "label": "exploratory, uncorrected for peeking"},
    )


def _causal(name: str, res: CausalResult, truth: float, **extra) -> dict:
    base = dict(
        estimand=res.estimand,
        truth=truth,
        assumptions=list(res.assumptions),
        checks=res.checks,
        naive_effect=res.naive_effect,
        **extra,
    )
    if res.abstain:
        return _sec(name, "abstain", reason=res.abstain, **base)
    return _sec(name, "effect", effect=res.effect, ci=res.ci, **base)


def build_readout(seed: int = 0, n_boot: int = 100) -> dict:
    sections = [
        readout_experiment(rd.randomised(seed=seed)),
        readout_experiment(rd.randomised(n=120, seed=seed + 1, name="randomised_underpowered")),
    ]
    c = rd.confounded(seed=seed)
    sections.append(
        _causal(
            "ipw (confounded)",
            adjust_effect(c.frame, "t", "y", ["x1", "x2"], c.timing, "ipw", n_boot, seed),
            c.truth,
        )
    )
    sections.append(
        _causal(
            "matching (confounded)",
            adjust_effect(
                c.frame, "t", "y", ["x1", "x2"], c.timing, "match", max(n_boot // 2, 20), seed
            ),
            c.truth,
        )
    )
    n = rd.confounded_nonoverlap(seed=seed)
    sections.append(
        _causal(
            "ipw (non-overlap)",
            adjust_effect(n.frame, "t", "y", ["x1", "x2"], n.timing, "ipw", n_boot, seed),
            n.truth,
        )
    )
    h = rd.confounded_hidden(seed=seed)
    sections.append(
        _causal(
            "ipw (hidden confounder)",
            adjust_effect(h.frame, "t", "y", ["x1"], h.timing, "ipw", n_boot, seed),
            h.truth,
            note="estimate shown, assumption unverifiable",
        )
    )
    for ds in (rd.did_panel(seed=seed), rd.did_violated(seed=seed)):
        sections.append(
            _causal(ds.name, diff_in_diff(ds.frame, "unit", "t", "g", "y", post_start=6), ds.truth)
        )
    r = rd.rdd(seed=seed)
    res = regression_discontinuity(r.frame, "r", "y", 0.0)
    placebo = placebo_cutoff_check(r.frame, "r", "y", 0.0)
    sections.append(_causal("rdd", res, r.truth, placebo_ci=placebo.ci, details=res.details))
    return {"seed": seed, "sections": sections}


def gates(readout: dict) -> dict[str, bool]:
    """One boolean per section: did it do what its synthetic design says it should?"""
    out = {}
    for s in readout["sections"]:
        k, name = s["kind"], s["name"]
        if name == "randomised":
            out[name] = k == "effect" and abs(s["effect"] - s["truth"]) <= TOL["cuped"]
        elif name == "randomised_underpowered":
            out[name] = k == "inconclusive"
        elif name in ("ipw (confounded)", "matching (confounded)"):
            tol = TOL["ipw"] if name.startswith("ipw") else TOL["match"]
            out[name] = k == "effect" and abs(s["effect"] - s["truth"]) <= tol
        elif name in ("ipw (non-overlap)", "did_violated"):
            out[name] = k == "abstain"
        elif name == "ipw (hidden confounder)":
            out[name] = k == "effect" and abs(s["effect"] - s["truth"]) > 0.10
        elif name == "did":
            # Decision 2026-12-25 (Ramsey: "go with your recos"): the fixed 0.3 point
            # tolerance failed 7 of 20 seeds in the seed sweep (pass rate 0.65), because
            # 0.3 is about one standard error of DiD on this panel. The estimator's claim
            # is its clustered 95% interval, so the gate checks that the interval covers
            # the truth. Measured on this gate's own panel (did_panel, 100 units): the
            # 20-seed sweep pass rate is 0.90 (18/20), a small sample around the nominal
            # 0.95. The 0.938 coverage in the estimator's unit test is a separate 194-rep
            # run on that test's own panel generator, not evidence about this panel.
            lo, hi = s.get("ci") or (float("nan"), float("nan"))
            out[name] = k == "effect" and lo <= s["truth"] <= hi
        elif name == "rdd":
            out[name] = k == "effect" and abs(s["effect"] - s["truth"]) <= TOL["rdd"]
    return out


def render_md(readout: dict, sweep: dict | None = None) -> str:
    lines = [
        f"# Experiment readout (synthetic, seed {readout['seed']})",
        "",
        "Outcomes: EFFECT (interval excludes 0), ABSTAIN (identification failed), INCONCLUSIVE (interval spans 0, power below 0.80).",
        "",
    ]
    for s in readout["sections"]:
        lines.append(f"## {s['name']}")
        k = s["kind"]
        if k == "abstain":
            lines.append(f"ABSTAIN: {s['reason']}")
        elif k == "inconclusive":
            lo, hi = s["ci"]
            lines.append(
                f"INCONCLUSIVE: effect {s['effect']:.3f} [{lo:.3f}, {hi:.3f}]; power at MDE {s['achieved_power_at_mde']:.2f}. This is not evidence of no effect."
            )
        else:
            lo, hi = s["ci"]
            est = s.get("estimand", "ATE (randomised)")
            lines.append(
                f"EFFECT ({est}): {s['effect']:.3f} [{lo:.3f}, {hi:.3f}]; known truth {s['truth']}"
            )
        if s.get("naive_effect") is not None:
            lines.append(f"- baseline naive difference: {s['naive_effect']:.3f}")
        if "sequential" in s:
            q = s["sequential"]
            lines.append(
                f"- sequential: {q['decision']}" + (f" at look {q['look']}" if q["look"] else "")
            )
            if q["label"]:
                lines.append(f"- {q['label']}")
            lines.append(
                f"- sample size needed per arm: {s['n_per_arm_needed_means']} (means), {s['n_per_arm_needed_conversion']} (conversion 10% -> 12%); variance cut {s['variance_reduction']:.2f}"
            )
            lines.append(
                f"- Mann-Whitney p={s['mann_whitney']['p']:.3g} ({s['mann_whitney']['label']})"
            )
        if s.get("note"):
            lines.append(f"- {s['note']}")
        for a in s.get("assumptions", []):
            lines.append(f"- assumption: {a}")
        if s["name"] == "rdd" and s.get("placebo_ci"):
            lines.append(
                f"- placebo cutoff CI: [{s['placebo_ci'][0]:.3f}, {s['placebo_ci'][1]:.3f}]"
            )
        lines.append("")
    g = gates(readout)
    lines.append(f"Gates as designed: {sum(g.values())}/{len(g)}")
    if sweep:
        lines += [
            "",
            "## Appendix: seed sweep",
            f"{sweep['n_seeds']} seeds; pass rate per gate (reported, not asserted):",
        ]
        lines += [f"- {k}: {v:.2f}" for k, v in sweep["pass_rate"].items()]
    return "\n".join(lines) + "\n"


def seed_sweep(n_seeds: int, n_boot: int = 30) -> dict:
    tally: dict[str, list[bool]] = {}
    for sd in range(n_seeds):
        for k, v in gates(build_readout(seed=sd, n_boot=n_boot)).items():
            tally.setdefault(k, []).append(v)
    return {"n_seeds": n_seeds, "pass_rate": {k: float(np.mean(v)) for k, v in tally.items()}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--seed-sweep", type=int, default=0)
    args = ap.parse_args(argv)
    readout = build_readout(args.seed)
    sweep = seed_sweep(args.seed_sweep) if args.seed_sweep else None
    args.out.mkdir(parents=True, exist_ok=True)
    payload = {**readout, "gates": gates(readout), "seed_sweep": sweep}
    (args.out / "readout.json").write_text(json.dumps(payload, indent=2, default=str))
    (args.out / "readout.md").write_text(render_md(readout, sweep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
