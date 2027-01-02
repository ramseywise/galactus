"""Render the template and copy the components a design names into a run directory.

    uv run python tools/template/scaffold_run.py --design <design.yaml> --dest <run dir>

No model call: code validates the manifest, computes every copier answer, renders into a
temporary directory and copies only the files run_profile.yaml lists for the design's
`render` and `adapt` components to `<dest>/src/`. `<dest>/.scaffold.lock` records what was
written, plus two lists computed from the design: `worker_files` (what each `write` component
is expected to write) and `seam_owners` (the `adapt` component that owns each seam).

Exit 0 on success (a second run with nothing to do writes nothing), 2 on any refusal,
143 on SIGTERM. The rules:

- `template/` must be clean in git, so the recorded commit describes what was rendered.
- No existing file that differs is ever replaced. Files are written to a temp file and
  hard-linked into place, which fails if the target exists. The lock is the only
  rename-replace.
- No symlink is followed, on the way in or on the way out.
- `<dest>/.scaffold.guard` is held for the whole run. A guard this process did not create
  is never removed.

Plan: .claude/docs/plans/2026-12-27-scaffold-slice-b-manifest-command.md, step 4.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib.metadata
import json
import os
import posixpath
import re
import secrets
import signal
import stat
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import yaml
from copier_defaults import resolve
from manifest import (
    PROFILE_PATH,
    ManifestError,
    Profile,
    load_design,
    load_profile,
    seam_owners,
    worker_files,
)
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from scaffold_answers import AnswersError, answers
from seams import frozen_sha256
from validate_manifest import check_design

ROOT = Path(__file__).resolve().parents[2]
LOCK_NAME = ".scaffold.lock"
GUARD_NAME = ".scaffold.guard"
TMP_PREFIX = ".scaffold-tmp-"
TEMPLATE_PREFIX = "template/_scaffold/"
PATH_VARIABLES = ("py_project_root", "ai_source_root", "lg_agent_dir", "eval_root")

GUARD_ADVICE = (
    "If no run is active, remove it yourself. An incomplete lock from the same template "
    "commit is then finished by rerunning. If the template commit has moved since, check out "
    "the commit the lock records to finish, or delete the destination."
)


class RefusalError(Exception):
    """The run stops with exit 2."""


class Terminated(BaseException):
    """SIGTERM, raised so that the `finally` blocks run."""


@dataclass(frozen=True)
class Planned:
    """One file to write. `path` is relative to dest, `source` to the temp render."""

    path: str
    source: str
    capability: str
    kind: str
    seams: tuple[Any, ...]
    support: bool


def _bad_relative(path: str) -> bool:
    return path.startswith("/") or ".." in path.split("/") or posixpath.normpath(path) == "."


class LockedFile(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    path: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    kind: Literal["render", "adapt"] = Field(alias="class")
    capability: str
    seams: list[Any]
    support: bool
    # The hash outside the seams; only on a Python `adapt` template file.
    frozen_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")

    @field_validator("path")
    @classmethod
    def _inside_dest(cls, value: str) -> str:
        if _bad_relative(value):
            raise ValueError(f"path {value!r} must be relative, without '..'")
        return value


class WorkerFile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    component: str
    paths: list[str]
    path_status: Literal["known", "not-known-yet"]

    @field_validator("paths")
    @classmethod
    def _inside_dest(cls, value: list[str]) -> list[str]:
        for path in value:
            if _bad_relative(path):
                raise ValueError(f"path {path!r} must be relative, without '..'")
        return value


class SeamOwner(BaseModel):
    model_config = ConfigDict(extra="forbid")

    capability: str
    seam: Any
    owner: str


class Lock(BaseModel):
    model_config = ConfigDict(extra="forbid")

    state: Literal["incomplete", "complete"]
    template_commit: str
    copier_version: str
    profile_sha256: str
    answers: dict[str, Any]
    files: list[LockedFile]
    # None: the lock was written before these were recorded. [] means there are none.
    worker_files: list[WorkerFile] | None = None
    seam_owners: list[SeamOwner] | None = None

    def to_bytes(self) -> bytes:
        data = self.model_dump(by_alias=True, mode="json")
        return (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _notice(message: str) -> None:
    print(f"scaffold_run: {message}", file=sys.stderr)


# --- template side ---------------------------------------------------------------------


def _git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise RefusalError(f"git {args[0]} failed in {root}: {result.stderr.strip()}")
    return result.stdout


def template_commit(root: Path) -> str:
    """The commit copier will render. Refuses when `template/` differs from it."""
    dirty = _git(root, "status", "--porcelain", "--untracked-files=all", "--", "template")
    if dirty.strip():
        raise RefusalError(f"template/ has uncommitted changes in {root}:\n{dirty.rstrip()}")
    return _git(root, "rev-parse", "HEAD").strip()


def render_template(root: Path, answer_set: Mapping[str, object], out: Path) -> None:
    """Render the template at `root` into `out`, with this environment's copier."""
    data_file = out.parent / "answers.yml"
    data_file.write_text(yaml.safe_dump(dict(answer_set)), encoding="utf-8")
    command = [
        sys.executable,
        "-m",
        "copier",
        "copy",
        "--trust",
        "--defaults",
        "--quiet",
        "--vcs-ref=HEAD",
        "--data-file",
        str(data_file),
        str(root),
        str(out),
    ]
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RefusalError(f"copier render failed:\n{result.stderr.strip()[-4000:]}")


