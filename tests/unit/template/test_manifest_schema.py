"""Tests for tools/template/manifest.py and run_profile.yaml. M1 to M12 and P1 are the table
in .claude/docs/plans/2026-12-27-scaffold-slice-b-manifest-command.md, step 1."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "tools" / "template"))

from manifest import (  # noqa: E402
    load_design,
    load_profile,
    seam_owners,
    validate,
    worker_files,
)

FIXTURE = ROOT / "tools" / "template" / "tests" / "fixtures" / "scaffold_design.yaml"
REUSE_MAP = ROOT / "tools" / "template" / "reuse_map.yaml"
PROFILE = load_profile()


def entry(ident: str, kind: str = "render", **fields) -> dict:
    base = {"id": ident, "role": "r", "class": kind, "paths": [f"src/{ident}.py"]}
    if kind != "write":
        base["capability"] = "tracing"
    if kind == "adapt":
        base["seams"] = ["trace_span"]
    base.update(fields)
    return {k: v for k, v in base.items() if v is not None}


# id -> (components, expected code, substrings the message must hold)
BAD_CASES = {
    "M1": ([entry("a", capability=None)], "capability-required", ["a", "capability required"]),
    "M2": ([entry("a", capability="rag")], "capability-unknown", ["'rag'"]),
    "M3": ([entry("a", "adapt", seams=[])], "seams-required", ["seams required"]),
    "M3-absent": ([entry("a", "adapt", seams=None)], "seams-required", ["seams required"]),
    "M4": ([entry("a", paths=[])], "paths-required", ["paths required"]),
    "M5": (
        [entry("a", paths=["src/x.py"]), entry("b", "write", paths=["src/x.py"])],
        "path-claimed-twice",
        ["a and b", "src/x.py"],
    ),
    "M6": ([entry("a", "other")], "class-unknown", ["render, adapt, write"]),
    "M7": ([entry("a"), entry("a", paths=["src/b.py"])], "duplicate-id", ["'a'"]),
    "M8": (
        [entry("a", "write", capability="tracing")],
        "capability-on-write",
        ["capability not allowed on write"],
    ),
    "M9-absolute": ([entry("a", paths=["/etc/x"])], "path-invalid", ["/etc/x"]),
    "M9-parent": ([entry("a", paths=["src/../../x"])], "path-invalid", ["src/../../x"]),
    "M11": (
        [entry("a", capability="gateway"), entry("b", capability="settings")],
        "dependency-missing",
        ["'tracing'"],
    ),
    "M12": ([], "components-empty", ["components must not be empty"]),
    "M13": (
        [entry("a", "adapt", seams=["Settings"]), entry("b", "adapt", seams=["Settings"])],
        "seam-claimed-twice",
        ["a and b", "'Settings'"],
    ),
    "M13-key": (
        [entry("a", "adapt", seams=["Settings"]), entry("b", "adapt", seams=[{"key": "Settings"}])],
        "seam-claimed-twice",
        ["a and b", "'Settings'"],
    ),
    # `entry` drops a None value, so these two have no `paths` key and an empty one.
    "M4-absent": ([entry("a", paths=None)], "paths-required", ["paths required"]),
    "M4-write-empty": ([entry("a", "write", paths=[])], "paths-required", ["paths required"]),
}


@pytest.mark.parametrize("case", list(BAD_CASES))
def test_rejected(case: str) -> None:
    components, code, texts = BAD_CASES[case]
    findings = validate(components, PROFILE)
    assert [f.code for f in findings] == [code]
    for text in texts:
        assert text in findings[0].message


def test_m10_one_of_each_class_is_clean() -> None:
    components = [entry("a"), entry("b", "adapt"), entry("c", "write")]
    assert validate(components, PROFILE) == []


@pytest.mark.parametrize(
    "components",
    [
        pytest.param([entry("a", "write", paths=None)], id="write-without-paths"),
        pytest.param([entry("a", "adapt", seams=["S", {"key": "S"}])], id="one-owner-repeats"),
        pytest.param(
            [entry("a", "adapt"), entry("b", "adapt", capability="settings")],
            id="same-name-two-capabilities",
        ),
    ],
)
def test_clean(components: list) -> None:
    assert validate(components, PROFILE) == []


def test_worker_files_and_seam_owners_are_sorted_and_order_free() -> None:
    components = [
        entry("z", "write", paths=["src/b.py", "src//a.py"]),
        entry("m", "adapt", seams=[{"key": "x"}, "T"]),
        entry("b", "write", paths=None),
        entry("c", "adapt", capability="settings", seams=[{"key": "x"}, "x"]),
        entry("r"),
    ]
    assert validate(components, PROFILE) == []
    files = [
        {"component": "b", "paths": [], "path_status": "not-known-yet"},
        {"component": "z", "paths": ["src/a.py", "src/b.py"], "path_status": "known"},
    ]
    owners = [
        {"capability": "settings", "seam": "x", "owner": "c"},
        {"capability": "tracing", "seam": "T", "owner": "m"},
        {"capability": "tracing", "seam": {"key": "x"}, "owner": "m"},
    ]
    for ordered in (components, components[::-1]):
        assert worker_files(ordered) == files
        assert seam_owners(ordered) == owners
    flipped = [dict(c, seams=c["seams"][::-1]) if c.get("seams") else c for c in components]
    assert seam_owners(flipped) == owners


def test_fixture_design_is_clean_and_has_one_of_each_class() -> None:
    components = load_design(FIXTURE)["components"]
    assert validate(components, PROFILE) == []
    assert [c["class"] for c in components] == ["render", "adapt", "write"]


def test_ignored_fields_are_accepted_and_unknown_ones_are_not() -> None:
    ignored = entry("a", version=1, interfaces=[], dependencies=[], compatibility={})
    assert validate([ignored], PROFILE) == []
    assert [f.code for f in validate([entry("a", seam=["x"])], PROFILE)] == ["unknown-field"]


def test_profile_lists_the_four_paired_capabilities() -> None:
    assert sorted(PROFILE) == ["eval runner", "gateway", "settings", "tracing"]


def test_p1_profile_names_only_paths_the_reuse_map_knows() -> None:
    entries = yaml.safe_load(REUSE_MAP.read_text(encoding="utf-8"))["entries"]
    known = {e["template_path"] for e in entries if "template_path" in e}
    unknown = [
        (name, path)
        for name, capability in PROFILE.items()
        for path in capability.template_paths
        if path not in known
    ]
    assert unknown == []
    for name, capability in PROFILE.items():
        for path in capability.template_paths:
            assert (ROOT / path).is_file(), (name, path)


def test_support_paths_are_template_files_and_not_counted_as_template_paths() -> None:
    for name, capability in PROFILE.items():
        for path in capability.support_paths:
            assert path.startswith("template/"), (name, path)
            assert (ROOT / path).is_file(), (name, path)
        assert not set(capability.support_paths) & set(capability.template_paths), name
