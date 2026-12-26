"""Run eval cases through the pipeline and grade each on outcome, abstain reason and node order."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from deep_research import paths, pipeline

CASES_FILE = Path(__file__).resolve().parents[2] / "evals" / "cases.json"

NODE_ORDER = ["plan", "search", "read", "cite", "verify"]


def load_cases(file: Path = CASES_FILE) -> dict[str, Any]:
    return json.loads(file.read_text(encoding="utf-8"))


def _corpus_for(case: dict[str, Any], tmp: Path) -> Path | None:
    ids = case.get("docs")
    if not ids:
        return None
    for doc_id in ids:
        shutil.copy(paths.CORPUS_DIR / f"{doc_id}.json", tmp / f"{doc_id}.json")
    return tmp


def run_case(case: dict[str, Any]) -> dict[str, Any]:
    """Run one case and return a flat result: the facts the expectations are checked against."""
    with tempfile.TemporaryDirectory() as tmp:
        kwargs = {
            key: case[key]
            for key in (
                "question",
                "model",
                "max_usd",
                "max_steps",
                "k",
                "max_docs",
                "fault",
                "plan",
            )
            if key in case
        }
        if "search_usd_per_call" in case:
            kwargs["search_usd_per_call"] = case["search_usd_per_call"]
        try:
            state, scripted, budget = pipeline.run(
                cite=case.get("cite", ()), corpus_dir=_corpus_for(case, Path(tmp)), **kwargs
            )
        except Exception as exc:  # noqa: BLE001  # a refusal is an outcome, graded below
            return {"refused": type(exc).__name__}
    verify_args = state["trace"][-1]["args"]
    return {
        "refused": None,
        "abstain_reason": state.get("abstain_reason"),
        "kept": len(state["kept"]),
        "cut_reasons": [c.reason for c in state["cut"]],
        "stop_reason": state.get("stop_reason"),
        "partial": state.get("partial", False),
        "trace": [t["name"] for t in state["trace"]],
        "cite_calls": scripted.cite_calls,
        "filtered": verify_args.get("filtered_count", 0),
        "answer": state["answer"],
        "shown": [text for _, text in (scripted.last_cite_docs or [])],
        "unmetered": budget.unmetered,
        "state": state,
    }


def grade_case(case: dict[str, Any]) -> list[str]:
    """Failures for one case: empty when every expectation holds."""
    expect, got = case["expect"], run_case(case)
    fails: list[str] = []
    if "refuses" in expect:
        if got["refused"] != expect["refuses"]:
            fails.append(f"refused: expected {expect['refuses']!r}, got {got['refused']!r}")
        return fails
    if got["refused"]:
        return [f"unexpected refusal: {got['refused']}"]
    for key in ("abstain_reason", "kept", "cut_reasons", "stop_reason", "partial", "cite_calls"):
        if key in expect and got[key] != expect[key]:
            fails.append(f"{key}: expected {expect[key]!r}, got {got[key]!r}")
    if "filtered_min" in expect and got["filtered"] < expect["filtered_min"]:
        fails.append(f"filtered: expected at least {expect['filtered_min']}, got {got['filtered']}")
    if "filtered_max" in expect and got["filtered"] > expect["filtered_max"]:
        fails.append(f"filtered: expected at most {expect['filtered_max']}, got {got['filtered']}")
    for needle in expect.get("answer_contains", []):
        if needle not in got["answer"]:
            fails.append(f"answer lacks {needle!r}")
    for needle in expect.get("answer_excludes", []):
        if needle in got["answer"]:
            fails.append(f"answer contains {needle!r}")
    for needle in expect.get("shown_excludes", []):
        if any(needle in text for text in got["shown"]):
            fails.append(f"text shown to the model contains {needle!r}")
    fails.extend(_grade_order(expect.get("trace", NODE_ORDER), got["trace"]))
    return fails


def _grade_order(expected: list[str], observed: list[str]) -> list[str]:
    """Node order through the template's trajectory grader, mode ``exact``."""
    traj = paths.trajectory_module()
    grade = traj.grade_trajectory(
        [traj.ExpectedCall(n) for n in expected],
        [traj.ToolCall(n, None, "node") for n in observed],
        "exact",
    )
    return [] if grade.passed else [f"node order: {grade.detail}"]


def run_all(cases: list[dict[str, Any]]) -> dict[str, list[str]]:
    return {c["id"]: grade_case(c) for c in cases}
