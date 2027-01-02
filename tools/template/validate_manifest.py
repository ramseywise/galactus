"""Check a design.yaml's `components:` list.

    uv run python tools/template/validate_manifest.py <design.yaml>

Exit 0 when clean, 2 on any error finding or on a file that cannot be read. Notes (a seam
checked by text only) are printed and do not change the exit code.

Seams of an `adapt` component are looked up in the unrendered template source: a string is a
Python symbol (`def`, `class` or top-level assignment), `{key: name}` is a plain text match.
"""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from manifest import (
    PROFILE_PATH,
    Finding,
    ManifestError,
    Profile,
    load_design,
    load_profile,
    validate,
)

ROOT = Path(__file__).resolve().parents[2]


def _defines(source: str, symbol: str) -> bool:
    name = re.escape(symbol)
    pattern = (
        rf"^[ \t]*(?:async[ \t]+)?def[ \t]+{name}\b"
        rf"|^[ \t]*class[ \t]+{name}\b"
        rf"|^{name}[ \t]*(?::[^=\n]+)?=(?!=)"
    )
    return re.search(pattern, source, re.MULTILINE) is not None


def check_seams(components: Any, profile: Profile, root: Path = ROOT) -> list[Finding]:
    """Findings for the seams of every well-formed `adapt` component."""
    findings: list[Finding] = []
    if not isinstance(components, list):
        return findings
    for entry in components:
        if not isinstance(entry, dict) or entry.get("class") != "adapt":
            continue
        capability = entry.get("capability")
        seams = entry.get("seams")
        if not isinstance(capability, str) or capability not in profile:
            continue
        if not isinstance(seams, list):
            continue
        name = entry.get("id")
        sources: list[str] = []
        for path in profile[capability].template_paths:
            try:
                sources.append((root / path).read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError) as exc:
                findings.append(
                    Finding("template-unreadable", f"{name}: cannot read {path}: {exc}")
                )
        if not sources:
            continue
        for seam in seams:
            if isinstance(seam, str):
                if not any(_defines(source, seam) for source in sources):
                    findings.append(
                        Finding(
                            "seam-absent",
                            f"{name}: seam {seam!r} is not defined in the {capability} template",
                        )
                    )
            elif isinstance(seam, dict) and isinstance(seam.get("key"), str):
                key = seam["key"]
                if any(key in source for source in sources):
                    findings.append(
                        Finding(
                            "seam-text-only",
                            f"{name}: seam {key!r}: seam checked by text only",
                            severity="note",
                        )
                    )
                else:
                    findings.append(
                        Finding(
                            "seam-absent",
                            f"{name}: seam {key!r} is not in the {capability} template text",
                        )
                    )
    return findings


def check_design(design_path: Path, profile: Profile, root: Path = ROOT) -> list[Finding]:
    """Load a design and return every manifest and seam finding. Raises ManifestError."""
    components = load_design(design_path)["components"]
    return [*validate(components, profile), *check_seams(components, profile, root)]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a design.yaml's components list.")
    parser.add_argument("design", type=Path)
    args = parser.parse_args(argv)
    try:
        findings = check_design(args.design, load_profile(PROFILE_PATH))
    except ManifestError as exc:
        print(f"validate_manifest: {exc}", file=sys.stderr)
        return 2
    for finding in findings:
        print(f"{finding.severity}: {finding.code}: {finding.message}")
    if any(finding.severity == "error" for finding in findings):
        return 2
    print(f"validate_manifest: {args.design}: ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
