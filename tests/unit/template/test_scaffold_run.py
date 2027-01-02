"""Tests for tools/template/scaffold_run.py. C1 to C28 (there is no C25) and C3b are from
.claude/docs/plans/2026-12-27-scaffold-slice-b-manifest-command.md, step 4.

The template is rendered once per module, for real. Later runs get a copy of that render
(and only when they ask for the same answers). The rendered root is a clone of this repo,
so nothing here can write into the checkout.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
TOOLS = ROOT / "tools" / "template"
sys.path.insert(0, str(TOOLS))

import scaffold_run  # noqa: E402
from manifest import PROFILE_PATH, load_profile  # noqa: E402
from skeleton_import import expected_imports, import_skeleton  # noqa: E402

GUARD = scaffold_run.GUARD_NAME
LOCK = scaffold_run.LOCK_NAME
SETTINGS = "src/agents/assistant/settings.py"
LEDGER = "src/spend/ledger.py"


def component(ident: str, capability: str, path: str) -> dict:
    return {
        "id": ident,
        "role": "r",
        "class": "render",
        "capability": capability,
        "paths": [path],
    }


BASE = [
    component("evals", "eval runner", "src/evals/pipelines/run.py"),
    component("tracing", "tracing", "src/observability/tracing.py"),
    component("settings", "settings", SETTINGS),
    {"id": "domain", "role": "r", "class": "write", "paths": ["src/domain.py"]},
]
GATEWAY = component("gateway", "gateway", "src/agents/assistant/model/gateway.py")

DRIVER = """
import os, shutil, signal, sys, time
from pathlib import Path
sys.path.insert(0, {tools!r})
import scaffold_run

cache, mode, flag = sys.argv[1:4]

def render(root, answers, out):
    if mode == "block":
        Path(f"{{flag}}.entered").touch()
        while not Path(f"{{flag}}.release").exists():
            time.sleep(0.02)
    shutil.copytree(cache, out, symlinks=True)

scaffold_run.render_template = render
real_place, placed = scaffold_run.place_file, []

def place(dest, path, data):
    if mode in ("kill", "term") and len(placed) == 2:
        os.kill(os.getpid(), signal.SIGKILL if mode == "kill" else signal.SIGTERM)
        time.sleep(30)
    real_place(dest, path, data)
    placed.append(path)