def _rendered_path(template_path: str, variables: Mapping[str, str]) -> str:
    """Where a template file lands in a render."""
    if not template_path.startswith(TEMPLATE_PREFIX):
        raise RefusalError(f"profile path {template_path!r} is not under {TEMPLATE_PREFIX}")

    def substitute(match: re.Match[str]) -> str:
        if match[1] not in variables:
            raise RefusalError(f"profile path {template_path!r}: unknown variable {match[1]!r}")
        return variables[match[1]]

    path = re.sub(r"\{\{ *(\w+) *\}\}", substitute, template_path[len(TEMPLATE_PREFIX) :])
    return posixpath.normpath(path.removesuffix(".jinja"))


def build_plan(
    components: Sequence[Mapping[str, Any]], profile: Profile, answer_set: Mapping[str, object]
) -> list[Planned]:
    """Every file the design's `render` and `adapt` components need, sorted by path."""
    chosen: dict[str, tuple[str, list[Any]]] = {}
    for entry in components:
        if entry["class"] == "write":
            continue
        kind, seams = chosen.get(entry["capability"], ("render", []))
        if entry["class"] == "adapt":
            kind = "adapt"
            seams = seams + [s for s in entry["seams"] if s not in seams]
        chosen[entry["capability"]] = (kind, seams)

    variables = resolve(PATH_VARIABLES, answer_set)
    plan: dict[str, Planned] = {}

    def add(target: str, source: str, capability: str, support: bool) -> None:
        if _bad_relative(target) or _bad_relative(source):
            raise RefusalError(f"{capability}: profile gives a path outside the run: {target!r}")
        other = plan.get(target)
        if other is None:
            kind, seams = chosen[capability]
            plan[target] = Planned(target, source, capability, kind, tuple(seams), support)
        elif other.source != source or not (support or other.support):
            raise RefusalError(f"{other.capability} and {capability} both map to {target}")

    # Template files first, so a file that is also another capability's support file is
    # locked as the template file.
    for name in sorted(chosen):
        for template_path in profile[name].template_paths:
            source = _rendered_path(template_path, variables)
            target = posixpath.join("src", profile[name].render_to, posixpath.basename(source))
            add(posixpath.normpath(target), source, name, support=False)
    for name in sorted(chosen):
        for template_path in profile[name].support_paths:
            source = _rendered_path(template_path, variables)
            inside = posixpath.relpath(source, variables["py_project_root"])
            inside = inside.removeprefix(variables["ai_source_root"] + "/")
            add(posixpath.join("src", inside), source, name, support=True)

    written_by_hand = {
        posixpath.normpath(path)
        for entry in components
        if entry["class"] == "write"
        for path in entry.get("paths", [])
    }
    claimed = sorted(written_by_hand & set(plan))
    if claimed:
        raise RefusalError(f"a `write` component claims files the scaffold writes: {claimed}")
    return [plan[path] for path in sorted(plan)]


def read_sources(render: Path, plan: Sequence[Planned]) -> dict[str, bytes]:
    """The rendered bytes of every planned file, keyed by destination path."""
    top = Path(os.path.realpath(render))
    contents: dict[str, bytes] = {}
    for item in plan:
        link = first_symlink(top, item.source)
        if link is not None:
            raise RefusalError(f"{item.source}: {link} is a symlink in the render")
        source = top / item.source
        if not Path(os.path.realpath(source)).is_relative_to(top):
            raise RefusalError(f"{item.source}: resolves outside the render")
        if not source.is_file():
            raise RefusalError(f"{item.capability}: the render has no file {item.source}")
        contents[item.path] = source.read_bytes()
    return contents


