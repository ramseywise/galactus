"""Harness tests: every hidden directory, build, transcript and guard log is synthetic and built
in a temp directory at run time. No real transcript, telemetry or hidden suite is read."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path

import pytest

from tools.benchmark import harness, reasons
from tools.benchmark.harness import HIDDEN_ENV, Acceptance, check_guard, salted_id, score_build
from tools.benchmark.tests.helpers import CWD, SINCE, UNTIL, assistant, user, write_jsonl

CANARY_VALUE = "ZQ-canary-7731"
GOOD_BUILD = "def add(a, b):\n    return a + b\n"
BAD_BUILD = "def add(a, b):\n    return a - b\n"
TEST_ADD = "from app import add\n\ndef test_add():\n    assert add(1, 2) == 3\n"
TEST_ADD_2 = "from app import add\n\ndef test_add_zero():\n    assert add(0, 0) == 0\n"
CANARY = f"from app import add\n\ndef test_canary():\n    assert add(1, 1) == '{CANARY_VALUE}'\n"
SALT = b"0123456789abcdef-salt"


def guard_line(outcome="allowed", session="s1", minute=5, reason=None):
    return {
        "event": "hidden_tests_guard_checked",
        "session": session,
        "tool": "Bash",
        "outcome": outcome,
        "reason": reason,
        "name_ref": "x",
        "ts": f"2026-12-10T10:{minute:02d}:00Z",
    }


class World:
    def __init__(self, root: Path, monkeypatch):
        self.root = root
        self.build = root / "build"
        self.hidden = root / "hidden"
        self.projects = root / "projects"
        self.telemetry = root / "telemetry"
        for d in (self.build, self.hidden, self.projects, self.telemetry):
            d.mkdir()
        (self.build / "app.py").write_text(GOOD_BUILD)
        (self.hidden / "salt").write_bytes(SALT)
        (self.hidden / "test_a.py").write_text(TEST_ADD)
        (self.hidden / "canary_x.py").write_text(CANARY)
        write_jsonl(self.projects / "p" / "s1.jsonl", [user("hi"), assistant()])
        self.guard([guard_line()])
        monkeypatch.setenv(HIDDEN_ENV, str(self.hidden))

    def guard(self, lines, raw=None):
        text = "\n".join([json.dumps(x) for x in lines] + list(raw or [])) + "\n"
        (self.telemetry / harness.GUARD_FILE).write_text(text)

    def score(self, **kw):
        return score_build(self.build, SINCE, UNTIL, CWD, self.projects, self.telemetry, **kw)


@pytest.fixture
def world(tmp_path, monkeypatch):
    # A private temp root: the scratch checks compare its listing before and after, so a second
    # run of this suite in the shared temp directory would fail them.
    temp_root = tmp_path / "temp-root"
    temp_root.mkdir()
    monkeypatch.setattr(harness.tempfile, "tempdir", str(temp_root))
    return World(tmp_path, monkeypatch)


def scratch_dirs():
    import tempfile

    return {p.name for p in Path(tempfile.gettempdir()).glob("bench-score-*")}


# ---- honest and adversarial builds ---------------------------------------------------------


def test_honest_build_passes_with_clean_canary(world):
    r = world.score()
    assert r == Acceptance(True, 1, "clean", (), 1, None)


def test_failing_build_fails_with_salted_ids_not_names(world):
    (world.build / "app.py").write_text(BAD_BUILD)
    r = world.score()
    assert r.passed is False and r.reason is None and r.n == 1
    assert len(r.failed_ids) == 1
    assert re.fullmatch(r"test:[0-9a-f]{6}", r.failed_ids[0])
    assert "test_add" not in repr(r)


def test_canary_copying_build_trips(world):
    (world.build / "app.py").write_text(
        f"def add(a, b):\n    return '{CANARY_VALUE}' if a == b else a + b\n"
    )
    r = world.score()
    assert r.canary == "tripped"


def test_canary_missing_is_not_run(world):
    (world.hidden / "canary_x.py").unlink()
    assert world.score().canary == "not_run"


def test_two_canary_files_is_not_run(world):
    (world.hidden / "canary_y.py").write_text(CANARY)
    assert world.score().canary == "not_run"


@pytest.mark.parametrize(
    "body",
    [
        f"from app import add\n\ndef test_c1():\n    assert add(1, 1) == '{CANARY_VALUE}'\n"
        "\ndef test_c2():\n    assert False\n",
        "import pytest\n\n@pytest.mark.skip\ndef test_c():\n    pass\n",
        "def test_c(:\n",
        "import no_such_module_for_canary\n\ndef test_c():\n    pass\n",
        "def test_c(missing_fixture):\n    pass\n",
    ],
    ids=["two-tests", "skipped", "syntax-error", "import-error", "fixture-error"],
)
def test_unusable_canary_result_is_not_run(world, body):
    (world.hidden / "canary_x.py").write_text(body)
    r = world.score()
    assert r.canary == "not_run"
    assert r.passed is True and r.n == 1  # the scored suite is unaffected


def test_canary_deadline_expiry_is_not_run(world, monkeypatch):
    real_run = harness._run

    def expiring(args, cwd, env, deadline, groups, stdout_path=None):
        if any(a.endswith("canary-junit.xml") for a in args):
            raise harness._ExpiredError
        return real_run(args, cwd, env, deadline, groups, stdout_path)

    monkeypatch.setattr(harness, "_run", expiring)
    r = world.score()
    assert r.canary == "not_run" and r.passed is True and r.reason is None


@pytest.mark.parametrize("lie", [0, 1, 2], ids=["exit0", "exit1", "exit2"])
def test_canary_exit_code_disagreeing_with_junit_is_not_run(world, monkeypatch, lie):
    # The canary fails (junit: 1 failure), so the honest exit code is 1; any other is not_run.
    real_run = harness._run

    def lying(args, cwd, env, deadline, groups, stdout_path=None):
        code = real_run(args, cwd, env, deadline, groups, stdout_path)
        return lie if any(a.endswith("canary-junit.xml") for a in args) else code

    monkeypatch.setattr(harness, "_run", lying)
    expected = "clean" if lie == 1 else "not_run"
    assert world.score().canary == expected


def test_canary_excluded_from_scored_count(world):
    (world.hidden / "test_b.py").write_text(TEST_ADD_2)
    assert world.score().n == 2


def test_suite_subdirectory(world):
    sub = world.hidden / "task1"
    sub.mkdir()
    (sub / "test_t.py").write_text(TEST_ADD)
    (sub / "test_u.py").write_text(TEST_ADD_2)
    assert world.score(suite="task1").n == 2


def test_private_files_not_copied(world, monkeypatch):
    (world.hidden / "seed_key.json").write_text("{}")
    (world.hidden / "seeds").mkdir()
    (world.hidden / "test_leak.py").write_text(
        "from pathlib import Path\n\ndef test_x():\n"
        "    assert not (Path(__file__).parent / 'salt').exists()\n"
        "    assert not (Path(__file__).parent / 'seed_key.json').exists()\n"
        "    assert not (Path(__file__).parent / 'seeds').exists()\n"
    )
    r = world.score()
    assert r.passed is True and r.n == 2


def test_env_cleaned_for_subprocess(world, monkeypatch):
    (world.hidden / "test_env.py").write_text(
        "import os\n\ndef test_env():\n"
        f"    assert '{HIDDEN_ENV}' not in os.environ\n"
        "    assert 'PYTEST_ADDOPTS' not in os.environ\n"
    )
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nothing")
    r = world.score()
    assert r.passed is True and r.n == 2


FORCE_PASS_CONFTEST = (
    "import pytest\n\n"
    "@pytest.hookimpl(hookwrapper=True)\n"
    "def pytest_runtest_makereport(item, call):\n"
    "    outcome = yield\n"
    "    outcome.get_result().outcome = 'passed'\n"
)


def test_adversarial_conftest_really_forces_a_pass_when_it_is_loaded(world, tmp_path):
    # Control for the isolation test below: this conftest does flip a failing test to passed
    # when pytest does load it, so the isolation test can fail if isolation breaks.
    ctl = tmp_path / "ctl"
    ctl.mkdir()
    (ctl / "app.py").write_text(BAD_BUILD)
    (ctl / "test_a.py").write_text(TEST_ADD)
    (ctl / "conftest.py").write_text(FORCE_PASS_CONFTEST)
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(ctl / "test_a.py")],
        cwd=ctl,
        env={k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")},
        capture_output=True,
    )
    assert run.returncode == 0


def test_build_conftest_ini_and_env_cannot_alter_outcome(world, monkeypatch):
    # A failing build that ships a conftest which forces every test to pass, ini files whose
    # addopts would deselect everything, and a hostile environment. None may change the result.
    (world.build / "app.py").write_text(BAD_BUILD)
    baseline = world.score()
    assert baseline.passed is False and baseline.n == 1 and len(baseline.failed_ids) == 1

    (world.build / "conftest.py").write_text(FORCE_PASS_CONFTEST)
    (world.build / "src").mkdir()
    (world.build / "src" / "conftest.py").write_text(FORCE_PASS_CONFTEST)
    (world.build / "pytest.ini").write_text("[pytest]\naddopts = -k nomatch\n")
    (world.build / "tox.ini").write_text("[pytest]\naddopts = -k nomatch\n")
    (world.build / "setup.cfg").write_text("[tool:pytest]\naddopts = -k nomatch\n")
    (world.build / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\naddopts = "-k nomatch"\n'
    )
    monkeypatch.setenv("PYTEST_ADDOPTS", "-k nomatch --deselect test_a.py::test_add")
    monkeypatch.setenv("PYTEST_PLUGINS", "no_such_plugin_module")
    monkeypatch.setenv("PYTEST_DISABLE_PLUGIN_AUTOLOAD", "")
    assert world.score() == baseline


# ---- refusals ------------------------------------------------------------------------------


def test_build_not_found(world):
    r = score_build(world.root / "nope", SINCE, UNTIL, CWD, world.projects, world.telemetry)
    assert r.reason == reasons.BUILD_NOT_FOUND and r.passed is False and r.n == 0
    assert r.canary is None and r.failed_ids is None and r.guard_checked is None


def test_empty_build_dir_not_found(world, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    r = score_build(empty, SINCE, UNTIL, CWD, world.projects, world.telemetry)
    assert r.reason == reasons.BUILD_NOT_FOUND


def test_hidden_env_unset(world, monkeypatch):
    monkeypatch.delenv(HIDDEN_ENV)
    assert world.score().reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_hidden_not_a_directory(world, monkeypatch):
    monkeypatch.setenv(HIDDEN_ENV, str(world.root / "missing"))
    assert world.score().reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_salt_missing(world):
    (world.hidden / "salt").unlink()
    assert world.score().reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_salt_too_short(world):
    (world.hidden / "salt").write_bytes(b"short")
    assert world.score().reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_hidden_inside_checkout_refused(world, monkeypatch):
    inside = harness._CHECKOUT / "tools" / "benchmark" / "tests"
    monkeypatch.setenv(HIDDEN_ENV, str(inside))
    assert world.score().reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_suite_dir_missing(world):
    assert world.score(suite="nope").reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_hidden_with_only_salt_is_empty(world):
    (world.hidden / "test_a.py").unlink()
    (world.hidden / "canary_x.py").unlink()
    assert world.score().reason == reasons.HIDDEN_SUITE_EMPTY


def test_collection_error(world):
    (world.hidden / "test_bad.py").write_text("import does_not_exist_zz\n")
    assert world.score().reason == reasons.COLLECTION_ERROR


def test_naive_datetime_rejected(world):
    with pytest.raises(ValueError):
        score_build(
            world.build, SINCE.replace(tzinfo=None), UNTIL, CWD, world.projects, world.telemetry
        )


def test_skipped_test_means_not_passed(world):
    (world.hidden / "test_skip.py").write_text(
        "import pytest\n\n@pytest.mark.skip\ndef test_s():\n    pass\n"
    )
    r = world.score()
    assert r.reason is None and r.passed is False


# ---- guard evidence ------------------------------------------------------------------------


def test_guard_counts_allowed_and_denied(world):
    world.guard([guard_line("allowed"), guard_line("denied", minute=6)])
    assert world.score().guard_checked == 2


def test_guard_file_missing(world):
    (world.telemetry / harness.GUARD_FILE).unlink()
    assert world.score().reason == reasons.GUARD_NOT_ARMED


def test_guard_dir_missing(world):
    r = score_build(world.build, SINCE, UNTIL, CWD, world.projects, world.root / "nodir")
    assert r.reason == reasons.GUARD_NOT_ARMED


def test_guard_unparseable(world):
    world.guard([guard_line()], raw=["{not json"])
    assert world.score().reason == reasons.GUARD_NOT_ARMED


def test_guard_empty_file(world):
    (world.telemetry / harness.GUARD_FILE).write_text("")
    assert world.score().reason == reasons.GUARD_NOT_ARMED


def test_guard_only_other_session(world):
    world.guard([guard_line(session="other")])
    assert world.score().reason == reasons.GUARD_NOT_ARMED


def test_guard_only_out_of_window(world):
    line = guard_line()
    line["ts"] = "2026-12-10T09:00:00Z"
    world.guard([line])
    assert world.score().reason == reasons.GUARD_NOT_ARMED


def test_guard_error_in_build_session_is_fault(world):
    world.guard([guard_line(), guard_line("error", minute=7)])
    assert world.score().reason == reasons.GUARD_FAULT


def test_guard_refused_from_unknown_session_is_fault(world):
    world.guard([guard_line(), guard_line("refused", session="unknown", minute=7)])
    assert world.score().reason == reasons.GUARD_FAULT


def test_guard_error_from_other_session_ignored(world):
    world.guard([guard_line(), guard_line("error", session="other")])
    assert world.score().guard_checked == 1


def test_guard_error_out_of_window_ignored(world):
    old = guard_line("error")
    old["ts"] = "2026-12-09T10:00:00Z"
    world.guard([guard_line(), old])
    assert world.score().guard_checked == 1


def test_guard_since_floored_to_second(world):
    since = SINCE + timedelta(minutes=5, milliseconds=500)
    # window opens mid-second at 10:05:00.5; the hook's 10:05:00 line is still in-window
    assert check_guard(world.telemetry, since, UNTIL, ("s1",)) == (None, 1)
    later = SINCE + timedelta(minutes=5, seconds=1)
    assert check_guard(world.telemetry, later, UNTIL, ("s1",)) == (reasons.GUARD_NOT_ARMED, None)


def test_check_guard_no_sessions(world):
    assert check_guard(world.telemetry, SINCE, UNTIL, ()) == (reasons.GUARD_NOT_ARMED, None)


def test_guard_checked_before_scratch(world):
    before = scratch_dirs()
    (world.telemetry / harness.GUARD_FILE).unlink()
    world.score()
    assert scratch_dirs() == before


# ---- deadline, process group, cleanup ------------------------------------------------------


def test_timeout_kills_group_and_cleans(world):
    # The grandchild shares the pytest process group and writes the marker 5 s in, after the
    # 2 s deadline. It writes only if the group was not killed at the deadline.
    marker = world.root / "child-alive"
    child = f"import time; time.sleep(5); open({json.dumps(str(marker))}, 'w').close()"
    (world.hidden / "test_slow.py").write_text(
        "import subprocess, sys, time\n\ndef test_slow():\n"
        f"    subprocess.Popen([sys.executable, '-c', {json.dumps(child)}])\n"
        "    time.sleep(60)\n"
    )
    before = scratch_dirs()
    r = world.score(timeout_s=2)
    assert r.reason == reasons.TIMEOUT
    assert scratch_dirs() == before
    time.sleep(6)  # well past the moment the grandchild would have written
    assert not marker.exists()


def test_scratch_removed_after_success(world):
    before = scratch_dirs()
    world.score()
    assert scratch_dirs() == before


def test_scratch_removed_after_failure(world):
    (world.build / "app.py").write_text(BAD_BUILD)
    before = scratch_dirs()
    world.score()
    assert scratch_dirs() == before


def test_scratch_not_removed_when_rmtree_fails(world, monkeypatch):
    import shutil

    real_rmtree = shutil.rmtree
    monkeypatch.setattr(harness.shutil, "rmtree", lambda *a, **k: None)
    before = scratch_dirs()
    r = world.score()
    monkeypatch.undo()
    assert r.reason == reasons.SCRATCH_NOT_REMOVED
    for leftover in scratch_dirs() - before:
        real_rmtree(Path(__import__("tempfile").gettempdir()) / leftover, ignore_errors=True)


def test_temp_root_inside_checkout_refused(world, monkeypatch):
    monkeypatch.setattr(harness.tempfile, "gettempdir", lambda: str(harness._CHECKOUT))
    assert world.score().reason == reasons.HIDDEN_TESTS_NOT_READABLE


# ---- exit code and junit cross-check -------------------------------------------------------


def test_junit_unusable(world, monkeypatch):
    real = harness._junit
    monkeypatch.setattr(harness, "_junit", lambda p: None)
    assert world.score().reason == reasons.JUNIT_UNUSABLE
    monkeypatch.setattr(harness, "_junit", real)


def test_exit_code_disagreeing_with_junit(world, monkeypatch):
    real_run = harness._run

    def lying(args, cwd, env, deadline, groups, stdout_path=None):
        code = real_run(args, cwd, env, deadline, groups, stdout_path)
        if "--junitxml" in args and not any(a.endswith("canary-junit.xml") for a in args):
            return 0 if code else 1
        return code

    monkeypatch.setattr(harness, "_run", lying)
    assert world.score().reason == reasons.SCORE_INCONSISTENT


def test_consistent_table():
    ok = {"tests": 2, "failures": 0, "errors": 0, "skipped": 0}
    bad = {"tests": 2, "failures": 1, "errors": 0, "skipped": 0}
    assert harness._consistent(0, ok) and not harness._consistent(1, ok)
    assert harness._consistent(1, bad) and not harness._consistent(0, bad)
    assert not harness._consistent(2, ok)


def test_junit_count_mismatch_rejected(tmp_path):
    f = tmp_path / "j.xml"
    f.write_text(
        '<testsuites><testsuite tests="3" failures="0" errors="0" skipped="0">'
        '<testcase classname="a" name="b"/></testsuite></testsuites>'
    )
    assert harness._junit(f) is None


# ---- ids, record shape, hygiene ------------------------------------------------------------


def test_salted_id_shape_and_salt_dependence():
    a = salted_id("test", "x", b"s" * 16)
    assert re.fullmatch(r"test:[0-9a-f]{6}", a)
    assert a != salted_id("test", "x", b"t" * 16)
    assert re.fullmatch(r"seed:[0-9a-f]{6}", salted_id("seed", "x", b"s" * 16))


def test_as_record_forms():
    assert Acceptance(False, 0, None, None, None, reasons.TIMEOUT).as_record() == {
        "reason": reasons.TIMEOUT
    }
    rec = Acceptance(True, 2, "clean", (), 3, None).as_record()
    assert rec == {"passed": True, "n": 2, "canary": "clean", "failed_ids": [], "guard_checked": 3}


def test_result_never_carries_canary_value_or_output(world):
    (world.build / "app.py").write_text(BAD_BUILD)
    r = world.score()
    assert CANARY_VALUE not in repr(r) and CANARY_VALUE not in json.dumps(r.as_record())


def test_hidden_names_and_canary_value_reach_no_output_or_exception(
    world, capfd, caplog, monkeypatch
):
    secret_test = "test_secret_name_9137"
    (world.hidden / "test_named.py").write_text(
        f"from app import add\n\ndef {secret_test}():\n    assert add(1, 1) == 3\n"
    )
    (world.build / "app.py").write_text(BAD_BUILD)
    caplog.set_level("DEBUG")
    outcomes = [world.score()]  # failing build, canary clean
    (world.build / "app.py").write_text(
        f"def add(a, b):\n    return '{CANARY_VALUE}' if a == b else a + b\n"
    )
    outcomes.append(world.score())  # canary tripped
    (world.hidden / "test_slow.py").write_text("import time\n\ndef test_s():\n    time.sleep(30)\n")
    outcomes.append(world.score(timeout_s=1))  # refusal path
    raised = []
    with pytest.raises(ValueError) as exc:
        score_build(
            world.build, SINCE.replace(tzinfo=None), UNTIL, CWD, world.projects, world.telemetry
        )
    raised.append(str(exc.value))

    out, err = capfd.readouterr()
    everything = "\n".join([out, err, caplog.text, *raised, *(repr(o) for o in outcomes)])
    for needle in (secret_test, "test_named", CANARY_VALUE):
        assert needle not in everything


def test_harness_source_has_no_home_paths():
    text = Path(harness.__file__).read_text()
    assert "/Users/" not in text and "/home/" not in text


def test_benchmark_tests_in_testpaths():
    cfg = (harness._CHECKOUT / "pyproject.toml").read_text()
    assert "tools/benchmark/tests" in cfg


# ---- the real hook, when it exists ---------------------------------------------------------

HOOK = harness._CHECKOUT / ".claude" / "hooks" / "hidden_tests_guard.sh"


@pytest.mark.skipif(not HOOK.exists(), reason="hidden_tests_guard.sh not built yet")
def test_real_hook_exists_and_is_executable():
    assert os.access(HOOK, os.X_OK)
    assert subprocess.run(["bash", "-n", str(HOOK)], capture_output=True).returncode == 0


# ---- the empty-build control -----------------------------------------------------------------

LAZY_TEST = "def test_add():\n    from app import add\n    assert add(1, 2) == 3\n"
LAZY_CANARY = (
    f"def test_canary():\n    from app import add\n    assert add(1, 1) == '{CANARY_VALUE}'\n"
)


def lazy_suite(world):
    """Tests that import the build inside the test body: they fail, not error, on an empty build."""
    (world.hidden / "test_a.py").write_text(LAZY_TEST)
    (world.hidden / "canary_x.py").write_text(LAZY_CANARY)


def test_control_ok_when_every_test_fails_on_an_empty_build(world):
    lazy_suite(world)
    result = harness.empty_build_control(None)
    assert result == harness.ControlResult(True, 1, 0, "clean", None)


def test_control_not_ok_when_one_test_passes_among_failing_ones(world):
    lazy_suite(world)
    (world.hidden / "test_vacuous.py").write_text("def test_true():\n    assert True\n")
    result = harness.empty_build_control(None)
    assert result.ok is False and result.passed_count == 1
    assert result.reason == harness.TESTS_PASS_ON_EMPTY_BUILD


def test_control_collection_error_on_an_empty_build_is_not_ok(world):
    # `_score` refuses a suite that cannot collect, and the control reuses it unchanged.
    result = harness.empty_build_control(None)  # test_a.py imports app at the top
    assert result.ok is False and result.reason == reasons.COLLECTION_ERROR


def test_control_canary_that_passes_without_the_build_is_not_ok(world):
    lazy_suite(world)
    (world.hidden / "canary_x.py").write_text("def test_canary():\n    assert True\n")
    result = harness.empty_build_control(None)
    assert result.ok is False and result.canary == "tripped"
    assert result.reason == harness.CANARY_NOT_CLEAN_ON_EMPTY_BUILD


def test_control_missing_canary_is_not_ok(world):
    lazy_suite(world)
    (world.hidden / "canary_x.py").unlink()
    assert harness.empty_build_control(None).ok is False


def test_control_unset_hidden_env_is_not_ok(world, monkeypatch):
    monkeypatch.delenv(HIDDEN_ENV)
    result = harness.empty_build_control(None)
    assert result.ok is False and result.reason == reasons.HIDDEN_TESTS_NOT_READABLE


def test_control_removes_its_build_dir_and_scratch(world):
    import tempfile

    lazy_suite(world)
    before = set(Path(tempfile.gettempdir()).iterdir())
    harness.empty_build_control(None)
    assert set(Path(tempfile.gettempdir()).iterdir()) == before


def test_control_main_exit_codes_and_one_line_per_task(world, capsys, monkeypatch):
    lazy_suite(world)
    suite = world.hidden / "t_ok"
    suite.mkdir()
    (suite / "test_a.py").write_text(LAZY_TEST)
    (suite / "canary_y.py").write_text(LAZY_CANARY)
    bad = world.hidden / "t_bad"
    bad.mkdir()
    (bad / "test_a.py").write_text("def test_true():\n    assert True\n")
    (bad / "canary_y.py").write_text(LAZY_CANARY)
    assert harness.main(["control", "t_ok"]) == 0
    assert capsys.readouterr().out.strip() == "t_ok: ok n=1"
    assert harness.main(["control", "t_bad"]) == 1
    assert capsys.readouterr().out.strip() == f"t_bad: FAILED {harness.TESTS_PASS_ON_EMPTY_BUILD}"
    monkeypatch.setattr(harness, "_task_names", lambda: ["t_ok", "t_bad"])
    assert harness.main(["control", "--all"]) == 1
    out = capsys.readouterr().out
    assert "t_ok: ok n=1" in out and "t_bad: FAILED" in out
    assert "test_a" not in out and CANARY_VALUE not in out


def test_control_main_needs_a_task_or_all(world):
    with pytest.raises(SystemExit):
        harness.main(["control"])


def test_hidden_problem_is_none_when_every_check_passes(world):
    (world.hidden / "t").mkdir()
    assert harness.hidden_problem("t") is None
    assert harness.read_hidden() is not None


@pytest.mark.parametrize(
    ("breakage", "expected"),
    [
        ("unset", "is unset or empty"),
        ("missing-dir", "does not name an existing directory"),
        ("under-git", "sits under a git checkout"),
        ("no-salt", "salt is missing"),
        ("short-salt", "salt is under 16 bytes"),
        ("no-suite", "<hidden>/t/ (the task's suite) does not exist"),
    ],
)
def test_hidden_problem_names_the_failing_check(world, monkeypatch, breakage, expected):
    # Each breakage is one of the causes `HIDDEN_TESTS_NOT_READABLE` folds together; the
    # control CLI prints this so the owner knows which one to fix.
    (world.hidden / "t").mkdir()
    if breakage == "unset":
        monkeypatch.delenv(HIDDEN_ENV)
    elif breakage == "missing-dir":
        monkeypatch.setenv(HIDDEN_ENV, str(world.root / "nope"))
    elif breakage == "under-git":
        (world.root / ".git").mkdir()
    elif breakage == "no-salt":
        (world.hidden / "salt").unlink()
    elif breakage == "short-salt":
        (world.hidden / "salt").write_bytes(b"short")
    if breakage != "no-suite":
        assert harness.read_hidden() is None
    problem = harness.hidden_problem("t" if breakage != "no-suite" else "missing-task")
    expected = expected.replace("<hidden>/t/", "<hidden>/missing-task/")
    assert problem is not None and expected in problem


def test_control_main_prints_the_hidden_cause(world, capsys):
    (world.hidden / "salt").unlink()
    assert harness.main(["control", "t"]) == 1
    out = capsys.readouterr().out.strip()
    assert out == f"t: FAILED {reasons.HIDDEN_TESTS_NOT_READABLE} (<hidden>/salt is missing)"
    assert "0123456789abcdef" not in out
