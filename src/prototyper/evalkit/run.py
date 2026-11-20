"""Deterministic eval runner. Computes everything in code; every model-dependent metric is
recorded as ``not_run (reason: dry run)`` and never as a pass, a fail or a number."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from prototyper import baseline, calls
from prototyper.evalkit.gold import GOLD_DIR, LABELS, GoldCase, load_gold
from prototyper.evalkit.scope import BANDS, count_components
from prototyper.nodes.track import normalize_track
from prototyper.router import CAPS, ROUTER_ROWS, ContextCapExceeded, assemble
from prototyper.sections import repo_root

# Same call the `route_track` node makes (nodes/track.py): the rule, not the model.
from review.signals import detect_track

NOT_RUN = "not_run (reason: dry run)"
STATE = "dry-run (not evidence of quality)"
CITATION_TARGET = 0.95
BASELINE_SPECS = (
    ".claude/docs/specs/2026-11-07-knowledge-graph-run.md",
    ".claude/docs/specs/2026-11-08-ledger-assistant.md",
)
MODEL_DEPENDENT = (
    "model_decided_track_routing_by_source",
    "scripted_model_unsourced_rate_on_agent_output",
    "scope_fit_on_agent_output",
    "design_quality_vs_baseline",
    "abstention_on_incomplete_prds",
    "human_inputs",
    "cost_per_run",
    "claim_support",
    "scope_fit_llm_judge",
)


def _sha(text: str | bytes) -> str:
    data = text.encode() if isinstance(text, str) else text
    return hashlib.sha256(data).hexdigest()


def rule_route(text: str, root: Path) -> str | None:
    return normalize_track(detect_track(doc_text=text, files=None, repo_root=str(root)))


def route_gold(cases: Sequence[GoldCase], root: Path) -> dict[str, Any]:
    correct = abstained = wrong = 0
    per_case: dict[str, str] = {}
    missed: list[str] = []
    for case in cases:
        got = rule_route(case.text, root)
        if got is None:
            outcome = "abstained"
            abstained += 1
            if case.rule_should_route:
                missed.append(case.id)
        elif got == case.track:
            outcome = "correct"
            correct += 1
        else:
            outcome = "wrong"
            wrong += 1
        per_case[case.id] = outcome
    return {
        "correct": correct,
        "abstained": abstained,
        "wrong": wrong,
        "wrong_is_zero": wrong == 0,
        "rule_should_route_missed": missed,
        "per_case": per_case,
        "labels": "provisional",
    }


def baseline_metrics(root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for rel in BASELINE_SPECS:
        text = (root / rel).read_text(encoding="utf-8")
        cites = baseline.resolve_citations(text, root)
        unsourced = baseline.unsourced_rate(text)
        out[rel] = {
            "citations": {
                "total": cites.total,
                "resolved": cites.resolved,
                "unresolved": list(cites.unresolved),
                "rate": cites.rate,
                "meets_target": None if cites.rate is None else cites.rate >= CITATION_TARGET,
            },
            "unsourced_numbers": {
                "count": unsourced.count,
                "total": unsourced.total,
                "rate": unsourced.rate,
            },
            "components": count_components(text),
        }
    return out


def router_sizes() -> list[dict[str, Any]]:
    rows = []
    for row in ROUTER_ROWS:
        entry: dict[str, Any] = {
            "node": row.node,
            "track": row.track,
            "ml_component": row.ml_component,
            "dimension": row.dimension,
            "cap": CAPS[row.node],
        }
        try:
            ctx = assemble(row.node, row.track, row.ml_component, dimension=row.dimension)
            entry["est_tokens"] = ctx.est_tokens
            entry["within_cap"] = True
        except ContextCapExceeded as err:
            entry["est_tokens"] = err.est
            entry["within_cap"] = False
        rows.append(entry)
    return rows


def collect_hashes(cases: Sequence[GoldCase], root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    from prototyper.router import select

    for row in ROUTER_ROWS:
        for sec in select(row.node, row.track, row.ml_component, dimension=row.dimension):
            hashes[f"router/{sec.file}#{sec.heading}"] = sec.sha256
        system = calls.wrapper_system(row.node, row.track, row.ml_component)
        hashes[
            f"prompt_sha256/{row.node}/{row.track}/{row.ml_component}/{row.dimension or '-'}"
        ] = _sha(system)
    for name in ("PRD_PREAMBLE", "DESIGN_PREAMBLE", "REQUIREMENTS_PREAMBLE", "_ADAPTATIONS"):
        hashes[f"wrapper/{name}"] = _sha(str(getattr(calls, name)))
    for case in cases:
        hashes[f"gold/{case.file}"] = _sha(case.path.read_bytes())
    hashes[f"gold/{LABELS}"] = _sha((GOLD_DIR / LABELS).read_bytes())
    for rel in BASELINE_SPECS:
        hashes[f"baseline/{rel}"] = _sha((root / rel).read_bytes())
    return dict(sorted(hashes.items()))


def build_record(root: Path | None = None) -> dict[str, Any]:
    root = root or repo_root()
    cases = load_gold()
    return {
        "state": STATE,
        "gold_labels": "provisional",
        "deterministic": {
            "track_routing": route_gold(cases, root),
            "baseline_specs": baseline_metrics(root),
            "provisional_bands": dict(BANDS),
            "router_sizes": router_sizes(),
        },
        "model_dependent": dict.fromkeys(MODEL_DEPENDENT, NOT_RUN),
        "hashes": collect_hashes(cases, root),
    }


def format_table(record: dict[str, Any]) -> str:
    det = record["deterministic"]
    r = det["track_routing"]
    lines = [
        f"state: {record['state']}",
        "gold labels: provisional (not reviewed by a human)",
        "",
        "DETERMINISTIC",
        f"  track routing (rule): correct={r['correct']} abstained={r['abstained']} "
        f"wrong={r['wrong']} (wrong==0: {r['wrong_is_zero']})",
    ]
    for rel, m in det["baseline_specs"].items():
        c, u = m["citations"], m["unsourced_numbers"]
        rate = "n/a" if c["rate"] is None else f"{c['rate']:.0%}"
        verdict = {True: "meets", False: "below", None: "n/a"}[c["meets_target"]]
        urate = "n/a" if u["rate"] is None else f"{u['rate']:.0%}"
        lines.append(
            f"  {Path(rel).name}: citations {c['resolved']}/{c['total']} ({rate}, "
            f"{verdict} the {CITATION_TARGET:.0%} target); unsourced numbers "
            f"{u['count']}/{u['total']} ({urate}); components={m['components']}"
        )
    over = [f"{x['node']}/{x['track']}" for x in det["router_sizes"] if not x["within_cap"]]
    lines.append(
        f"  router rows: {len(det['router_sizes'])}, over cap: {', '.join(over) if over else 'none'}"
    )
    lines.append(f"  hashes recorded: {len(record['hashes'])}")
    lines += ["", "MODEL-DEPENDENT"]
    lines += [f"  {k}: {v}" for k, v in record["model_dependent"].items()]
    return "\n".join(lines)


def compare(current: dict[str, Any], previous: dict[str, Any]) -> list[str]:
    cur, prev = current["hashes"], previous.get("hashes", {})
    return sorted(k for k in set(cur) | set(prev) if cur.get(k) != prev.get(k))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="prototyper.evalkit")
    parser.add_argument("--out", type=Path, help="write the JSON record here")
    parser.add_argument("--compare", type=Path, help="previous record; refuse on hash drift")
    parser.add_argument("--allow-hash-drift", action="store_true")
    args = parser.parse_args(argv)

    record = build_record()
    print(format_table(record))
    if args.compare:
        previous = json.loads(args.compare.read_text(encoding="utf-8"))
        differing = compare(record, previous)
        if differing:
            print("\nhashes differ: " + ", ".join(differing), file=sys.stderr)
            if not args.allow_hash_drift:
                return 1
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return 0