def frozen_hashes(plan: Sequence[Planned], contents: Mapping[str, bytes]) -> dict[str, str]:
    """The seam-free hash of every Python `adapt` template file, keyed by destination path.

    Refuses unless each seam is located exactly once across its capability's files.
    """
    hashes: dict[str, str] = {}
    located: dict[str, tuple[tuple[Any, ...], list[int]]] = {}
    for item in plan:
        if item.kind != "adapt" or item.support or not item.path.endswith(".py"):
            continue
        try:
            hashes[item.path], counts = frozen_sha256(contents[item.path], item.seams)
        except (SyntaxError, ValueError) as exc:
            raise RefusalError(f"{item.path}: cannot locate its seams: {exc}") from exc
        _, totals = located.get(item.capability, (item.seams, [0] * len(counts)))
        located[item.capability] = (item.seams, [a + b for a, b in zip(totals, counts)])
    wrong = [
        f"{capability}: seam {seam!r} is located {count} times"
        for capability, (seams, counts) in sorted(located.items())
        for seam, count in zip(seams, counts)
        if count != 1
    ]
    if wrong:
        raise RefusalError(f"each seam must be located exactly once: {'; '.join(wrong)}")
    return hashes


# --- destination side ------------------------------------------------------------------


def _lstat(path: Path) -> os.stat_result | None:
    try:
        return os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def first_symlink(top: Path, relative: str) -> Path | None:
    """The first symlink met walking from `top` down to `relative`, never followed."""
    current = top
    for part in relative.split("/"):
        current = current / part
        found = _lstat(current)
        if found is None:
            return None
        if stat.S_ISLNK(found.st_mode):
            return current
    return None


def _refuse_links(dest: Path, paths: Sequence[str]) -> None:
    found = _lstat(dest)
    if found is not None and stat.S_ISLNK(found.st_mode):
        raise RefusalError(f"destination {dest} is a symlink")
    for path in paths:
        link = first_symlink(dest, path)
        if link is not None:
            raise RefusalError(f"{link} is a symlink; nothing is written through a link")


def check_dest(dest: Path, root: Path, plan: Sequence[Planned]) -> None:
    resolved, repo = Path(os.path.realpath(dest)), Path(os.path.realpath(root))
    if repo.is_relative_to(resolved):
        raise RefusalError(f"destination {dest} is the repository root or contains it")
    _refuse_links(dest, [LOCK_NAME, *(item.path for item in plan)])
    if dest.exists() and not dest.is_dir():
        raise RefusalError(f"destination {dest} is not a directory")
    # A directory that holds a guard is refused by the guard itself, with its remedy.
    if dest.is_dir() and not os.path.lexists(dest / GUARD_NAME):
        check_not_foreign(dest)


def check_not_foreign(dest: Path) -> None:
    """Refuse a directory that has content and no lock."""
    entries = set(os.listdir(dest)) - {GUARD_NAME}
    if entries and LOCK_NAME not in entries:
        raise RefusalError(f"destination {dest} is not empty and has no {LOCK_NAME}")


class Guard:
    """The exclusive `<dest>/.scaffold.guard` file for one run."""

    def __init__(self, dest: Path) -> None:
        self.path = dest / GUARD_NAME
        self.token = secrets.token_hex(16)
        self.started = datetime.now(UTC).isoformat(timespec="seconds")
        self.owned = False

    def acquire(self) -> None:
        body = json.dumps({"token": self.token, "pid": os.getpid(), "started": self.started})
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            raise RefusalError(
                f"{self.path} exists ({self._holder()}); another run may be active. {GUARD_ADVICE}"
            ) from None
        except OSError as exc:
            raise RefusalError(f"cannot create {self.path}: {exc}") from exc
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(body.encode("utf-8"))
        except OSError as exc:
            os.unlink(self.path)  # O_EXCL succeeded, so this file is ours.
            raise RefusalError(f"cannot write {self.path}: {exc}") from exc
        self.owned = True

    def _read(self) -> dict[str, Any] | None:
        """The body of a regular guard file, never following a link."""
        found = _lstat(self.path)
        if found is None or not stat.S_ISREG(found.st_mode):
            return None
        try:
            data = json.loads(self.path.read_bytes())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) else None

    def _holder(self) -> str:
        body = self._read()
        if body is None or "pid" not in body or "started" not in body:
            return "its pid and start time cannot be read"
        return f"pid {body['pid']}, started {body['started']}"

    def _mine(self) -> bool:
        body = self._read()
        return body is not None and body.get("token") == self.token

    def verify(self) -> None:
        if not self._mine():
            raise RefusalError(f"{self.path} was removed or replaced during the run; stopping")

    def release(self) -> None:
        """Unlink the guard only when it still carries this run's token."""
        if not self._mine():
            if self.owned:
                _notice(f"{self.path} is no longer this run's guard; left as it is")
            return
        try:
            os.unlink(self.path)
        except OSError as exc:
            _notice(f"could not remove this run's guard {self.path}: {exc}")


