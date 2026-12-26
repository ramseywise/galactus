"""Command line: run the offline demo once and print the answer.

``--live`` is not implemented here: this build never makes a live search or model call.
"""

from __future__ import annotations

import argparse
import sys

# paths puts the template root on sys.path, so it must be imported before core.
# isort: off
from deep_research import pipeline
from core.research.claims import Claim
from core.research.ports import Reply
# isort: on

DEMO_CLAIM = {
    "claim": "Northwind revenue in 2023 was 40 million dollars",
    "source_id": "src-1",
    "quote": "Northwind revenue in 2023 was 40 million dollars.",
}


def demo_reply(question, docs):
    """A scripted reply that cites whichever source holds the demo quote, so ranking does not matter."""
    for source_id, text in docs:
        if DEMO_CLAIM["quote"] in text:
            return Reply([Claim(DEMO_CLAIM["claim"], source_id, DEMO_CLAIM["quote"])], (1000, 200))
    return Reply([], (1000, 200))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="deep-research", description=__doc__)
    ap.add_argument("--question", default=pipeline.DEFAULT_QUESTION)
    ap.add_argument("--max-usd", type=float, default=0.05)
    ap.add_argument("--max-steps", type=int, default=8)
    ap.add_argument("--live", action="store_true", help="not implemented: refuses")
    args = ap.parse_args(argv)
    if args.live:
        print(
            "--live is not implemented in this build: no live search or model call is made.",
            file=sys.stderr,
        )
        return 2
    state, _, budget = pipeline.run(
        args.question, cite=[demo_reply], max_usd=args.max_usd, max_steps=args.max_steps
    )
    print(state["answer"])
    print(f"spent_usd={budget.spent_usd:.6f} (scripted usage, offline)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
