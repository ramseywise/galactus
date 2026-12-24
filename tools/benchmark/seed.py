"""Apply hidden seed specs to a copy of a clean base, and write the answer key.

    GALACTUS_BENCH_HIDDEN=<hidden> python -m tools.benchmark.seed <base_dir> <out_dir>

This module is only an applier. Every spec (target file, anchor, replacement text, `Reporter`
dimension, the contract it breaks) lives in `<hidden>/seeds/<name>.json`, written by the session
of the plan's Open 1; none is tracked and none appears here. The key is written to
`<hidden>/seed_key.json`; it holds file names and line ranges, so it is never printed or logged.

Stated limits: a range is computed from the edited file, so two specs in one file are applied in
spec-name order and an earlier range is shifted by a later edit above it; a later anchor falling
inside an earlier seeded range is refused. The check that a span "differs from the base" compares
with the text as it stood just before that edit, which is the clean base for a file's first spec.
`MAX_SEED_SPAN` is a default, not measured.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from review.models import Reporter

HIDDEN_ENV = "GALACTUS_BENCH_HIDDEN"
SEEDS_DIR = "seeds"
KEY_NAME = "seed_key.json"
MAX_SEED_SPAN = 15
_CHECKOUT = Path(__file__).resolve().parents[2]
_SPEC_KEYS = frozenset({"file", "anchor", "replacement", "dimension", "contract"})
_DIMENSIONS = frozenset(r.value for r in Reporter)


class SeedError(Exception):
    """Base of every refusal here. Messages never carry a spec's text, name or path."""


class NoSeedSpecsError(SeedError):
    """The seeds directory holds no spec."""


class SeedAnchorError(SeedError):
    """An anchor matched zero or several times, did nothing, or the span is out of bounds."""


class SeedRefusedError(SeedError):
    """The hidden directory or output directory is unusable or inside a git checkout."""


class SeedSpecError(SeedError):
    """A spec file is malformed."""


@dataclass(frozen=True)
class AppliedSeed:
    name: str
    file: str
    start_line: int
    end_line: int
    dimension: str
    contract: str

    def as_key(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "dimension": self.dimension,
            "contract": self.contract,
        }


def in_git_checkout(path: Path) -> bool:
    """True when `path` is, or sits under, this checkout or any directory holding `.git`."""
    resolved = path.resolve()
    try:
        resolved.relative_to(_CHECKOUT)
        return True
    except ValueError:
        pass
    return any((p / ".git").exists() for p in (resolved, *resolved.parents))


def checked_hidden(value: str | Path | None) -> Path:
    """The one hidden-directory guard: set, an existing directory, outside any git checkout.

    Every entry point (seed, harness, scoring) goes through this; none has a looser rule.
    """
    if value is None or str(value) == "":
        raise SeedRefusedError("hidden directory variable is unset")
    hidden = Path(value)
    if not hidden.is_dir():
        raise SeedRefusedError("hidden directory is not readable")
    if in_git_checkout(hidden):
        raise SeedRefusedError("hidden directory is inside a git checkout")
    return hidden.resolve()


def hidden_dir() -> Path:
    return checked_hidden(os.environ.get(HIDDEN_ENV))


def _load_specs(hidden: Path) -> list[tuple[str, dict[str, Any]]]:
    seeds = hidden / SEEDS_DIR
    files = sorted(seeds.glob("*.json")) if seeds.is_dir() else []
    if not files:
        raise NoSeedSpecsError("no seed specs")
    specs = []
    for path in files:
        try:
            spec = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise SeedSpecError("a seed spec is unreadable") from None
        if not isinstance(spec, dict) or set(spec) != _SPEC_KEYS:
            raise SeedSpecError("a seed spec has the wrong keys")
        if not all(isinstance(spec[k], str) and spec[k] for k in _SPEC_KEYS):
            raise SeedSpecError("a seed spec has an empty or non-string value")
        if spec["dimension"] not in _DIMENSIONS:
            raise SeedSpecError("a seed spec names an unknown dimension")
        rel = PurePosixPath(spec["file"])
        if rel.is_absolute() or ".." in rel.parts:
            raise SeedSpecError("a seed spec file is not relative to the base")
        specs.append((path.stem, spec))
    return specs


