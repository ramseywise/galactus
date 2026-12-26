"""Write one benchmark build record from a build's transcripts.

    uv run python -m tools.benchmark.record --build-id b1 --projects-dir <dir> \
        --cwd <repo root> --since <iso-utc> --until <iso-utc> --task <slug> --arm <arm> \
        --not-accepted

The command line writes only unaccepted records, and needs `--task <slug>` and
`--arm <pipeline|unaided-request|unaided-design>` (no default: a default arm would mislabel
an unaided run). The headline `human_turns_to_accept` is a
number only on the Python route: `write_record(..., accepted=True, acceptance=<score_build
result>)` with a scored acceptance that passed with a clean canary and a window that matched
records with a human turn. Every other case is a named reason in `not_applicable`.
`accepted_by` (schema /3) is `harness` for every run the harness scored, `operator-flag` for a
run the operator declared not accepted with no harness score (never accepted), and `none`
when no acceptance ran. Cost is integer micro-USD computed in code from per-model tokens.
No model is called.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

# `src` is on the path under pytest (pyproject `pythonpath`) but not for `python -m` from the
# repo root, so put it there before importing the price table: the table is not copied.
_SRC = Path(__file__).resolve().parents[2] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from prototyper import prices  # noqa: E402
from tools.benchmark import reasons  # noqa: E402
from tools.benchmark.seed import HIDDEN_ENV  # noqa: E402
from tools.benchmark.transcripts import WindowResult, parse_ts, read_window  # noqa: E402

SCHEMA = "benchmark-record/1"
# The schema the writer emits from phase 2 on: SCHEMA's keys plus `score_trust` and the
# optional `acceptance` and `seeded_defects`. SCHEMA records still validate.
SCHEMA_SCORED = "benchmark-record/2"
# Phase 3: SCHEMA_SCORED's keys plus `task`, `arm`, `isolation`, `unpriced_models` and
# `price_table_date`, two more metric names (cost, wall time) and `accepted_by` of
# operator-flag, harness or none. SCHEMA and SCHEMA_SCORED records still validate.
SCHEMA_PRICED = "benchmark-record/3"
# Phase 4: adds `kind`. A `build` record is SCHEMA_PRICED's keys plus `kind`; a `run_eval`
# record holds numbers read from a run's own output and no build field at all. The build
# writer still emits SCHEMA_PRICED; records without `kind` are read as `build`.
SCHEMA_KINDED = "benchmark-record/4"
# Phase 5: a build record is SCHEMA_PRICED's keys plus `harness_source` (the harness checkout's
# commit, dirty flag and dirty paths when the score was made). Readers know it from the reader
# commit on; the writer emits it from the writer commit on. SCHEMA_KINDED `build` records are
# not written by this writer, so BUILD_SCHEMAS leaves them out.
SCHEMA_SOURCED = "benchmark-record/5"
BUILD_SCHEMAS = (SCHEMA_PRICED, SCHEMA_SOURCED)
# A scored acceptance on a dirty harness tree: valid only on SCHEMA_SOURCED, never accepted.
ACCEPTED_BY_UNTRUSTED = "untrusted"
SCORE_TRUST_UNTRUSTED = "untrusted-source"
KIND_BUILD = "build"
KIND_RUN_EVAL = "run_eval"
SOURCE_LIVE = "live"
SOURCE_SCRIPTED = "scripted"
# Arm names, one tuple; the ledger's build module imports it. Anything else is refused.
ARMS = ("pipeline", "unaided-request", "unaided-design")
# The isolation level of every scored build: the guard detects a read of the hidden
# directory, it does not prevent one. A fixed value, not an arm name.
ISOLATION = "tripwire-only"
ACCEPTED_BY_VALUES = frozenset({"operator-flag", "harness", "none", ACCEPTED_BY_UNTRUSTED})
COST = "cost_micro_usd"
WALL = "wall_seconds"
# How the score in `acceptance` was produced. Scoring ran in-process with a builder trusted
# not to forge its junit file; reading of the hidden suite is not excluded; the canary
# detects copying only; `guard_checked` records that the tripwire fired and nothing more.
# Both arms carry the same value: the `tripwire-only` label is phase 3's field, not this one.
SCORE_TRUST_HONEST = "honest-builder"
# No scored `acceptance` (absent, or reason-only): nothing was scored.
SCORE_TRUST_NONE = "not-scored"
SCORE_TRUST_VALUES = frozenset({SCORE_TRUST_HONEST, SCORE_TRUST_NONE, SCORE_TRUST_UNTRUSTED})
# The harness checkout (the repo the scorer runs from) and the paths whose edits make a score
# untrusted. `:(top,glob)` makes the pathspec cwd-independent and keeps `*.py` from crossing
# `/`, so `tools/benchmark/tests/` and `records/` stay out. `loop.jsonl` and `gaps.json` are
# written during a campaign and are excluded on purpose.
_CHECKOUT = Path(__file__).resolve().parents[2]
SOURCE_PATHSPECS = (
    ":(top,glob)tools/benchmark/*.py",
    ":(top,glob)tools/benchmark/tasks/**",
    ":(top).claude/hooks/hidden_tests_guard.sh",
    ":(top)uv.lock",
    ":(top)pyproject.toml",
)
GIT_UNREADABLE = "<git unreadable>"
HEAD_MOVED = "HEAD"
_SOURCE_SENTINELS = frozenset({GIT_UNREADABLE, HEAD_MOVED})
_COMMIT = re.compile(r"^[0-9a-f]{40}$|^unknown$")
_SOURCE_KEYS = frozenset({"commit", "dirty", "dirty_paths"})
CANARY_VALUES = frozenset({"clean", "tripped", "not_run"})
HEADLINE = "human_turns_to_accept"
ACCEPTED_BY = "operator-flag"
METRIC_NAMES = (
    HEADLINE,
    "calls",
    "input_tokens",
    "output_tokens",
    "cache_creation_tokens",
    "cache_read_tokens",
)
METRIC_NAMES_PRICED = (*METRIC_NAMES, COST, WALL)
_TASK_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
DEFAULT_OUT_DIR = Path(__file__).resolve().parent / "records"

_TOP_KEYS = frozenset(
    {
        "schema",
        "build_id",
        "since",
        "until",
        "window",
        "accepted",
        "accepted_by",
        "headline_metric",
        "metrics",
        "not_applicable",
    }
)
_SCORED_REQUIRED = _TOP_KEYS | {"score_trust"}
_PRICED_EXTRA = frozenset({"task", "arm", "isolation", "unpriced_models", "price_table_date"})
_PRICED_REQUIRED = _SCORED_REQUIRED | _PRICED_EXTRA
_SOURCED_EXTRA = frozenset({"kind", "harness_source"})
_RUN_EVAL_KEYS = frozenset(
    {
        "schema",
        "kind",
        "build_id",
        "run",
        "source",
        "source_file",
        "source_mtime",
        "headline_metric",
        "metric_names",
        "metrics",
        "not_applicable",
    }
)
_RUN_NAME = re.compile(r"^(ai|ml)/[^/\\._][^/\\]*$")
_METRIC_NAME = re.compile(r"^[a-z][a-z0-9_]*$")
_WINDOW_VOID_REASONS = frozenset(
    {
        reasons.FILE_UNREADABLE,
        reasons.LINES_SKIPPED,
        reasons.CWD_MISSING,
        reasons.NO_MATCHING_RECORDS,
    }
)
_COST_PRICE_REASONS = frozenset({reasons.UNPRICED_MODEL, reasons.CACHE_RATE_MISSING})
_SCORED_OPTIONAL = frozenset({"acceptance", "seeded_defects"})
_ACCEPTANCE_KEYS = frozenset({"passed", "n", "canary", "failed_ids", "guard_checked"})
_SEEDED_KEYS = frozenset({"caught", "n", "by_dimension", "unmatched", "missed_ids"})
_TEST_ID = re.compile(r"^test:[0-9a-f]{6}$")
_SEED_ID = re.compile(r"^seed:[0-9a-f]{6}$")
_MIN_BASENAME_SCAN = 8
_WINDOW_KEYS = frozenset(
    {
        "first_timestamp",
        "last_timestamp",
        "sessions",
        "cwd_count",
        "lines_skipped",
        "files_unreadable",
        "records_without_cwd",
        "tool_results_unresolved",
    }
)


def validate_record(record: dict[str, Any]) -> None:
    """Raise ValueError unless `record` has the fixed shape. The one place the schema lives."""
    if not isinstance(record, dict):
        raise ValueError("record is not an object")
    schema = record.get("schema")
    if schema == SCHEMA:
        if set(record) != _TOP_KEYS:
            raise ValueError(
                f"record keys differ from the schema: {sorted(set(record) ^ _TOP_KEYS)}"
            )
    elif schema == SCHEMA_SCORED:
        keys = set(record)
        missing = _SCORED_REQUIRED - keys
        unknown = keys - _SCORED_REQUIRED - _SCORED_OPTIONAL
        if missing or unknown:
            raise ValueError(f"record keys differ from the schema: {sorted(missing | unknown)}")
    elif schema == SCHEMA_PRICED:
        keys = set(record)
        missing = _PRICED_REQUIRED - keys
        unknown = keys - _PRICED_REQUIRED - _SCORED_OPTIONAL
        if missing or unknown:
            raise ValueError(f"record keys differ from the schema: {sorted(missing | unknown)}")
    elif schema == SCHEMA_SOURCED:
        keys = set(record)
        required = _PRICED_REQUIRED | _SOURCED_EXTRA
        missing = required - keys
        unknown = keys - required - _SCORED_OPTIONAL
        if missing or unknown:
            raise ValueError(f"record keys differ from the schema: {sorted(missing | unknown)}")
        if record["kind"] != KIND_BUILD:
            raise ValueError("kind must be build")
        _validate_harness_source(record["harness_source"])
    elif schema == SCHEMA_KINDED:
        if record.get("kind") == KIND_RUN_EVAL:
            _validate_run_eval(record)
            return
        if record.get("kind") != KIND_BUILD:
            raise ValueError("kind must be build or run_eval")
        keys = set(record) - {"kind"}
        missing = _PRICED_REQUIRED - keys
        unknown = keys - _PRICED_REQUIRED - _SCORED_OPTIONAL
        if missing or unknown:
            raise ValueError(f"record keys differ from the schema: {sorted(missing | unknown)}")
    else:
        raise ValueError("unknown schema")
    priced = schema in (SCHEMA_PRICED, SCHEMA_KINDED, SCHEMA_SOURCED)
    names = METRIC_NAMES_PRICED if priced else METRIC_NAMES
    if not isinstance(record["build_id"], str) or not record["build_id"]:
        raise ValueError("build_id must be a non-empty string")
    for key in ("since", "until"):
        if not isinstance(record[key], str):
            raise ValueError(f"{key} must be a string")
    window = record["window"]
    if not isinstance(window, dict) or set(window) != _WINDOW_KEYS:
        raise ValueError("window keys differ from the schema")
    if not isinstance(record["accepted"], bool):
        raise ValueError("accepted must be a bool")
    if priced:
        allowed = (
            ACCEPTED_BY_VALUES
            if schema == SCHEMA_SOURCED
            else ACCEPTED_BY_VALUES - {ACCEPTED_BY_UNTRUSTED}
        )
        if record["accepted_by"] not in allowed:
            raise ValueError("accepted_by must be operator-flag, harness or none")
    elif record["accepted_by"] != ACCEPTED_BY:
        raise ValueError("accepted_by must be the operator flag")
    if record["headline_metric"] != HEADLINE:
        raise ValueError("headline_metric must be the headline")
    _validate_metric_maps(record["metrics"], record["not_applicable"], names)
    if priced:
        _validate_priced(record)
    if priced or schema == SCHEMA_SCORED:
        _validate_scored(record)


def _validate_metric_maps(metrics: Any, not_applicable: Any, names: Sequence[str]) -> None:
    """Each of `names` is in exactly one map: a non-negative integer, or a named reason."""
    if not isinstance(metrics, dict) or not isinstance(not_applicable, dict):
        raise ValueError("metrics and not_applicable must be objects")
    for name, value in metrics.items():
        if name not in names:
            raise ValueError(f"unknown metric {name!r}")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"metric {name!r} must be a non-negative integer")
    for name, reason in not_applicable.items():
        if name not in names:
            raise ValueError(f"unknown not_applicable name {name!r}")
        if not isinstance(reason, str) or reason not in reasons.ALL_REASONS:
            raise ValueError(f"not_applicable {name!r} is not a reason constant")
    for name in names:
        count = (name in metrics) + (name in not_applicable)
        if count != 1:
            raise ValueError(f"{name!r} must be in exactly one of metrics or not_applicable")


def _validate_run_eval(record: dict[str, Any]) -> None:
    """A /4 `run_eval` record: a run's own live numbers, with a headline that was measured."""
    if set(record) != _RUN_EVAL_KEYS:
        raise ValueError(
            f"run_eval keys differ from the schema: {sorted(set(record) ^ _RUN_EVAL_KEYS)}"
        )
    validate_build_id(record["build_id"])
    run = record["run"]
    if not isinstance(run, str) or not _RUN_NAME.fullmatch(run):
        raise ValueError("run must be ai/<directory> or ml/<directory>")
    if record["source"] == SOURCE_SCRIPTED:
        raise ValueError("source is scripted: scripted output is not an eval")
    if record["source"] != SOURCE_LIVE:
        raise ValueError("source must be live or scripted")
    source_file = record["source_file"]
    if (
        not isinstance(source_file, str)
        or not source_file
        or source_file.startswith(("/", "~"))
        or "\\" in source_file
        or ".." in source_file.split("/")
    ):
        raise ValueError("source_file must be a relative path without '..'")
    stamp = record["source_mtime"]
    try:
        offset = datetime.fromisoformat(stamp).utcoffset() if isinstance(stamp, str) else None
    except ValueError:
        offset = None
    if offset != timedelta(0):
        raise ValueError("source_mtime must be an ISO timestamp in UTC")
    names = record["metric_names"]
    if (
        not isinstance(names, list)
        or not names
        or not all(isinstance(n, str) and _METRIC_NAME.fullmatch(n) for n in names)
        or len(set(names)) != len(names)
    ):
        raise ValueError("metric_names must be a list of distinct lower_snake_case names")
    headline = record["headline_metric"]
    if headline not in names:
        raise ValueError("headline_metric must be one of metric_names")
    _validate_metric_maps(record["metrics"], record["not_applicable"], names)
    if headline in record["not_applicable"]:
        raise ValueError("headline_metric is in not_applicable: the run belongs in gaps.json")
    scan_free_text(record["build_id"], run, source_file)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _scoring_reason(value: Any) -> bool:
    return isinstance(value, str) and value in reasons.SCORING_REASONS


