"""The component manifest: `components:` in a design.yaml, checked against run_profile.yaml.

    profile = load_profile(PROFILE_PATH)
    findings = validate(load_design(path)["components"], profile)

`validate` is pure: no file access and no copier. The loaders raise `ManifestError` for
anything they cannot read, because a check that cannot run must not pass.
"""

from __future__ import annotations

import posixpath
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

PROFILE_PATH = Path(__file__).resolve().parent / "run_profile.yaml"

CLASSES = ("render", "adapt", "write")
REQUIRED_FIELDS = ("id", "role", "class")
# Carried by the design for other readers; accepted and not read here.
IGNORED_FIELDS = ("version", "interfaces", "dependencies", "compatibility")
KNOWN_FIELDS = (*REQUIRED_FIELDS, "capability", "paths", "seams", *IGNORED_FIELDS)


class ManifestError(Exception):
    """A design or profile file could not be read or does not have the expected shape."""


class Capability(BaseModel):
    """One entry of run_profile.yaml."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    template_paths: list[str] = Field(min_length=1)
    support_paths: list[str] = Field(default_factory=list)
    render_to: str
    copier_answers: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list)


Profile = Mapping[str, Capability]


@dataclass(frozen=True)
class Finding:
    """One thing wrong with a manifest (`error`) or worth saying about it (`note`)."""

    code: str
    message: str
    severity: str = "error"


def load_yaml(path: Path) -> Any:
    try:
        return yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ManifestError(f"cannot read {path}: {exc}") from exc


def load_profile(path: Path = PROFILE_PATH) -> dict[str, Capability]:
    data = load_yaml(path)
    entries = data.get("capabilities") if isinstance(data, dict) else None
    if not isinstance(entries, dict) or not entries:
        raise ManifestError(f"{path}: expected a non-empty `capabilities:` mapping")
    try:
        profile = {name: Capability.model_validate(entry) for name, entry in entries.items()}
    except ValidationError as exc:
        raise ManifestError(f"{path}: {exc}") from exc
    for name, capability in profile.items():
        for dependency in capability.depends_on:
            if dependency not in profile:
                raise ManifestError(f"{path}: {name} depends on unknown {dependency!r}")
    return profile


def load_design(path: Path) -> dict[str, Any]:
    design = load_yaml(path)
    if not isinstance(design, dict):
        raise ManifestError(f"{path}: not a YAML mapping")
    if "components" not in design:
        raise ManifestError(f"{path}: no `components:` key")
    return design


def _strings(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def _valid_seam(seam: Any) -> bool:
    """A Python symbol (a string) or a config key (`{key: name}`)."""
    if isinstance(seam, str):
        return bool(seam)
    return (
        isinstance(seam, dict)
        and list(seam) == ["key"]
        and isinstance(seam["key"], str)
        and bool(seam["key"])
    )


def _bad_path(path: str) -> bool:
    return path.startswith("/") or ".." in path.split("/") or posixpath.normpath(path) == "."


def seam_name(seam: str | Mapping[str, str]) -> str:
    """What one seam is called: `Settings` and `{key: Settings}` are the same seam."""
    return seam if isinstance(seam, str) else seam["key"]


def worker_files(components: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The files each `write` component of a validated list is expected to write.

    A component with no `paths` is recorded as not known yet; nothing is guessed.
    """
    return [
        {
            "component": entry["id"],
            "paths": sorted(posixpath.normpath(path) for path in entry.get("paths", [])),
            "path_status": "known" if "paths" in entry else "not-known-yet",
        }
        for entry in sorted(components, key=lambda item: item["id"])
        if entry["class"] == "write"
    ]


