"""Gold PRD fixtures under ``evals/prototyper/gold``. Labels are provisional until reviewed."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from prototyper.sections import repo_root

GOLD_DIR = repo_root() / "evals" / "prototyper" / "gold"
LABELS = "labels.json"
TRACKS = ("agent", "ml", "unknown")
SIZE_BANDS = ("very_small", "small", "moderate")
SOURCES = ("provisional", "reviewed")


@dataclass(frozen=True)
class GoldCase:
    id: str
    file: str
    text: str
    track: str
    ml_component: bool
    complete: bool
    seeded_missing: tuple[str, ...]
    size_band: str
    rule_should_route: bool
    source: str

    @property
    def path(self) -> Path:
        return GOLD_DIR / self.file


def load_gold(directory: Path | None = None) -> list[GoldCase]:
    """Read and validate the gold set; any inconsistency raises ``ValueError``."""
    base = directory or GOLD_DIR
    raw = json.loads((base / LABELS).read_text(encoding="utf-8"))
    cases: list[GoldCase] = []
    for row in raw["cases"]:
        cid = row["id"]
        if not re.fullmatch(r"[a-z0-9-]+", cid):
            raise ValueError(f"gold id must be kebab-case: {cid!r}")
        path = base / row["file"]
        if not path.is_file():
            raise ValueError(f"{cid}: labelled file missing: {row['file']}")
        text = path.read_text(encoding="utf-8")
        if not text.strip():
            raise ValueError(f"{cid}: empty PRD text")
        if row["size_band"] not in SIZE_BANDS:
            raise ValueError(f"{cid}: size_band {row['size_band']!r} not in {SIZE_BANDS}")
        if row["track"] not in TRACKS:
            raise ValueError(f"{cid}: track {row['track']!r} not in {TRACKS}")
        if row["source"] not in SOURCES:
            raise ValueError(f"{cid}: source {row['source']!r} not in {SOURCES}")
        if not isinstance(row["rule_should_route"], bool):
            raise ValueError(f"{cid}: rule_should_route must be a bool")
        cases.append(
            GoldCase(
                id=cid,
                file=row["file"],
                text=text,
                track=row["track"],
                ml_component=bool(row["ml_component"]),
                complete=bool(row["complete"]),
                seeded_missing=tuple(row["seeded_missing"]),
                size_band=row["size_band"],
                rule_should_route=row["rule_should_route"],
                source=row["source"],
            )
        )
    ids = [c.id for c in cases]
    dupes = sorted({i for i in ids if ids.count(i) > 1})
    if dupes:
        raise ValueError(f"duplicate gold id: {dupes}")
    labelled = {c.file for c in cases}
    unlabelled = sorted(p.name for p in base.glob("*.md") if p.name not in labelled)
    if unlabelled:
        raise ValueError(f"gold files without a label: {unlabelled}")
    return cases