def read_lock(dest: Path) -> Lock | None:
    path = dest / LOCK_NAME
    found = _lstat(path)
    if found is None:
        return None
    if not stat.S_ISREG(found.st_mode):
        raise RefusalError(f"{path} is not a regular file")
    try:
        return Lock.model_validate_json(path.read_bytes())
    except (OSError, ValidationError) as exc:
        raise RefusalError(f"{path} cannot be read as a lock; left as it is: {exc}") from exc


def check_lock(dest: Path, old: Lock, new: Lock) -> None:
    """Refuse a rerun the existing lock does not allow. Upgrading is not supported."""
    if old.template_commit != new.template_commit:
        raise RefusalError(
            f"lock is from template commit {old.template_commit}, "
            f"the template is now at {new.template_commit}"
        )
    if old.profile_sha256 != new.profile_sha256:
        raise RefusalError(
            f"run_profile.yaml changed: lock has {old.profile_sha256}, now {new.profile_sha256}"
        )
    absent = object()
    differing = sorted(
        key
        for key in {*old.answers, *new.answers}
        if old.answers.get(key, absent) != new.answers.get(key, absent)
    )
    if differing:
        raise RefusalError(f"answers differ from the lock's: {', '.join(differing)}")
    planned = {f.path: f.sha256 for f in new.files}
    dropped = sorted(f.path for f in old.files if f.path not in planned)
    if dropped:
        raise RefusalError(f"the manifest no longer covers files the lock records: {dropped}")
    if old.state == "incomplete":
        moved = sorted(f.path for f in old.files if f.sha256 != planned[f.path])
        if moved:
            raise RefusalError(f"the render differs from what the incomplete lock planned: {moved}")
        return
    changed = []
    for recorded in old.files:
        target = dest / recorded.path
        link = first_symlink(dest, recorded.path)
        if (
            link is not None
            or not target.is_file()
            or _sha256(target.read_bytes()) != (recorded.sha256)
        ):
            changed.append(recorded.path)
    if changed:
        raise RefusalError(f"files differ from the lock (edited or removed): {', '.join(changed)}")


def preflight(dest: Path, contents: Mapping[str, bytes]) -> None:
    """Refuse before the first write, naming every destination that differs."""
    _refuse_links(dest, [LOCK_NAME, *contents])
    differing = []
    for path, data in sorted(contents.items()):
        parents = [dest.joinpath(*path.split("/")[:i]) for i in range(1, path.count("/") + 1)]
        blocked = any(p.exists() and not p.is_dir() for p in parents)
        if blocked or (os.path.lexists(dest / path) and not _identical(dest / path, data)):
            differing.append(path)
    if differing:
        raise RefusalError(f"these files exist and differ: {', '.join(differing)}")


def _identical(target: Path, data: bytes) -> bool:
    found = _lstat(target)
    return found is not None and stat.S_ISREG(found.st_mode) and target.read_bytes() == data


def after_preflight(dest: Path) -> None:
    """Nothing. The tests replace it to change the destination between check and write."""


def _temp_file(directory: Path, data: bytes) -> Path:
    temp = directory / f"{TMP_PREFIX}{secrets.token_hex(8)}"
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
    except BaseException:
        os.unlink(temp)
        raise
    return temp


def place_file(dest: Path, path: str, data: bytes) -> None:
    """Write one planned file without ever replacing an existing one."""
    _refuse_links(dest, [path])
    directory = dest
    for part in path.split("/")[:-1]:
        directory = directory / part
        if _lstat(directory) is None:
            os.mkdir(directory)
    _refuse_links(dest, [path])
    target = dest / path
    if os.path.lexists(target):
        if _identical(target, data):
            return
        raise RefusalError(f"{path} appeared during the run with other content; it is kept")
    temp = _temp_file(directory, data)
    try:
        os.link(temp, target)
    except FileExistsError:
        if not _identical(target, data):
            raise RefusalError(
                f"{path} appeared during the run with other content; it is kept"
            ) from None
    except OSError as exc:
        raise RefusalError(
            f"cannot link {path} into place ({exc}): this filesystem cannot do "
            "no-replace writes, and there is no fallback"
        ) from exc
    finally:
        os.unlink(temp)


def write_lock(dest: Path, lock: Lock) -> None:
    """The one rename-replace: the lock is this command's own file."""
    temp = _temp_file(dest, lock.to_bytes())
    try:
        os.replace(temp, dest / LOCK_NAME)
    finally:
        if os.path.lexists(temp):
            os.unlink(temp)


