#!/usr/bin/env python3
"""Regenerate the PRICES block in template/llm/llm_kit.py from src/prototyper/prices.json.

The kit is a standalone copy-in file (stdlib + anthropic only), so it cannot read the
prototyper's table at run time; it carries a generated copy instead. A test
(tests/prototyper/test_prices_agree.py) fails when the block is out of date.

    uv run python tools/template/gen_kit_prices.py          # rewrite the block
    uv run python tools/template/gen_kit_prices.py --check  # exit 1 if it is stale
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PRICES_JSON = ROOT / "src" / "prototyper" / "prices.json"
KIT = ROOT / "template" / "llm" / "llm_kit.py"
BEGIN = (
    "# BEGIN GENERATED PRICES (tools/template/gen_kit_prices.py; edit src/prototyper/prices.json)"
)
END = "# END GENERATED PRICES"


def render_block(prices_json: Path = PRICES_JSON) -> str:
    models = json.loads(prices_json.read_text())["models"]
    rows = "".join(
        f'    "{name}": ({row["input"]:.2f}, {row["output"]:.2f}),\n'
        for name, row in models.items()
        # The kit calls Anthropic only (stdlib + anthropic), so it carries Anthropic's rows.
        if row.get("provider", "anthropic") == "anthropic"
    )
    return (
        f"{BEGIN}\n"
        "# $ per 1M tokens, (input, output), base rate for prompts up to 100K tokens.\n"
        "PRICES: dict[str, tuple[float, float]] = {\n"
        f"{rows}"
        "}\n"
        f"{END}"
    )


def replace_block(source: str, block: str) -> str:
    start = source.index(BEGIN)
    stop = source.index(END, start) + len(END)
    return source[:start] + block + source[stop:]


def main(argv: list[str]) -> int:
    current = KIT.read_text()
    updated = replace_block(current, render_block())
    if "--check" in argv:
        if updated != current:
            print("llm_kit.py PRICES block is stale; run tools/template/gen_kit_prices.py")
            return 1
        return 0
    KIT.write_text(updated)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
