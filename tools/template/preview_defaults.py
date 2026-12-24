#!/usr/bin/env python3
"""Print what Copier resolves for copier.yaml's questions, without rendering any files.

Usage (through uv, since Copier is a dev dependency):
    uv run python tools/template/preview_defaults.py project_type=rag "external_systems=[slack,github]"
    uv run python tools/template/preview_defaults.py --all

The values come from Copier's own question phase (`copier_defaults.resolve_all`), so there
is no Jinja handling here. One line per question, `name: value`, the value as inline YAML.

What is checked: the asked questions and their values equal a real render's
`.copier-answers.yml` for three override sets (tests/test_preview_defaults.py). The
derived (`when: false`) values shown by `--all` are Copier's, but no test compares them
with a render.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence

import copier_defaults
import yaml

DERIVED_HEADING = "Derived (when: false) — resolved by Copier, not checked against a render"


def parse_overrides(args: Sequence[str]) -> dict[str, object]:
    """`key=value` arguments, each value parsed as YAML. Exits 2 on any other argument."""
    overrides: dict[str, object] = {}
    for arg in args:
        key, sep, raw = arg.partition("=")
        if not sep or not key:
            print(f"preview_defaults: expected key=value or --all, got {arg!r}", file=sys.stderr)
            raise SystemExit(2)
        try:
            overrides[key] = yaml.safe_load(raw)
        except yaml.YAMLError as exc:
            print(f"preview_defaults: {key}: value is not valid YAML ({exc})", file=sys.stderr)
            raise SystemExit(2) from exc
    return overrides


def preview(overrides: Mapping[str, object]) -> tuple[dict[str, object], frozenset[str]]:
    """(values, hidden) from Copier for these overrides. Exits 2 on an unknown key.

    Copier itself ignores an answer for a name it does not define, which would print a
    default preview as if the override had been applied.
    """
    values, hidden = copier_defaults.resolve_all(overrides)
    unknown = [key for key in overrides if key not in values]
    if unknown:
        print(
            f"preview_defaults: copier.yaml defines no question named: {', '.join(unknown)}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return values, hidden


def inline(value: object) -> str:
    """One-line YAML for a value, with no truncation."""
    text = yaml.safe_dump(value, default_flow_style=True, width=float("inf"), allow_unicode=True)
    return text.removesuffix("\n").removesuffix("\n...")


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    show_all = "--all" in args
    values, hidden = preview(parse_overrides([a for a in args if a != "--all"]))

    for name, value in values.items():
        if name not in hidden:
            print(f"{name}: {inline(value)}")
    if show_all:
        print(f"\n{DERIVED_HEADING}")
        for name, value in values.items():
            if name in hidden:
                print(f"{name}: {inline(value)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