def leftover_temps(dest: Path) -> list[str]:
    return sorted(
        str(Path(directory, name).relative_to(dest))
        for directory, _dirs, names in os.walk(dest)
        for name in names
        if name.startswith(TMP_PREFIX)
    )


# --- the run ---------------------------------------------------------------------------


def run(design_path: Path, dest: Path, root: Path) -> str:
    """Scaffold `dest` and return a one-line summary. Raises on every refusal."""
    commit = template_commit(root)
    profile = load_profile(PROFILE_PATH)
    profile_sha = _sha256(PROFILE_PATH.read_bytes())
    findings = check_design(design_path, profile, root)
    for finding in findings:
        print(f"{finding.severity}: {finding.code}: {finding.message}")
    if any(finding.severity == "error" for finding in findings):
        raise RefusalError(f"{design_path}: the manifest is not valid")
    design = load_design(design_path)
    answer_set = answers(design, profile)
    plan = build_plan(design["components"], profile, answer_set)
    check_dest(dest, root, plan)

    created = False
    guard = Guard(dest)
    try:
        try:
            os.mkdir(dest)
            created = True
        except FileExistsError:
            pass
        guard.acquire()
        check_not_foreign(dest)
        components = design["components"]
        return _fill(dest, root, plan, components, guard, commit, profile_sha, answer_set)
    finally:
        guard.release()
        if created:
            with contextlib.suppress(OSError):
                os.rmdir(dest)  # Succeeds only when nothing was written.


def _fill(
    dest: Path,
    root: Path,
    plan: Sequence[Planned],
    components: Sequence[Mapping[str, Any]],
    guard: Guard,
    commit: str,
    profile_sha: str,
    answer_set: Mapping[str, object],
) -> str:
    with tempfile.TemporaryDirectory(prefix="scaffold_render_") as tmp:
        out = Path(tmp) / "render"
        if os.path.lexists(out):
            raise RefusalError(f"render directory {out} is not new")
        render_template(root, answer_set, out)
        contents = read_sources(out, plan)

    frozen = frozen_hashes(plan, contents)
    old = read_lock(dest)
    new = Lock(
        state="incomplete",
        template_commit=commit,
        copier_version=importlib.metadata.version("copier"),
        profile_sha256=profile_sha,
        answers=dict(answer_set),
        files=[
            LockedFile(
                path=item.path,
                sha256=_sha256(contents[item.path]),
                kind=item.kind,
                capability=item.capability,
                seams=list(item.seams),
                support=item.support,
                frozen_sha256=frozen.get(item.path),
            )
            for item in plan
        ],
        worker_files=[WorkerFile(**entry) for entry in worker_files(components)],
        seam_owners=[SeamOwner(**entry) for entry in seam_owners(components)],
    )
    if old is not None:
        check_lock(dest, old, new)
        leftovers = leftover_temps(dest)
        if leftovers:
            _notice(f"temp files left by an earlier run, not removed: {', '.join(leftovers)}")
    preflight(dest, contents)
    after_preflight(dest)

    if (
        old is not None
        and old.state == "complete"
        and (old.files, old.worker_files, old.seam_owners)
        == (new.files, new.worker_files, new.seam_owners)
    ):
        return f"{dest}: unchanged ({len(plan)} files)"

    write_lock(dest, new)
    guard.verify()
    for item in plan:
        place_file(dest, item.path, contents[item.path])
    guard.verify()
    write_lock(dest, new.model_copy(update={"state": "complete"}))
    return f"{dest}: complete ({len(plan)} files)"


def _on_sigterm(_signum: int, _frame: object) -> None:
    raise Terminated


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scaffold a run from a design's components.")
    parser.add_argument("--design", type=Path, required=True)
    parser.add_argument("--dest", type=Path, required=True)
    parser.add_argument("--root", type=Path, default=ROOT, help="repository holding template/")
    args = parser.parse_args(argv)
    handles_signals = threading.current_thread() is threading.main_thread()
    if handles_signals:
        previous = signal.signal(signal.SIGTERM, _on_sigterm)
    try:
        # abspath drops a trailing slash, which would make lstat follow a linked dest.
        summary = run(args.design, Path(os.path.abspath(args.dest)), args.root.resolve())
    except (RefusalError, ManifestError, AnswersError, OSError) as exc:
        _notice(str(exc))
        return 2
    except Terminated:
        _notice("terminated")
        return 143
    finally:
        if handles_signals:
            signal.signal(signal.SIGTERM, previous)
    print(f"scaffold_run: {summary}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