def seam_owners(components: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The `adapt` component that owns each seam of a validated list.

    One component may name a seam twice; the string form is then the one recorded, so the
    result does not depend on the order the design lists them in.
    """
    owners: dict[tuple[str, str], tuple[Any, str]] = {}
    for entry in components:
        if entry["class"] != "adapt":
            continue
        for seam in entry["seams"]:
            key = (entry["capability"], seam_name(seam))
            if key not in owners or isinstance(seam, str):
                owners[key] = (seam, entry["id"])
    return [
        {"capability": key[0], "seam": owners[key][0], "owner": owners[key][1]}
        for key in sorted(owners)
    ]


def validate(components: Any, profile: Profile) -> list[Finding]:
    """Every finding for a `components:` value, in manifest order."""
    if not isinstance(components, list):
        return [Finding("components-not-list", "components must be a list")]
    if not components:
        return [Finding("components-empty", "components must not be empty")]

    findings: list[Finding] = []

    def add(code: str, message: str) -> None:
        findings.append(Finding(code, message))

    seen_ids: set[str] = set()
    claimed: dict[str, str] = {}
    listed: set[str] = set()
    claimed_seams: dict[tuple[str, str], tuple[int, str]] = {}
    renders: list[tuple[str, str]] = []

    for index, entry in enumerate(components):
        if not isinstance(entry, dict):
            add("entry-not-mapping", f"components[{index}] is not a mapping")
            continue
        name = str(entry.get("id") or f"components[{index}]")
        for field in REQUIRED_FIELDS:
            if not isinstance(entry.get(field), str) or not entry.get(field):
                add("field-required", f"{name}: {field} required")
        for field in entry:
            if field not in KNOWN_FIELDS:
                add("unknown-field", f"{name}: unknown field {field!r}")

        if isinstance(entry.get("id"), str) and entry["id"]:
            if entry["id"] in seen_ids:
                add("duplicate-id", f"duplicate id {name!r}")
            seen_ids.add(entry["id"])

        kind = entry.get("class")
        if isinstance(kind, str) and kind and kind not in CLASSES:
            add("class-unknown", f"{name}: class {kind!r} is not one of {', '.join(CLASSES)}")

        capability = entry.get("capability")
        if kind in ("render", "adapt"):
            if not capability:
                add("capability-required", f"{name}: capability required")
            elif not isinstance(capability, str) or capability not in profile:
                add("capability-unknown", f"{name}: unknown capability {capability!r}")
            else:
                listed.add(capability)
                if kind == "render":
                    renders.append((name, capability))
        elif kind == "write" and "capability" in entry:
            add("capability-on-write", f"{name}: capability not allowed on write")

        if kind == "adapt":
            seams = entry.get("seams")
            if not seams:
                add("seams-required", f"{name}: seams required")
            elif not isinstance(seams, list) or not all(_valid_seam(s) for s in seams):
                add("seam-shape", f"{name}: each seam is a symbol name or {{key: name}}")
            elif isinstance(capability, str) and capability in profile:
                for seam in seams:
                    claim = (capability, seam_name(seam))
                    first = claimed_seams.setdefault(claim, (index, name))
                    if first[0] != index:
                        add(
                            "seam-claimed-twice",
                            f"{first[1]} and {name} both claim the seam "
                            f"{seam_name(seam)!r} of {capability!r}",
                        )

        paths = entry.get("paths")
        if kind == "write" and "paths" not in entry:
            pass  # not known yet; recorded as such, never guessed
        elif not paths:
            add("paths-required", f"{name}: paths required")
        elif not _strings(paths):
            add("paths-shape", f"{name}: paths must be a list of non-empty strings")
        else:
            for path in paths:
                if _bad_path(path):
                    add("path-invalid", f"{name}: path {path!r} must be relative, without '..'")
                    continue
                normal = posixpath.normpath(path)
                if normal in claimed:
                    add(
                        "path-claimed-twice",
                        f"{claimed[normal]} and {name} both claim the path {normal!r}",
                    )
                else:
                    claimed[normal] = name

    for name, capability in renders:
        for dependency in profile[capability].depends_on:
            if dependency not in listed:
                add(
                    "dependency-missing",
                    f"{name}: capability {capability!r} needs {dependency!r} in the list",
                )
    return findings