def _validate_acceptance(acceptance: Any) -> bool:
    """Raise unless `acceptance` is well formed. True when it carries a score."""
    if not isinstance(acceptance, dict):
        raise ValueError("acceptance must be an object")
    if "reason" in acceptance:
        if set(acceptance) != {"reason"} or not _scoring_reason(acceptance["reason"]):
            raise ValueError("a reason-only acceptance holds one reason constant and nothing else")
        return False
    extra = set(acceptance) - _ACCEPTANCE_KEYS - {"leak_response"}
    if extra or not set(acceptance) >= _ACCEPTANCE_KEYS:
        raise ValueError("acceptance keys differ from the schema")
    if not isinstance(acceptance["passed"], bool):
        raise ValueError("acceptance passed must be a bool")
    if not _is_int(acceptance["n"]) or acceptance["n"] < 0:
        raise ValueError("acceptance n must be a non-negative integer")
    if acceptance["n"] == 0:
        raise ValueError("acceptance n is 0 with no reason")
    if acceptance["canary"] not in CANARY_VALUES:
        raise ValueError("acceptance canary must be clean, tripped or not_run")
    ids = acceptance["failed_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) and _TEST_ID.match(i) for i in ids):
        raise ValueError("acceptance failed_ids must be salted ids (test:<6 hex>)")
    if acceptance["passed"] and ids:
        raise ValueError("acceptance passed is true but failed_ids is not empty")
    if not _is_int(acceptance["guard_checked"]) or acceptance["guard_checked"] < 1:
        raise ValueError("acceptance guard_checked must be an integer of at least 1")
    leak = acceptance.get("leak_response")
    if "leak_response" in acceptance and (not isinstance(leak, str) or not leak.strip()):
        raise ValueError("leak_response must be a non-empty string")
    if acceptance["canary"] == "tripped" and "leak_response" not in acceptance:
        raise ValueError("a tripped canary needs a leak_response")
    return True


def _validate_seeded(seeded: Any) -> None:
    if not isinstance(seeded, dict):
        raise ValueError("seeded_defects must be an object")
    if "reason" in seeded:
        if set(seeded) != {"reason"} or not _scoring_reason(seeded["reason"]):
            raise ValueError("a reason-only seeded_defects holds one reason constant and nothing")
        return
    if set(seeded) != _SEEDED_KEYS:
        raise ValueError("seeded_defects keys differ from the schema")
    caught, n = seeded["caught"], seeded["n"]
    if not _is_int(n) or n < 0:
        raise ValueError("seeded_defects n must be a non-negative integer")
    if n == 0:
        raise ValueError("seeded_defects n is 0 with no reason")
    if not _is_int(caught) or not 0 <= caught <= n:
        raise ValueError("seeded_defects caught must be an integer from 0 to n")
    for name in ("by_dimension", "unmatched"):
        if not isinstance(seeded[name], dict):
            raise ValueError(f"seeded_defects {name} must be an object")
    ids = seeded["missed_ids"]
    if not isinstance(ids, list) or not all(isinstance(i, str) and _SEED_ID.match(i) for i in ids):
        raise ValueError("seeded_defects missed_ids must be salted ids (seed:<6 hex>)")


def _validate_harness_source(source: Any) -> None:
    """A /5 `harness_source`: the checkout's commit, a dirty flag, and the dirty paths."""
    if not isinstance(source, dict) or set(source) != _SOURCE_KEYS:
        raise ValueError("harness_source keys differ from the schema")
    commit, dirty, paths = source["commit"], source["dirty"], source["dirty_paths"]
    if not isinstance(commit, str) or not _COMMIT.fullmatch(commit):
        raise ValueError("harness_source commit must be 40 hex characters or unknown")
    if not isinstance(dirty, bool):
        raise ValueError("harness_source dirty must be a bool")
    if not isinstance(paths, list) or not all(isinstance(p, str) and p for p in paths):
        raise ValueError("harness_source dirty_paths must be a list of paths")
    if bool(paths) != dirty:
        raise ValueError("harness_source dirty_paths is non-empty if and only if dirty")
    for path in paths:
        if path in _SOURCE_SENTINELS:
            continue
        if path.startswith(("/", "~")) or "\\" in path or ".." in path.split("/"):
            raise ValueError("harness_source dirty_paths must be relative paths without '..'")
    scan_free_text(commit, *paths)


def _validate_scored(record: dict[str, Any]) -> None:
    sourced = record.get("schema") == SCHEMA_SOURCED
    dirty = sourced and record["harness_source"]["dirty"] is True
    trust = record["score_trust"]
    allowed = SCORE_TRUST_VALUES if sourced else SCORE_TRUST_VALUES - {SCORE_TRUST_UNTRUSTED}
    if trust not in allowed:
        raise ValueError("score_trust must be honest-builder or not-scored")
    scored = False
    acceptance: dict[str, Any] | None = None
    if "acceptance" in record:
        scored = _validate_acceptance(record["acceptance"])
        acceptance = record["acceptance"]
    if "seeded_defects" in record:
        _validate_seeded(record["seeded_defects"])
    untrusted = trust == SCORE_TRUST_UNTRUSTED or record["accepted_by"] == ACCEPTED_BY_UNTRUSTED
    if scored and dirty:
        if trust != SCORE_TRUST_UNTRUSTED or record["accepted_by"] != ACCEPTED_BY_UNTRUSTED:
            raise ValueError(
                "a scored acceptance on a dirty harness tree carries score_trust "
                "untrusted-source and accepted_by untrusted"
            )
        if record["accepted"]:
            raise ValueError("a scored acceptance on a dirty harness tree is never accepted")
    elif untrusted:
        raise ValueError(
            "untrusted needs a scored acceptance and a dirty harness_source, and both values"
        )
    elif scored and trust != SCORE_TRUST_HONEST:
        raise ValueError("a scored acceptance carries score_trust honest-builder")
    if not scored and trust != SCORE_TRUST_NONE:
        raise ValueError("honest-builder needs a scored acceptance")
    if record["accepted"] and not (
        scored
        and acceptance is not None
        and acceptance["passed"] is True
        and acceptance["n"] >= 1
        and acceptance["canary"] == "clean"
    ):
        raise ValueError("accepted needs a scored acceptance that passed with a clean canary")
    unpriced = record.get("unpriced_models")
    scan_free_text(
        record.get("build_id"),
        (acceptance or {}).get("leak_response"),
        record.get("task"),
        *(unpriced if isinstance(unpriced, list) else []),
    )


def validate_task(task: Any) -> None:
    if not isinstance(task, str) or not _TASK_SLUG.match(task) or ".." in task:
        raise ValueError("task must be a slug of letters, digits, '.', '_' and '-' only")


def _validate_priced(record: dict[str, Any]) -> None:
    """The rules from /3 on: labels, the accepted_by contract and the cost pairing."""
    validate_task(record["task"])
    if record["arm"] not in ARMS:
        raise ValueError(f"arm must be one of {list(ARMS)}")
    if record["isolation"] != ISOLATION:
        raise ValueError(f"isolation must be {ISOLATION!r}")
    stamp = record["price_table_date"]
    if not isinstance(stamp, str):
        raise ValueError("price_table_date must be a date string")
    try:
        date.fromisoformat(stamp)
    except ValueError:
        raise ValueError("price_table_date must be an ISO date") from None
    unpriced = record["unpriced_models"]
    if not isinstance(unpriced, list) or not all(
        isinstance(m, str) and m and "/" not in m and "\\" not in m for m in unpriced
    ):
        raise ValueError("unpriced_models must be a list of model ids without a path separator")
    metrics, not_applicable = record["metrics"], record["not_applicable"]
    if unpriced and COST in metrics:
        raise ValueError("a cost is present although unpriced_models is not empty")
    if unpriced and not_applicable.get(COST) not in _COST_PRICE_REASONS:
        raise ValueError("unpriced_models needs UNPRICED_MODEL or CACHE_RATE_MISSING as the cost")
    if not unpriced and not_applicable.get(COST) in _COST_PRICE_REASONS:
        raise ValueError("a cost price reason needs a non-empty unpriced_models")
    by = record["accepted_by"]
    if by == "operator-flag":
        if record["accepted"] or "acceptance" in record:
            raise ValueError("operator-flag is never accepted and carries no acceptance")
    elif by == "none":
        if record["accepted"] or "acceptance" in record:
            raise ValueError("accepted_by none carries no acceptance and is not accepted")
        if HEADLINE not in not_applicable:
            raise ValueError("accepted_by none needs the headline in not_applicable")
    elif "acceptance" not in record:
        raise ValueError(f"accepted_by {by} needs an acceptance")
    if record["accepted"] and by != "harness":
        raise ValueError("accepted needs accepted_by harness")


def scan_free_text(*values: Any) -> None:
    """Raise if a free-text value holds a home path or the hidden directory's name."""
    needles = ["/Users/", "/home/"]
    home = str(Path.home())
    if len(home) > 1:
        needles.append(home)
    hidden = os.environ.get(HIDDEN_ENV)
    if hidden:
        base = Path(hidden).name
        if len(base) < _MIN_BASENAME_SCAN:
            raise ValueError("the hidden directory's name is too short to scan for; rename it")
        needles.append(base)
    for value in values:
        if isinstance(value, str) and any(needle in value for needle in needles):
            raise ValueError("free text holds a home path or the hidden directory's name")


def validate_build_id(build_id: str) -> None:
    if (
        not isinstance(build_id, str)
        or not build_id
        or "/" in build_id
        or "\\" in build_id
        or os.sep in build_id
        or ".." in build_id
        or build_id.startswith(".")
    ):
        raise ValueError(
            "build id must be non-empty, without a path separator, '..' or a leading dot"
        )


def _cost_fields(result: WindowResult) -> tuple[int | str, list[str]]:
    """The cost as an int or a reason, plus the sorted ids of models that could not be priced.

    Never a partial sum: one unpriceable model makes the whole cost a reason.
    """
    by_model = result.tokens_by_model
    if isinstance(by_model, str):
        return by_model, []
    if not by_model:
        return reasons.NO_ASSISTANT_RECORD_IN_WINDOW, []
    failed: dict[str, bool] = {}  # model id -> True when it has no price row at all
    total = 0
    for model, tokens in by_model.items():
        try:
            total += prices.cost_micro_usd(model, tokens)
        except prices.CacheRateMissing:
            failed[model] = False
        except prices.UnpricedModel:
            failed[model] = True
    if failed:
        reason = reasons.UNPRICED_MODEL if any(failed.values()) else reasons.CACHE_RATE_MISSING
        return reason, sorted(failed)
    return total, []


def _unknown_source() -> dict[str, Any]:
    """Git could not be read: never trusted, and the record still validates."""
    return {"commit": "unknown", "dirty": True, "dirty_paths": [GIT_UNREADABLE]}


def checkout_source(checkout: str | Path = _CHECKOUT) -> dict[str, Any]:
    """The harness checkout's commit and whether any scoring-relevant path is modified.

    Independent of the cwd (`git -C` and `:(top)` pathspecs). If git cannot be read the answer
    is dirty and unknown, never clean.
    """
    base = ["git", "-C", str(checkout)]
    try:
        head = subprocess.run(
            [*base, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=30
        )
        status = subprocess.run(
            [
                *base,
                "status",
                "--porcelain",
                "-z",
                "--untracked-files=all",
                "--",
                *SOURCE_PATHSPECS,
            ],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return _unknown_source()
    commit = head.stdout.strip()
    if head.returncode != 0 or status.returncode != 0 or not re.fullmatch(r"[0-9a-f]{40}", commit):
        return _unknown_source()
    paths: set[str] = set()
    entries = iter(status.stdout.split("\0"))  # unstripped: a fixed-column slice stays right
    for entry in entries:
        if len(entry) < 4:
            continue
        paths.add(entry[3:])
        if entry[0] in "RC" or entry[1] in "RC":
            original = next(entries, "")  # a rename or copy is followed by its source path
            if original:
                paths.add(original)
    return {"commit": commit, "dirty": bool(paths), "dirty_paths": sorted(paths)}


def combine_sources(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """One source for a score made between two captures: dirty if either is, or HEAD moved."""
    paths = sorted(set(before["dirty_paths"]) | set(after["dirty_paths"]))
    moved = before["commit"] != after["commit"]
    if not paths and moved:
        paths = [HEAD_MOVED]
    return {"commit": before["commit"], "dirty": bool(paths), "dirty_paths": paths}


def _wall_seconds(result: WindowResult) -> int | str:
    """Whole seconds from the first to the last matched record, or a reason.

    A reader reason that voids the whole window (unreadable file, skipped line, missing cwd,
    no matched record) voids this too, as it does every other window-derived metric.
    """
    if result.calls in _WINDOW_VOID_REASONS:
        return str(result.calls)
    first, last = parse_ts(result.first_timestamp), parse_ts(result.last_timestamp)
    if first is None or last is None:
        return reasons.NO_MATCHING_RECORDS
    return int((last - first).total_seconds())


def build_record(
    build_id: str,
    result: WindowResult,
    since: datetime,
    until: datetime,
    accepted: bool,
    acceptance: dict[str, Any] | None = None,
    seeded_defects: dict[str, Any] | None = None,
    *,
    task: str,
    arm: str,
    accepted_by: str | None = None,
    wall_seconds: int | None = None,
    harness_source: Mapping[str, Any],
) -> dict[str, Any]:
    if accepted_by is None:
        accepted_by = "harness" if acceptance is not None else "none"
    scored = isinstance(acceptance, dict) and "reason" not in acceptance
    # A scored acceptance on a dirty harness tree cannot be accepted: the score is about
    # source that is not any commit.
    untrusted = bool(harness_source["dirty"]) and scored
    if untrusted:
        accepted, accepted_by = False, ACCEPTED_BY_UNTRUSTED
    cost, unpriced_models = _cost_fields(result)
    # A reader reason that voids the window voids wall too; a caller value counts only on a
    # valid window.
    window_wall = _wall_seconds(result)
    if isinstance(window_wall, int) and wall_seconds is not None:
        window_wall = wall_seconds
    values: dict[str, Any] = {
        HEADLINE: result.human_turns,
        "calls": result.calls,
        "input_tokens": result.input_tokens,
        "output_tokens": result.output_tokens,
        "cache_creation_tokens": result.cache_creation_tokens,
        "cache_read_tokens": result.cache_read_tokens,
        COST: cost,
        WALL: window_wall,
    }
    # Headline precedence: a reader reason is never replaced; then a harness reason from a
    # reason-only acceptance; then the acceptance-not-run or not-accepted reason.
    if not accepted and not isinstance(values[HEADLINE], str):
        if isinstance(acceptance, dict) and "reason" in acceptance:
            values[HEADLINE] = acceptance["reason"]
        elif accepted_by == "none":
            values[HEADLINE] = reasons.ACCEPTANCE_NOT_RUN
        else:
            values[HEADLINE] = reasons.NOT_ACCEPTED
    metrics: dict[str, int] = {}
    not_applicable: dict[str, str] = {}
    for name in METRIC_NAMES_PRICED:
        value = values[name]
        if isinstance(value, str):
            not_applicable[name] = value
        else:
            metrics[name] = value
    trust = (
        SCORE_TRUST_UNTRUSTED if untrusted else SCORE_TRUST_HONEST if scored else SCORE_TRUST_NONE
    )
    record: dict[str, Any] = {
        "schema": SCHEMA_SOURCED,
        "kind": KIND_BUILD,
        "harness_source": {
            "commit": harness_source["commit"],
            "dirty": harness_source["dirty"],
            "dirty_paths": list(harness_source["dirty_paths"]),
        },
        "build_id": build_id,
        "since": since.astimezone(UTC).isoformat(),
        "until": until.astimezone(UTC).isoformat(),
        "window": {
            "first_timestamp": result.first_timestamp,
            "last_timestamp": result.last_timestamp,
            "sessions": result.sessions,
            "cwd_count": result.cwd_count,
            "lines_skipped": result.lines_skipped,
            "files_unreadable": result.files_unreadable,
            "records_without_cwd": result.records_without_cwd,
            "tool_results_unresolved": result.tool_results_unresolved,
        },
        "accepted": accepted,
        "accepted_by": accepted_by,
        "headline_metric": HEADLINE,
        "metrics": metrics,
        "not_applicable": not_applicable,
        "score_trust": trust,
        "task": task,
        "arm": arm,
        "isolation": ISOLATION,
        "unpriced_models": unpriced_models,
        "price_table_date": prices.SOURCE_DATE,
    }
    if acceptance is not None:
        record["acceptance"] = acceptance
    if seeded_defects is not None:
        record["seeded_defects"] = seeded_defects
    return record


def write_record(
    build_id: str,
    projects_dir: str | Path,
    cwd: str,
    since: datetime,
    until: datetime,
    accepted: bool,
    out_dir: str | Path = DEFAULT_OUT_DIR,
    acceptance: dict[str, Any] | None = None,
    seeded_defects: dict[str, Any] | None = None,
    *,
    task: str,
    arm: str,
    accepted_by: str | None = None,
    wall_seconds: int | None = None,
    harness_source: Mapping[str, Any] | None = None,
) -> Path:
    """Read the window, validate, and write `<out_dir>/<build_id>.json` atomically.

    `accepted=True` is written only with a scored `acceptance` that passed with a clean
    canary and `accepted_by` harness; `validate_record` refuses it otherwise, before anything
    is written. `accepted_by` defaults to `harness` when an acceptance is given and `none`
    when not; the command line passes `operator-flag`. `task` and `arm` have no default.
    `wall_seconds` defaults to the span of the window's matched records. `harness_source`
    defaults to `checkout_source()`; a dirty one makes a scored acceptance untrusted.
    """
    validate_build_id(build_id)
    validate_task(task)
    leak = acceptance.get("leak_response") if isinstance(acceptance, dict) else None
    scan_free_text(build_id, leak, task)
    result = read_window(projects_dir, since, until, cwd)
    record = build_record(
        build_id,
        result,
        since,
        until,
        accepted,
        acceptance,
        seeded_defects,
        task=task,
        arm=arm,
        accepted_by=accepted_by,
        wall_seconds=wall_seconds,
        harness_source=checkout_source() if harness_source is None else harness_source,
    )
    scan_free_text(*record["unpriced_models"])
    validate_record(record)
    return _write_new(Path(out_dir), build_id, record)


def _write_new(out: Path, build_id: str, record: dict[str, Any]) -> Path:
    """Write `<out>/<build_id>.json` atomically; an existing record is never overwritten."""
    final = out / f"{build_id}.json"
    if final.exists():
        raise ValueError("a record for this build id already exists; move it away to redo")
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / f"{build_id}.json.tmp"
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, final)
    return final


def write_run_eval_record(
    build_id: str,
    *,
    run: str,
    source: str,
    source_file: str,
    source_mtime: datetime,
    headline_metric: str,
    metric_names: Sequence[str],
    metrics: Mapping[str, int],
    not_applicable: Mapping[str, str],
    out_dir: Path | str = DEFAULT_OUT_DIR,
) -> Path:
    """Validate and write one `run_eval` record: numbers read from a run's existing output.

    Nothing is written when the record is refused: scripted output, a headline that was not
    measured, or a value that is not a non-negative integer.
    """
    if source_mtime.tzinfo is None:
        raise ValueError("source_mtime must carry a UTC offset")
    record: dict[str, Any] = {
        "schema": SCHEMA_KINDED,
        "kind": KIND_RUN_EVAL,
        "build_id": build_id,
        "run": run,
        "source": source,
        "source_file": source_file,
        "source_mtime": source_mtime.astimezone(UTC).isoformat(),
        "headline_metric": headline_metric,
        "metric_names": list(metric_names),
        "metrics": dict(metrics),
        "not_applicable": dict(not_applicable),
    }
    validate_record(record)
    return _write_new(Path(out_dir), build_id, record)


def _utc_arg(text: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an ISO timestamp: {text!r}") from exc
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("timestamp must carry a UTC offset (for example Z)")
    return parsed.astimezone(UTC)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m tools.benchmark.record",
        description="Write one benchmark record from a build's transcripts.",
    )
    parser.add_argument("--build-id", required=True)
    parser.add_argument("--projects-dir", required=True)
    parser.add_argument("--cwd", required=True, help="the build's repository root")
    parser.add_argument("--since", required=True, type=_utc_arg)
    parser.add_argument("--until", required=True, type=_utc_arg)
    parser.add_argument("--task", required=True, help="the task slug the build belongs to")
    parser.add_argument("--arm", required=True, choices=ARMS, help="no default: label it")
    parser.add_argument("--out-dir", default=str(DEFAULT_OUT_DIR))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--not-accepted",
        dest="accepted",
        action="store_false",
        help="required; an accepted record is written only through write_record() in Python",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        cwd_path = Path(args.cwd)
        if not args.cwd or not cwd_path.is_dir() or not (cwd_path / ".git").exists():
            raise ValueError("--cwd must be an existing directory that directly contains .git")
        path = write_record(
            build_id=args.build_id,
            projects_dir=args.projects_dir,
            cwd=args.cwd,
            since=args.since,
            until=args.until,
            accepted=args.accepted,
            out_dir=args.out_dir,
            task=args.task,
            arm=args.arm,
            accepted_by="operator-flag",
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {path.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
