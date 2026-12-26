"""Run the offline eval cases and the verifier-only cases. Exits non-zero on any failure.

uv run python runs/ai/deep-research/evals/run.py [--cases FILE]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from deep_research import grading
from deep_research.paths import ensure_template_root

ensure_template_root()
from core.research.claims import Claim, verify_claims  # noqa: E402


def verifier_failures(cases: list[dict]) -> dict[str, list[str]]:
    """Cases that call ``verify_claims`` directly, with no graph."""
    out: dict[str, list[str]] = {}
    for case in cases:
        claims = [Claim(c["claim"], c["source_id"], c["quote"]) for c in case["claims"]]
        result = verify_claims(claims, case["shown"], case["question"])
        got = {"kept": len(result.kept), "cut_reasons": [c.reason for c in result.cut]}
        out[case["id"]] = [
            f"{k}: expected {v!r}, got {got[k]!r}" for k, v in case["expect"].items() if got[k] != v
        ]
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=Path, default=grading.CASES_FILE)
    args = ap.parse_args(argv)
    data = json.loads(args.cases.read_text(encoding="utf-8"))
    results = grading.run_all(data["graph_cases"])
    results.update(verifier_failures(data.get("verifier_cases", [])))
    failed = {k: v for k, v in results.items() if v}
    for case_id, fails in results.items():
        print(f"{'FAIL' if fails else 'ok  '} {case_id}")
        for line in fails:
            print(f"       {line}")
    print(
        f"{len(results) - len(failed)}/{len(results)} cases passed (offline, scripted model, no spend)"
    )
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