def _line_of(text: str, index: int) -> int:
    return text.count("\n", 0, index) + 1


def _span(text: str) -> int:
    return len(text.rstrip("\n").split("\n"))


def plan_edits(base_dir: Path, specs: list[tuple[str, dict[str, Any]]]):
    """(edited file texts by relative path, applied seeds in spec order). Writes nothing."""
    texts: dict[str, str] = {}
    applied: list[AppliedSeed] = []
    for name, spec in specs:
        rel = spec["file"]
        if rel not in texts:
            target = base_dir / rel
            try:
                texts[rel] = target.read_bytes().decode("utf-8")
            except (OSError, UnicodeDecodeError):
                raise SeedAnchorError("a seed target file is unreadable") from None
        text, anchor, repl = texts[rel], spec["anchor"], spec["replacement"]
        if anchor == repl:
            raise SeedAnchorError("a replacement equals its anchor")
        count = text.count(anchor)
        if count != 1:
            raise SeedAnchorError(f"an anchor matched {count} times, not once")
        if max(_span(anchor), _span(repl)) > MAX_SEED_SPAN:
            raise SeedAnchorError("a seed span is wider than the limit")
        index = text.index(anchor)
        start = _line_of(text, index)
        old_end = start + _span(anchor) - 1
        for prior in applied:
            if prior.file == rel and start <= prior.end_line and old_end >= prior.start_line:
                raise SeedAnchorError("an anchor falls inside an earlier seeded range")
        edited = text[:index] + repl + text[index + len(anchor) :]
        new_end = start + _span(repl) - 1
        before = text.split("\n")[start - 1 : old_end]
        after = edited.split("\n")[start - 1 : new_end]
        if before == after:
            raise SeedAnchorError("a seeded span does not differ from the base")
        delta = (new_end - start) - (old_end - start)
        applied = [
            AppliedSeed(
                p.name, p.file, p.start_line + delta, p.end_line + delta, p.dimension, p.contract
            )
            if p.file == rel and p.start_line > old_end
            else p
            for p in applied
        ]
        applied.append(AppliedSeed(name, rel, start, new_end, spec["dimension"], spec["contract"]))
        texts[rel] = edited
    return texts, applied


def apply(base_dir: str | Path, out_dir: str | Path) -> list[AppliedSeed]:
    """Apply every hidden spec to a copy of `base_dir` in `out_dir`; write the key.

    Everything is computed before anything is written, so a refusal leaves no output.
    """
    hidden = hidden_dir()
    base = Path(base_dir)
    out = Path(out_dir)
    if not base.is_dir():
        raise SeedRefusedError("base directory is not readable")
    if in_git_checkout(out):
        raise SeedRefusedError("output directory is inside a git checkout")
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise SeedRefusedError("output directory exists and is not empty")
    if (hidden / KEY_NAME).exists():
        raise SeedRefusedError("a seed key already exists; remove it deliberately to re-seed")
    texts, applied = plan_edits(base, _load_specs(hidden))

    shutil.copytree(base, out, symlinks=True, dirs_exist_ok=True)
    for rel, text in texts.items():
        (out / rel).write_bytes(text.encode("utf-8"))
    key = {"seeds": [a.as_key() for a in applied]}
    (hidden / KEY_NAME).write_text(
        json.dumps(key, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return applied


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("usage: python -m tools.benchmark.seed <base_dir> <out_dir>", file=sys.stderr)
        return 2
    try:
        applied = apply(args[0], args[1])
    except SeedError as exc:
        print(f"seed refused: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    print(f"applied {len(applied)} seeds")
    return 0


if __name__ == "__main__":
    sys.exit(main())