scaffold_run.place_file = place
sys.exit(scaffold_run.main(sys.argv[4:]))
"""


class Env:
    def __init__(self, tmp: Path) -> None:
        self.root = tmp / "repo"
        self.cache = tmp / "render"
        self.first = tmp / "first"
        self.design = write_design(tmp / "design.yaml", BASE)
        self.with_gateway = write_design(tmp / "gateway.yaml", [*BASE, GATEWAY])
        self.driver = tmp / "driver.py"
        self.driver.write_text(DRIVER.format(tools=str(TOOLS)))
        self.answers: dict = {}

    def argv(self, dest: Path, design: Path | None = None, root: Path | None = None) -> list[str]:
        design, root = design or self.design, root or self.root
        return ["--design", str(design), "--dest", str(dest), "--root", str(root)]

    def run(self, dest: Path, design: Path | None = None, root: Path | None = None) -> int:
        return scaffold_run.main(self.argv(dest, design, root))

    def render_copy(self, root: Path, answers: dict, out: Path) -> None:
        assert dict(answers) == self.answers, "the cached render is for other answers"
        shutil.copytree(self.cache, out, symlinks=True)

    def spawn(self, dest: Path, mode: str, flag: Path) -> subprocess.Popen:
        command = [sys.executable, str(self.driver), str(self.cache), mode, str(flag)]
        return subprocess.Popen(
            command + self.argv(dest), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )


def write_design(path: Path, components: list) -> Path:
    path.write_text(yaml.safe_dump({"project_name": "Scaffold Fixture", "components": components}))
    return path


def clone(into: Path) -> Path:
    subprocess.run(["git", "clone", "--quiet", "--shared", str(ROOT), str(into)], check=True)
    return into


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Env:
    """The one real render of this module, through the command itself."""
    env = Env(tmp_path_factory.mktemp("scaffold"))
    clone(env.root)
    real = scaffold_run.render_template

    def keep(root: Path, answers: dict, out: Path) -> None:
        real(root, answers, out)
        env.answers = dict(answers)
        shutil.copytree(out, env.cache, symlinks=True)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(scaffold_run, "render_template", keep)
        assert env.run(env.first) == 0
    return env


@pytest.fixture
def env(rendered: Env, monkeypatch: pytest.MonkeyPatch) -> Env:
    monkeypatch.setattr(scaffold_run, "render_template", rendered.render_copy)
    return rendered


@pytest.fixture
def done(env: Env, tmp_path: Path) -> Path:
    """A destination holding a complete scaffold of the base design."""
    dest = tmp_path / "done"
    shutil.copytree(env.first, dest)
    return dest


def snapshot(top: Path) -> dict[str, bytes | str]:
    found: dict[str, bytes | str] = {}
    for directory, dirs, names in os.walk(top):
        for name in dirs + names:
            path = Path(directory, name)
            key = str(path.relative_to(top))
            if path.is_symlink():
                found[key] = f"-> {os.readlink(path)}"
            elif path.is_file():
                found[key] = path.read_bytes()
    return found


def lock_of(dest: Path) -> dict:
    return json.loads((dest / LOCK).read_text())


def rewrite_lock(dest: Path, **changes: object) -> None:
    (dest / LOCK).write_text(json.dumps({**lock_of(dest), **changes}))


def planned_paths(env: Env) -> list[str]:
    return [entry["path"] for entry in lock_of(env.first)["files"]]


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def wait_for(condition, what: str) -> None:
    deadline = time.monotonic() + 60
    while not condition():
        assert time.monotonic() < deadline, f"timed out waiting for {what}"
        time.sleep(0.02)


def fail_after(monkeypatch: pytest.MonkeyPatch, count: int) -> None:
    real, placed = scaffold_run.place_file, []

    def place(dest: Path, path: str, data: bytes) -> None:
        if len(placed) == count:
            raise OSError("simulated failure")
        real(dest, path, data)
        placed.append(path)

    monkeypatch.setattr(scaffold_run, "place_file", place)


# --- first run, reruns, edits ------------------------------------------------------------


def test_c1_first_run_writes_a_complete_lock_matching_disk(env: Env) -> None:
    lock = lock_of(env.first)
    assert lock["state"] == "complete"
    on_disk = set(snapshot(env.first)) - {LOCK}
    assert {f["path"] for f in lock["files"]} == on_disk
    for entry in lock["files"]:
        assert entry["sha256"] == sha(env.first / entry["path"]), entry["path"]
    support = {f["path"]: f["support"] for f in lock["files"]}
    assert support[SETTINGS] is False
    assert support["src/observability/settings.py"] is True
    assert support["src/core/pipelines/corpus/models.py"] is True
    assert lock["answers"] == env.answers
    assert lock["profile_sha256"] == sha(PROFILE_PATH)
    assert len(lock["template_commit"]) == 40 and lock["copier_version"]


def test_c2_second_run_changes_nothing(env: Env, done: Path) -> None:
    before = snapshot(done)
    times = {key: os.lstat(done / key).st_mtime_ns for key in before}
    assert env.run(done) == 0
    assert snapshot(done) == before
    assert {key: os.lstat(done / key).st_mtime_ns for key in before} == times


def test_c3_edited_file_is_refused(env: Env, done: Path, capsys) -> None:
    (done / SETTINGS).write_text("# mine\n")
    before = snapshot(done)
    assert env.run(done) == 2
    assert SETTINGS in capsys.readouterr().err
    assert snapshot(done) == before
    assert not (done / GUARD).exists()


def test_c3b_one_differing_new_path_stops_every_write(env: Env, done: Path, capsys) -> None:
    profile = load_profile()
    with_gateway = yaml.safe_load(env.with_gateway.read_text())
    base = yaml.safe_load(env.design.read_text())
    assert scaffold_run.answers(with_gateway, profile) == scaffold_run.answers(base, profile)
    plan = scaffold_run.build_plan(
        with_gateway["components"], profile, scaffold_run.answers(with_gateway, profile)
    )
    new = sorted({item.path for item in plan} - set(planned_paths(env)))
    assert len(new) > 1
    assert new[-1] == LEDGER == max(item.path for item in plan)
    (done / LEDGER).parent.mkdir(parents=True)
    (done / LEDGER).write_text("# mine\n")
    before = snapshot(done)
    assert env.run(done, env.with_gateway) == 2
    assert LEDGER in capsys.readouterr().err
    assert snapshot(done) == before
    assert not (done / GUARD).exists()


def test_added_component_completes_and_every_capability_imports(env: Env, done: Path) -> None:
    assert env.run(done, env.with_gateway) == 0
    lock = lock_of(done)
    assert lock["state"] == "complete"
    profile = load_profile()
    assert {f["capability"] for f in lock["files"]} == set(profile)
    modules = expected_imports([*BASE, GATEWAY], profile)
    assert len(modules) == len(profile)
    assert import_skeleton(done, modules) == modules


def test_c4_write_paths_are_never_created(env: Env, tmp_path: Path) -> None:
    assert not (env.first / "src" / "domain.py").exists()
    claim = {"id": "mine", "role": "r", "class": "write", "paths": [LEDGER]}
    design = write_design(tmp_path / "claim.yaml", [*BASE, GATEWAY, claim])
    assert env.run(tmp_path / "run", design) == 2
    assert not (tmp_path / "run").exists()


def test_c5_temp_dir_is_removed_on_success_and_failure(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    temp = tmp_path / "temp"
    temp.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp))
    seen: list[Path] = []

    def render(root: Path, answers: dict, out: Path) -> None:
        seen.append(out)
        env.render_copy(root, answers, out)

    monkeypatch.setattr(scaffold_run, "render_template", render)
    assert env.run(tmp_path / "ok") == 0

    def broken(root: Path, answers: dict, out: Path) -> None:
        seen.append(out)
        env.render_copy(root, answers, out)
        raise scaffold_run.RefusalError("render failed")

    monkeypatch.setattr(scaffold_run, "render_template", broken)
    assert env.run(tmp_path / "bad") == 2
    assert len(seen) == 2 and all(path.is_relative_to(temp) for path in seen)
    assert list(temp.iterdir()) == []
    assert not (tmp_path / "bad").exists()


def test_c6_two_capabilities_on_one_file_are_refused(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    data = yaml.safe_load(PROFILE_PATH.read_text())
    entries = data["capabilities"]
    entries["tracing"] = {**entries["settings"], "copier_answers": {}}
    entries["tracing"]["copier_answers"] = {"observability_provider": "langfuse"}
    path = tmp_path / "profile.yaml"
    path.write_text(yaml.safe_dump(data))
    monkeypatch.setattr(scaffold_run, "PROFILE_PATH", path)
    assert env.run(tmp_path / "run") == 2
    assert "both map to" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()


# --- worker files and seam owners (.claude/docs/plans/2027-01-02-...seam-owners.md) -------

ADAPT = {**component("settings", "settings", SETTINGS), "class": "adapt", "seams": ["Settings"]}
PATHLESS = {"id": "later", "role": "r", "class": "write"}
OWNED = [*(ADAPT if c["id"] == "settings" else c for c in BASE), PATHLESS]


def seam_pairs(lock: dict) -> set[tuple[str, str]]:
    return {(f["capability"], json.dumps(s)) for f in lock["files"] for s in f["seams"]}


def test_l1_lock_records_known_and_not_known_worker_files(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    assert env.run(dest, write_design(tmp_path / "owned.yaml", OWNED)) == 0
    assert lock_of(dest)["worker_files"] == [
        {"component": "domain", "paths": ["src/domain.py"], "path_status": "known"},
        {"component": "later", "paths": [], "path_status": "not-known-yet"},
    ]


def test_l2_every_seam_in_the_files_has_exactly_one_owner(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    assert env.run(dest, write_design(tmp_path / "owned.yaml", OWNED)) == 0
    lock = lock_of(dest)
    owned = [(o["capability"], json.dumps(o["seam"])) for o in lock["seam_owners"]]
    assert owned and sorted(owned) == sorted(seam_pairs(lock))
    assert lock["seam_owners"] == [
        {"capability": "settings", "seam": "Settings", "owner": "settings"}
    ]


def test_l3_a_new_write_component_rewrites_the_lock_once(
    env: Env, done: Path, tmp_path: Path
) -> None:
    design = write_design(tmp_path / "more.yaml", [*BASE, PATHLESS])
    copied = {key: value for key, value in snapshot(done).items() if key != LOCK}
    assert env.run(done, design) == 0
    assert [w["component"] for w in lock_of(done)["worker_files"]] == ["domain", "later"]
    assert {key: value for key, value in snapshot(done).items() if key != LOCK} == copied
    once = (done / LOCK).read_bytes()
    assert env.run(done, design) == 0
    assert (done / LOCK).read_bytes() == once


def test_l4_a_lock_without_the_lists_is_accepted_and_gets_them(env: Env, done: Path) -> None:
    current = lock_of(done)
    older = {k: v for k, v in current.items() if k not in ("worker_files", "seam_owners")}
    (done / LOCK).write_text(json.dumps(older))
    assert env.run(done) == 0
    assert lock_of(done) == current


def test_l5_a_worker_path_outside_the_dest_is_refused(env: Env, done: Path, capsys) -> None:
    escaped = {"component": "domain", "paths": ["../x"], "path_status": "known"}
    rewrite_lock(done, worker_files=[escaped])
    before = snapshot(done)
    assert env.run(done) == 2
    assert "cannot be read as a lock" in capsys.readouterr().err
    assert snapshot(done) == before


def test_l6_two_claimants_of_a_seam_write_nothing(env: Env, tmp_path: Path, capsys) -> None:
    second = {**ADAPT, "id": "other", "paths": ["src/other.py"]}
    design = write_design(tmp_path / "twice.yaml", [*OWNED, second])
    assert env.run(tmp_path / "run", design) == 2
    assert "seam-claimed-twice" in capsys.readouterr().out
    assert not (tmp_path / "run").exists()


# --- partial runs ------------------------------------------------------------------------


def test_c7_failure_part_way_leaves_an_incomplete_lock_that_completes(
    env: Env, tmp_path: Path, capsys
) -> None:
    dest = tmp_path / "run"
    with pytest.MonkeyPatch.context() as patch:
        fail_after(patch, 3)
        assert env.run(dest) == 2
    lock = lock_of(dest)
    assert lock["state"] == "incomplete"
    assert lock["files"] == lock_of(env.first)["files"]
    assert not (dest / GUARD).exists()
    written = sorted(set(snapshot(dest)) - {LOCK})
    assert written == planned_paths(env)[:3]

    originals = {path: (dest / path).read_bytes() for path in written[:2]}
    for path in originals:
        (dest / path).write_text("# mine\n")
    before = snapshot(dest)
    assert env.run(dest) == 2
    error = capsys.readouterr().err
    assert all(path in error for path in originals)
    assert snapshot(dest) == before

    for path, data in originals.items():
        (dest / path).write_bytes(data)
    assert env.run(dest) == 0
    assert snapshot(dest) == snapshot(env.first)


def test_c8_second_run_refuses_while_the_first_holds_the_guard(env: Env, tmp_path: Path) -> None:
    dest, flag = tmp_path / "run", tmp_path / "flag"
    winner = env.spawn(dest, "block", flag)
    try:
        wait_for(Path(f"{flag}.entered").exists, "the first run")
        held = (dest / GUARD).read_bytes()
        assert env.run(dest) == 2
        assert (dest / GUARD).read_bytes() == held
    finally:
        Path(f"{flag}.release").touch()
        winner.communicate(timeout=60)
    assert winner.returncode == 0


def test_c9_truncated_lock_is_left_alone(env: Env, done: Path) -> None:
    (done / LOCK).write_bytes((done / LOCK).read_bytes()[:40])
    before = snapshot(done)
    assert env.run(done) == 2
    assert snapshot(done) == before


def test_c10_lock_from_another_commit_names_both(env: Env, done: Path, capsys) -> None:
    current = lock_of(done)["template_commit"]
    rewrite_lock(done, template_commit="0" * 40)
    before = snapshot(done)
    assert env.run(done) == 2
    error = capsys.readouterr().err
    assert "0" * 40 in error and current in error
    assert snapshot(done) == before


@pytest.mark.parametrize("which", ["root", "ancestor"])
def test_c11_dest_that_is_or_contains_the_repo(env: Env, which: str, capsys) -> None:
    dest = env.root if which == "root" else env.root.parent
    assert env.run(dest) == 2
    assert "repository root" in capsys.readouterr().err
    assert not (dest / GUARD).exists() and not (dest / LOCK).exists()


def test_c12_symlinked_source_is_refused(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    secret = tmp_path / "secret"
    secret.write_text("outside\n")

    def render(root: Path, answers: dict, out: Path) -> None:
        env.render_copy(root, answers, out)
        (out / SETTINGS).unlink()
        (out / SETTINGS).symlink_to(secret)

    monkeypatch.setattr(scaffold_run, "render_template", render)
    assert env.run(tmp_path / "run") == 2
    assert "symlink" in capsys.readouterr().err
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("what", ["dest", "dest-slash", "lock", "target"])
def test_c12_symlinked_destination_is_not_followed(
    env: Env, done: Path, tmp_path: Path, what: str, capsys
) -> None:
    outside = tmp_path / "outside"
    if what.startswith("dest"):
        outside.mkdir()
        dest = tmp_path / "link"
        dest.symlink_to(outside)
        argument = f"{dest}/" if what == "dest-slash" else str(dest)
    else:
        path = done / (LOCK if what == "lock" else SETTINGS)
        path.rename(outside)
        path.symlink_to(outside)
        argument = str(done)
    before = snapshot(tmp_path)
    argv = ["--design", str(env.design), "--dest", argument, "--root", str(env.root)]
    assert scaffold_run.main(argv) == 2
    assert "symlink" in capsys.readouterr().err
    assert snapshot(tmp_path) == before


def test_c13_non_empty_dest_without_a_lock(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    dest.mkdir()
    (dest / "notes.txt").write_text("mine\n")
    before = snapshot(dest)
    assert env.run(dest) == 2
    assert snapshot(dest) == before


def test_c14_dirty_template_is_refused_and_dirty_tools_are_not(
    env: Env, tmp_path: Path, capsys
) -> None:
    root = clone(tmp_path / "repo")
    tracked = root / "template" / "design.yaml.jinja"
    original = tracked.read_bytes()
    untracked = root / "template" / "untracked.txt"
    for change, name in ((tracked, "design.yaml.jinja"), (untracked, "untracked.txt")):
        change.write_text("changed\n")
        assert env.run(tmp_path / "run", root=root) == 2
        assert name in capsys.readouterr().err
        assert not (tmp_path / "run").exists()
        if change is tracked:
            tracked.write_bytes(original)
        else:
            untracked.unlink()
    (root / "tools" / "template" / "untracked.txt").write_text("new\n")
    assert env.run(tmp_path / "run", root=root) == 0


# --- the guard ---------------------------------------------------------------------------


def dead_pid() -> int:
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait()
    return process.pid


def assert_guard_refuses(env: Env, dest: Path, capsys) -> None:
    before = snapshot(dest)
    assert env.run(dest) == 2
    error = capsys.readouterr().err
    assert str(dest / GUARD) in error and "remove it yourself" in error
    assert snapshot(dest) == before


def test_c15_a_dest_holding_only_a_guard_is_refused(env: Env, tmp_path: Path, capsys) -> None:
    dest = tmp_path / "run"
    dest.mkdir()
    (dest / GUARD).write_text(json.dumps({"token": "x", "pid": os.getpid(), "started": "now"}))
    assert_guard_refuses(env, dest, capsys)


def test_c16_unreadable_guard_body_is_left_alone(env: Env, tmp_path: Path, capsys) -> None:
    dest = tmp_path / "run"
    dest.mkdir()
    (dest / GUARD).write_bytes(b"not a guard\x00")
    assert_guard_refuses(env, dest, capsys)


def test_c16_symlinked_guard_is_left_alone(env: Env, tmp_path: Path, capsys) -> None:
    dest, target = tmp_path / "run", tmp_path / "target"
    dest.mkdir()
    target.write_text("not a guard")
    (dest / GUARD).symlink_to(target)
    assert_guard_refuses(env, dest, capsys)
    assert (dest / GUARD).is_symlink() and target.read_text() == "not a guard"


def test_c20_guard_of_a_dead_process_is_refused(env: Env, tmp_path: Path, capsys) -> None:
    dest = tmp_path / "run"
    dest.mkdir()
    body = json.dumps({"token": "x", "pid": dead_pid(), "started": "2000-01-01T00:00:00+00:00"})
    (dest / GUARD).write_text(body)
    assert_guard_refuses(env, dest, capsys)
    assert (dest / GUARD).read_text() == body


def test_c18_of_two_overlapping_runs_exactly_one_proceeds(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    flags = [tmp_path / "a", tmp_path / "b"]
    runs = [env.spawn(dest, "block", flag) for flag in flags]
    try:
        wait_for(lambda: any(r.poll() is not None for r in runs), "one run to exit")
        wait_for(
            lambda: any(Path(f"{f}.entered").exists() for f in flags), "one run to hold the dest"
        )
        loser = next(i for i, r in enumerate(runs) if r.poll() is not None)
        winner = 1 - loser
        assert runs[loser].returncode == 2
        assert runs[winner].poll() is None
        assert json.loads((dest / GUARD).read_text())["pid"] == runs[winner].pid
        assert not Path(f"{flags[loser]}.entered").exists()
    finally:
        for flag in flags:
            Path(f"{flag}.release").touch()
        for process in runs:
            process.communicate(timeout=60)
    assert sorted(r.returncode for r in runs) == [0, 2]
    assert lock_of(dest)["state"] == "complete" and not (dest / GUARD).exists()


def test_c23_guard_removed_before_the_first_write(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "run"
    monkeypatch.setattr(scaffold_run, "after_preflight", lambda d: (d / GUARD).unlink())
    assert env.run(dest) == 2
    assert set(snapshot(dest)) == {LOCK}
    assert lock_of(dest)["state"] == "incomplete"


def test_c23_guard_replaced_before_the_final_lock_rewrite(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, real = tmp_path / "run", scaffold_run.place_file
    other = json.dumps({"token": "other", "pid": 1, "started": "now"})

    def place(d: Path, path: str, data: bytes) -> None:
        real(d, path, data)
        (d / GUARD).write_text(other)

    monkeypatch.setattr(scaffold_run, "place_file", place)
    assert env.run(dest) == 2
    assert lock_of(dest)["state"] == "incomplete"
    assert (dest / GUARD).read_text() == other


def test_c23_refusal_prints_the_holder(env: Env, tmp_path: Path, capsys) -> None:
    dest = tmp_path / "run"
    dest.mkdir()
    (dest / GUARD).write_text(
        json.dumps({"token": "x", "pid": 4242, "started": "2000-01-02T03:04:05+00:00"})
    )
    assert env.run(dest) == 2
    error = capsys.readouterr().err
    assert "pid 4242" in error and "2000-01-02T03:04:05+00:00" in error


def test_c24_a_killed_run_is_finished_after_removing_the_guard(
    env: Env, tmp_path: Path, capsys
) -> None:
    dest = tmp_path / "run"
    process = env.spawn(dest, "kill", tmp_path / "flag")
    process.communicate(timeout=60)
    assert process.returncode == -signal.SIGKILL
    assert (dest / GUARD).exists() and lock_of(dest)["state"] == "incomplete"
    assert env.run(dest) == 2
    error = capsys.readouterr().err
    assert "finished by rerunning" in error and "delete the destination" in error
    (dest / GUARD).unlink()
    assert env.run(dest) == 0
    assert snapshot(dest) == snapshot(env.first)


def test_sigterm_releases_the_guard(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    process = env.spawn(dest, "term", tmp_path / "flag")
    process.communicate(timeout=60)
    assert process.returncode == 143
    assert not (dest / GUARD).exists() and lock_of(dest)["state"] == "incomplete"


def test_keyboard_interrupt_releases_the_guard(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(dest: Path) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(scaffold_run, "after_preflight", interrupt)
    with pytest.raises(KeyboardInterrupt):
        env.run(tmp_path / "run")
    assert not (tmp_path / "run").exists()


def test_c26_losing_the_mkdir_race_deletes_nothing(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, real = tmp_path / "run", os.mkdir

    def mkdir(path, *args, **kwargs):
        if Path(path) == dest:
            real(path)
            (dest / GUARD).write_text("theirs")
            (dest / "theirs.py").write_text("theirs")
            raise FileExistsError(errno.EEXIST, "exists", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "mkdir", mkdir)
    assert env.run(dest) == 2
    assert snapshot(dest) == {GUARD: b"theirs", "theirs.py": b"theirs"}
    assert "rmtree" not in Path(scaffold_run.__file__).read_text()


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_c28_read_only_dest_refuses(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    dest.mkdir()
    dest.chmod(0o500)
    try:
        assert env.run(dest) == 2
        assert list(dest.iterdir()) == []
    finally:
        dest.chmod(0o700)


def test_c28_guard_that_is_a_directory_is_left(env: Env, tmp_path: Path) -> None:
    dest = tmp_path / "run"
    (dest / GUARD).mkdir(parents=True)
    assert env.run(dest) == 2
    assert (dest / GUARD).is_dir() and list(dest.iterdir()) == [dest / GUARD]


def test_c28_failed_release_after_success_is_a_notice(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    dest, real = tmp_path / "run", os.unlink

    def unlink(path, *args, **kwargs):
        if str(path) == str(dest / GUARD):
            raise PermissionError(errno.EPERM, "no", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", unlink)
    assert env.run(dest) == 0
    assert "could not remove" in capsys.readouterr().err
    assert lock_of(dest)["state"] == "complete" and (dest / GUARD).exists()


# --- writes ------------------------------------------------------------------------------


@pytest.mark.parametrize("moment", ["after-preflight", "at-link"])
@pytest.mark.parametrize("same", [False, True])
def test_c17_a_file_appearing_after_preflight(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys, moment: str, same: bool
) -> None:
    dest = tmp_path / "run"
    data = (env.first / SETTINGS).read_bytes() if same else b"# mine\n"

    def appear() -> None:
        (dest / SETTINGS).parent.mkdir(parents=True, exist_ok=True)
        (dest / SETTINGS).write_bytes(data)

    if moment == "after-preflight":
        monkeypatch.setattr(scaffold_run, "after_preflight", lambda _dest: appear())
    else:
        real = os.link

        def link(source, target, **kwargs):
            if Path(target) == dest / SETTINGS:
                appear()
            return real(source, target, **kwargs)

        monkeypatch.setattr(os, "link", link)
    assert env.run(dest) == (0 if same else 2)
    assert (dest / SETTINGS).read_bytes() == data
    assert lock_of(dest)["state"] == ("complete" if same else "incomplete")
    if not same:
        assert SETTINGS in capsys.readouterr().err
    assert not list(dest.rglob(f"{scaffold_run.TMP_PREFIX}*"))


@pytest.mark.parametrize("field", ["answers", "profile_sha256"])
def test_c19_rerun_with_other_answers_or_profile(env: Env, done: Path, field: str, capsys) -> None:
    changed = {**lock_of(done)["answers"], "cloud": "aws"} if field == "answers" else "0" * 64
    rewrite_lock(done, **{field: changed})
    before = snapshot(done)
    assert env.run(done) == 2
    error = capsys.readouterr().err
    assert ("cloud" if field == "answers" else "run_profile.yaml changed") in error
    assert snapshot(done) == before


def test_lock_files_the_manifest_dropped_are_refused(
    env: Env, done: Path, tmp_path: Path, capsys
) -> None:
    # Dropping `settings` changes no answer, so only the dropped-files check can refuse.
    design = write_design(tmp_path / "fewer.yaml", [c for c in BASE if c["id"] != "settings"])
    before = snapshot(done)
    assert env.run(done, design) == 2
    assert "no longer covers" in capsys.readouterr().err
    assert snapshot(done) == before


def test_c21_symlinked_ancestor_is_not_written_through(env: Env, tmp_path: Path) -> None:
    dest, outside = tmp_path / "run", tmp_path / "outside"
    outside.mkdir()
    shutil.copytree(env.first, dest)
    shutil.rmtree(dest / "src")
    (dest / "src").symlink_to(outside)
    assert env.run(dest) == 2
    assert list(outside.iterdir()) == []


def test_c22_no_hard_links_refuses_without_a_fallback(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    dest = tmp_path / "run"
    renamed: list[str] = []
    real_replace, real_rename = os.replace, os.rename

    def link(source, target, **kwargs):
        raise OSError(errno.EPERM, "no hard links")

    def replace(source, target, **kwargs):
        renamed.append(str(target))
        return real_replace(source, target, **kwargs)

    def rename(source, target, **kwargs):
        renamed.append(str(target))
        return real_rename(source, target, **kwargs)

    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(os, "replace", replace)
    monkeypatch.setattr(os, "rename", rename)
    assert env.run(dest) == 2
    assert "no-replace" in capsys.readouterr().err
    assert [t for t in renamed if t.startswith(str(dest))] == [str(dest / LOCK)]
    assert set(snapshot(dest)) == {LOCK}
    assert lock_of(dest)["state"] == "incomplete"


def test_c27_ancestor_linked_during_the_render(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, outside = tmp_path / "run", tmp_path / "outside"
    outside.mkdir()

    def render(root: Path, answers: dict, out: Path) -> None:
        env.render_copy(root, answers, out)
        (dest / "src").symlink_to(outside)

    monkeypatch.setattr(scaffold_run, "render_template", render)
    assert env.run(dest) == 2
    assert list(outside.iterdir()) == []


def test_c27_ancestor_linked_after_the_preflight(
    env: Env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest, outside = tmp_path / "run", tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(scaffold_run, "after_preflight", lambda d: (d / "src").symlink_to(outside))
    assert env.run(dest) == 2
    assert list(outside.iterdir()) == []
    assert lock_of(dest)["state"] == "incomplete"


def test_leftover_temp_files_are_listed_and_kept(env: Env, done: Path, capsys) -> None:
    leftover = done / "src" / f"{scaffold_run.TMP_PREFIX}dead"
    leftover.write_text("partial")
    assert env.run(done) == 0
    assert leftover.name in capsys.readouterr().err
    assert leftover.read_text() == "partial"
