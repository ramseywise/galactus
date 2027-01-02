"""Command-line surface for the review core. Stdlib plus pydantic.

`argparse`, not `click`: `click` is not in galactus's dependency tree, and
adding a dependency for a handful of subcommands in one small file is not a trade
worth making. Parity with guacamayo would be `uv add click` — never
`pip install`, which `pip_guard.sh` blocks.

    validate-finding  < finding.json      exit 0 accept / 1 reject
    detect-signals    < ["path", ...]     active + skipped + injection hits
    detect-track      < {"doc": str, "files": [...]}   track + source + confidence
    derive-phases     < {"doc": str}      live BUILD phases + CROSS capabilities
    resolve-capability  <name> (argv)     does this capability's advisor load?
    transition-metrics  (no input)        the D10 loop-back count from the ledger
    verdict           < review.json       the merge decision; --run-gates runs the declared gates
    gate              (no input)          run the declared gates and print their results
    round-policy      < entry (opt.)      pass | iterate | escalate; exit 2 on bad input
    carry             < findings (JSON)   new | still_open | span_gone vs last round; exit 2 on bad input
    diff-hash         (no input)          sha256 of the tree a review looked at
    scope             < paths (lines)     full | lightweight, and the rule that decided

Two subcommands carry a routing outcome in the exit code rather than a payload
verdict. `derive-phases` exits 1 when the doc could not be routed, which is
distinct from a doc that routed to zero remaining phases because it is
finished. `resolve-capability` exits 1 when the named advisor does not load,
which is distinct from an advisor that ran and found nothing — the collapse
#15 records, where a substituted dispatch produced `NO_CONFLICT`.

`resolve-capability` reads its argument from argv, not stdin: it takes one
bare token and inventing a JSON envelope for it would be ceremony.

Note the payload divergence: `detect-signals` reads a **bare JSON list**, while
`detect-track` reads a **JSON object** — it has two independent optional inputs
and a list cannot carry both. Same *contract* (JSON in, JSON out, exit 0),
different *payload*. This is deliberate; do not "fix" the inconsistency.

Every rejection carries a machine-readable `reason` tag so the Measurement rows
(schema validity, quoted_span rate, skill-load fidelity) have an instrument.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

from pydantic import ValidationError

from review.diffhash import diff_hash
from review.gate import collect_gates
from review.models import Capability, PriorFinding, ReporterDispatchEntry, ReviewFinding
from review.phases import (
    Outcome,
    active_capabilities,
    active_phases,
    epistemic_for,
    read_doc_signals,
    resolve_capability_agent,
)
from review.rounds import round_decision
from review.scope import review_scope
from review.signals import active_dimensions, detect_injection, detect_signals, detect_track
from review.transitions import DEFAULT_LEDGER, read_ledger
from review.validate import (
    PROTECTS_MODE,
    anchor_state,
    apply_protects_rule,
    classify_prior,
    validate_finding,
)
from review.verdict import GATE_MODE, compute_verdict, gate_outcome


def _cmd_validate_finding(args: argparse.Namespace) -> int:
    try:
        data = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        return _payload_error("not_json", f"stdin is not valid JSON: {e}")
    ok, reason, message = validate_finding(
        data, assigned_reporter=args.assigned_reporter, repo_root=args.repo_root
    )
    out: dict = {"ok": ok, "reason": reason, "message": message}
    if ok:
        # Accepted is not the same as verified: a finding with no line anchor
        # passes check 4 unmatched, and says so here.
        out["anchor"] = anchor_state(ReviewFinding.model_validate(data))
    json.dump(out, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if ok else 1


def _cmd_detect_signals(args: argparse.Namespace) -> int:
    try:
        files = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        return _payload_error("not_json", f"stdin is not valid JSON: {e}")
    if not isinstance(files, list) or not all(isinstance(f, str) for f in files):
        return _payload_error("schema", "payload must be a JSON list of file path strings")
    signals = detect_signals(files, repo_root=args.repo_root)
    dimensions = active_dimensions(signals)
    json.dump(
        {
            "signals": signals,
            "active": dimensions["active"],
            "skipped": dimensions["skipped"],
            "injection_hits": detect_injection(files, repo_root=args.repo_root),
        },
        sys.stdout,
        indent=2,
    )
    sys.stdout.write("\n")
    return 0


def _cmd_detect_track(args: argparse.Namespace) -> int:
    """Classify a work item as the `ml` or `agent` track.

    Input is a JSON **object** — `{"doc": str, "files": [...]}`, both optional —
    not the bare list `detect-signals` reads. A malformed payload is a
    rejection, not a traceback: the orchestrator piping into this reads JSON, so
    it must get JSON it can branch on.
    """
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        return _payload_error("not_json", f"stdin is not valid JSON: {e}")

    if not isinstance(payload, dict):
        return _payload_error(
            "schema",
            f"payload must be a JSON object like "
            f'{{"doc": "...", "files": [...]}}, got {type(payload).__name__}',
        )

    files = payload.get("files")
    if files is not None and not isinstance(files, list):
        return _payload_error("schema", f"'files' must be a list, got {type(files).__name__}")

    doc = payload.get("doc")
    if doc is not None and not isinstance(doc, str):
        return _payload_error("schema", f"'doc' must be a string, got {type(doc).__name__}")

    result = detect_track(doc_text=doc, files=files, repo_root=args.repo_root)
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def _cmd_derive_phases(args: argparse.Namespace) -> int:
    """Derive the live BUILD phases and CROSS capabilities for a plan doc.

    Input is `{"doc": str}` — the plan doc's text. Routing is content-first, so
    the doc's own front matter decides, never its path.

    `unroutable` is reported explicitly rather than inferred from an empty
    `active` list: a doc whose state cannot be derived and a doc that is
    genuinely finished both have no phases left, and collapsing them is the
    false-confidence failure the three-way outcome rule exists to prevent.
    """
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        return _payload_error("not_json", f"stdin is not valid JSON: {e}")

    if not isinstance(payload, dict):
        return _payload_error(
            "schema",
            f'payload must be a JSON object like {{"doc": "..."}}, got {type(payload).__name__}',
        )

    doc = payload.get("doc")
    if not isinstance(doc, str):
        return _payload_error(
            "schema",
            f"'doc' must be a string, got {type(doc).__name__}",
        )

    signals = read_doc_signals(doc)
    phases = active_phases(signals)
    capabilities = active_capabilities(signals)
    json.dump(
        {
            "signals": signals,
            "unroutable": phases["unroutable"],
            "phases": {"active": phases["active"], "skipped": phases["skipped"]},
            "capabilities": {
                "active": capabilities["active"],
                "skipped": capabilities["skipped"],
            },
        },
        sys.stdout,
        indent=2,
    )
    sys.stdout.write("\n")
    # An underivable doc is a failure to route, not a successful empty result.
    return 1 if phases["unroutable"] else 0


def _cmd_resolve_capability(args: argparse.Namespace) -> int:
    """Verify a CROSS capability's advisor loads, before it is dispatched.

    Exit 1 means the advisor did not resolve. That is a **dispatch failure**,
    not a clean skip: the caller must record `Epistemic: UNTESTED` with
    `Epistemic-by: dispatch failed — <reason>` and may not write `NO_CONFLICT`.

    Exists as a subcommand because the guarantee has to be checkable from the
    skill, which has `Bash` but cannot import Python. A prose instruction to
    "record a dispatch failure" is the layer that already failed once (#15).
    """
    try:
        capability = Capability(args.capability)
    except ValueError:
        return _payload_error(
            "schema",
            f"unknown capability {args.capability!r}; "
            f"registered: {sorted(c.value for c in Capability)}",
        )

    result = resolve_capability_agent(capability, repo_root=args.repo_root)
    json.dump(
        {
            "capability": capability.value,
            "resolved": result["resolved"],
            "agent": result["agent"],
            "reason": result["reason"],
            # Stated in the payload rather than left to the caller to infer:
            # the value a *failed* resolution licenses is the thing #15 got
            # wrong, so the command answers it rather than implying it.
            "epistemic": (None if result["resolved"] else epistemic_for(Outcome.FAILED)),
            # Topology fields: the mismatch between repo_root_abs and cwd is
            # the signal that the check was answered against a different root
            # than the session's registry — the gap this subcommand was added
            # to expose (#39).
            "repo_root_abs": result["repo_root_abs"],
            "cwd": str(Path.cwd()),
        },
        sys.stdout,
        indent=2,
    )
    sys.stdout.write("\n")
    return 0 if result["resolved"] else 1


def _cmd_transition_metrics(args: argparse.Namespace) -> int:
    """Report the D10 metrics from the transition ledger.

    Exit 1 means the ledger does not exist — the mechanism has never recorded a
    transition, which is a different fact from a ledger that recorded none. An
    empty-but-present ledger exits 0 with `loop_backs: 0`.

    Whether that zero is a measurement or an absence is `recorder.attested`, not
    the exit code: a present ledger proves a recorder ran at some point, never
    that one ran during the window being read (galactus#20). Consumers reading
    `loop_backs` must read `recorder` alongside it — `attested: false` makes
    every count a lower bound, and `attested: null` makes it no reading at all.

    Takes no stdin: the input is a file on disk, and requiring a JSON envelope
    naming a path the default already knows would be ceremony.
    """
    metrics = read_ledger(args.ledger)
    json.dump(metrics, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0 if metrics["exists"] else 1


def _payload_error(reason: str, message: str) -> int:
    """Emit a structured payload rejection on stdout and return exit 1.

    Same shape as `validate-finding`'s rejection, and for the same reason: the
    orchestrator that pipes into this command reads JSON, so a malformed
    payload must come back as JSON it can branch on rather than as a traceback
    on stderr that it can only log.
    """
    json.dump(
        {"error": "invalid_payload", "reason": reason, "message": message},
        sys.stdout,
        indent=2,
    )
    sys.stdout.write("\n")
    return 1


def _parse_verdict_payload(
    payload: object,
) -> tuple[list[ReviewFinding], list[ReporterDispatchEntry], list, int]:
    """Coerce a raw verdict payload into `compute_verdict`'s four arguments.

    Raises `TypeError` on a wrong-typed field and `ValueError` on a well-typed
    but out-of-range one; the caller treats both as one rejection. The ladder is
    a pure function over typed inputs, so keeping the enforcement here means
    `compute_verdict` never has to defend itself against stdin.
    """
    if not isinstance(payload, dict):
        raise TypeError(f"payload must be a JSON object, got {type(payload).__name__}")

    for field in ("findings", "dispatch", "injection_hits"):
        if not isinstance(payload.get(field, []), list):
            raise TypeError(f"{field!r} must be a list, got {type(payload[field]).__name__}")

    # `bool` is an `int` subclass, so it would otherwise slip through as 0/1.
    validation_failures = payload.get("validation_failures", 0)
    if isinstance(validation_failures, bool) or not isinstance(validation_failures, int):
        raise TypeError(
            f"'validation_failures' must be an integer, got {type(validation_failures).__name__}"
        )
    if validation_failures < 0:
        raise ValueError(f"'validation_failures' must be >= 0, got {validation_failures}")

    findings_raw = payload.get("findings", [])
    dispatch_raw = payload.get("dispatch", [])
    injection_hits = payload.get("injection_hits", [])

    try:
        findings = [ReviewFinding.model_validate(f) for f in findings_raw]
    except ValidationError as e:
        raise ValueError(f"invalid entry in 'findings': {e}") from e

    try:
        dispatch = [ReporterDispatchEntry.model_validate(d) for d in dispatch_raw]
    except ValidationError as e:
        raise ValueError(f"invalid entry in 'dispatch': {e}") from e

    return findings, dispatch, injection_hits, validation_failures


def _cmd_verdict(args: argparse.Namespace) -> int:
    """Compute the verdict from a review payload.

    Input: `{findings: [...], dispatch: [...], injection_hits: [...],
    validation_failures: int}`. The orchestrator must run this, not read the
    ladder and decide for itself — that is the whole point of the ladder being
    a pure function.

    Gate results are produced here, with `--run-gates`, and never accepted on
    stdin: a session that could hand them in could write `passed` by hand. A
    `gates` key is rejected with exit 2.

    A malformed payload is a rejection, not a crash: `insufficient_context` is
    a verdict about a review that ran, so a payload that never parsed must not
    borrow it. It exits 1 with `error: invalid_payload` instead.
    """
    try:
        payload = json.load(sys.stdin)
    except json.JSONDecodeError as e:
        return _payload_error("not_json", f"stdin is not valid JSON: {e}")

    if isinstance(payload, dict) and "gates" in payload:
        _payload_error(
            "gates_in_payload",
            "gate results are not accepted on stdin; pass --run-gates",
        )
        return 2

    try:
        findings, dispatch, injection_hits, validation_failures = _parse_verdict_payload(payload)
    except (TypeError, ValueError) as e:
        return _payload_error("schema", str(e))

    findings, flagged = apply_protects_rule(findings)
    gates = collect_gates(args.repo_root, args.base) if args.run_gates else None
    decision = compute_verdict(findings, dispatch, injection_hits, validation_failures, gates=gates)
    outcome = gate_outcome(gates, ladder=decision)
    gate: dict = {"mode": GATE_MODE, **outcome}
    if gates is None:
        gate = {k: gate[k] for k in ("mode", "supplied", "would_decide")}
    else:
        gate["results"] = [g.model_dump(mode="json") for g in gates]
    unanchored = [f.id for f in findings if anchor_state(f) == "unanchored"]
    json.dump(
        {
            "merge_decision": decision.value,
            "gate": gate,
            # Blockers with no `protects`. `report` mode: listed, verdict unchanged.
            # `enforce` mode: the same ids, already downgraded before the ladder ran.
            ("downgraded" if PROTECTS_MODE == "enforce" else "would_downgrade"): flagged,
            # Counted apart, never folded into the decision: the ladder reads
            # severity, and this says how many findings rest on an unmatched quote.
            "evidence": {
                "anchored": len(findings) - len(unanchored),
                "unanchored": len(unanchored),
                "unanchored_ids": unanchored,
            },
        },
        sys.stdout,
        indent=2,
    )
    sys.stdout.write("\n")
    return 0


def _cmd_gate(args: argparse.Namespace) -> int:
    """Run the declared gates and print their results, for a person to read.

    The verdict does not read this output: `verdict --run-gates` runs them again.
    """
    results = collect_gates(args.repo_root, args.base)
    json.dump([g.model_dump(mode="json") for g in results], sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def _cmd_scope(args: argparse.Namespace) -> int:
    """Decide Full or Lightweight review scope. Changed paths arrive one per line on stdin.

    Empty stdin is a result, not an error: `review_scope` returns `full` / `no-paths`.
    """
    paths = [line.strip() for line in sys.stdin.read().splitlines() if line.strip()]
    types = [t.strip() for t in (args.commit_types or "").split(",") if t.strip()]
    scope, rule = review_scope(paths, args.branch or "", types, bool(args.plan_doc))
    json.dump({"scope": scope, "rule": rule}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


HISTORY_DIR = ".claude/notes/review-history"
_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


def _cmd_round_policy(args: argparse.Namespace) -> int:
    """Decide pass / iterate / escalate from the round history for `--slug`.

    History lives at `.claude/notes/review-history/<slug>.json` (git-ignored, machine
    local). An optional round entry on stdin is appended first. A missing file is
    reported as `"history": "none"`, because a reset count reads like a first round.
    Exit 2 means bad input or a corrupt file; callers treat it as `escalate`.
    """
    if not _SLUG.match(args.slug) or ".." in args.slug:
        return _round_error(f"bad slug {args.slug!r}")
    path = Path(args.repo_root) / HISTORY_DIR / f"{args.slug}.json"
    history: list = []
    state = "none"
    if path.exists():
        try:
            history = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            return _round_error(f"history file unreadable: {e}")
        if not isinstance(history, list):
            return _round_error("history file must hold a JSON list")
        state = "found"
    raw = sys.stdin.read().strip()
    if raw:
        try:
            history.append(json.loads(raw))
        except json.JSONDecodeError as e:
            return _round_error(f"stdin entry is not valid JSON: {e}")
    try:
        decision = round_decision(history)
    except ValueError as e:
        return _round_error(str(e))
    if raw:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(history, indent=2) + "\n")
    json.dump({**decision, "history": state}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def _round_error(message: str) -> int:
    json.dump({"error": "invalid_input", "message": message}, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 2


def _cmd_carry(args: argparse.Namespace) -> int:
    """Classify last round's findings and save this round's.

    stdin: JSON list of this round's findings (id, file, quoted_span, merge_impact).
    Prior round is `round-<N-1>.jsonl` under `.claude/notes/review-history/<slug>/`
    (git-ignored). Output: `new`, `still_open`, `span_gone`. Round 1 has no prior,
    so every finding is `new`. Exit 2 means bad input.
    """
    if not _SLUG.match(args.slug) or ".." in args.slug:
        return _round_error(f"bad slug {args.slug!r}")
    if args.round < 1:
        return _round_error("--round must be >= 1")
    try:
        current = [PriorFinding.model_validate(d) for d in json.loads(sys.stdin.read() or "[]")]
    except (json.JSONDecodeError, ValidationError, TypeError) as e:
        return _round_error(f"stdin is not a list of findings: {e}")
    folder = Path(args.repo_root) / HISTORY_DIR / args.slug
    prior: list[PriorFinding] = []
    prior_path = folder / f"round-{args.round - 1}.jsonl"
    if args.round > 1 and prior_path.exists():
        try:
            prior = [
                PriorFinding.model_validate_json(line)
                for line in prior_path.read_text().splitlines()
                if line.strip()
            ]
        except (OSError, ValidationError) as e:
            return _round_error(f"prior round file unreadable: {e}")
    classes = classify_prior(prior, args.repo_root)
    seen = {p.id for p in prior}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"round-{args.round}.jsonl").write_text(
        "".join(f.model_dump_json() + "\n" for f in current)
    )
    out = {"new": [f.id for f in current if f.id not in seen], **classes}
    out["prior"] = "found" if prior else "none"
    json.dump(out, sys.stdout, indent=2)
    sys.stdout.write("\n")
    return 0


def _cmd_diff_hash(args: argparse.Namespace) -> int:
    """Print the sha256 of the working-tree diff (tracked diff + untracked contents)."""
    try:
        print(diff_hash(args.repo_root))
    except (OSError, subprocess.CalledProcessError) as e:
        sys.stderr.write(f"diff-hash failed: {e}\n")
        return 1
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="review.cli", description=__doc__)
    parser.add_argument("--repo-root", default=".", help="Root that file paths are relative to.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_validate = sub.add_parser("validate-finding", help="Validate one finding read from stdin.")
    p_validate.add_argument(
        "--assigned-reporter",
        default=None,
        help="The dimension this dispatch was told to load (F7 load verification).",
    )
    p_validate.set_defaults(func=_cmd_validate_finding)

    p_signals = sub.add_parser(
        "detect-signals", help="Detect dispatch signals for a JSON list of files."
    )
    p_signals.set_defaults(func=_cmd_detect_signals)

    p_track = sub.add_parser(
        "detect-track",
        help='Classify a work item: {"doc": str, "files": [...]} on stdin (object, not a list).',
    )
    p_track.set_defaults(func=_cmd_detect_track)

    p_phases = sub.add_parser(
        "derive-phases",
        help='Derive live BUILD phases + CROSS capabilities: {"doc": str} on stdin.',
    )
    p_phases.set_defaults(func=_cmd_derive_phases)

    p_resolve = sub.add_parser(
        "resolve-capability",
        help="Verify a CROSS capability's advisor loads before dispatch; exit 1 if it does not.",
    )
    p_resolve.add_argument(
        "capability",
        help='The capability to resolve, e.g. "fog".',
    )
    p_resolve.set_defaults(func=_cmd_resolve_capability)

    p_metrics = sub.add_parser(
        "transition-metrics",
        help="Report the D10 loop-back count from the transition ledger; exit 1 if absent.",
    )
    p_metrics.add_argument(
        "--ledger",
        default=DEFAULT_LEDGER,
        help=f"Path to the transition ledger (default: {DEFAULT_LEDGER}).",
    )
    p_metrics.set_defaults(func=_cmd_transition_metrics)

    p_scope = sub.add_parser(
        "scope", help="Decide review scope: changed paths on stdin, one per line."
    )
    p_scope.add_argument("--branch", default="", help="Current branch name.")
    p_scope.add_argument("--plan-doc", default="", help="Path of the matching plan doc, if any.")
    p_scope.add_argument("--commit-types", default="", help="Comma-separated commit types.")
    p_scope.set_defaults(func=_cmd_scope)

    p_rounds = sub.add_parser(
        "round-policy",
        help="pass / iterate / escalate from the round history; optional round entry on stdin.",
    )
    p_rounds.add_argument("--slug", required=True, help="Work-item slug naming the history file.")
    p_rounds.set_defaults(func=_cmd_round_policy)

    p_carry = sub.add_parser(
        "carry",
        help="Classify last round's findings (still_open / span_gone / new); findings on stdin.",
    )
    p_carry.add_argument("--slug", required=True, help="Work-item slug naming the history folder.")
    p_carry.add_argument("--round", type=int, required=True, help="This round's number (>= 1).")
    p_carry.set_defaults(func=_cmd_carry)

    p_hash = sub.add_parser("diff-hash", help="Print the hash of the diff a review looked at.")
    p_hash.set_defaults(func=_cmd_diff_hash)

    p_verdict = sub.add_parser("verdict", help="Compute the merge decision.")
    p_verdict.add_argument(
        "--run-gates", action="store_true", help="Run the declared gates and report on them."
    )
    p_verdict.set_defaults(func=_cmd_verdict)

    p_gate = sub.add_parser("gate", help="Run the declared gates and print their results.")
    p_gate.set_defaults(func=_cmd_gate)

    for p in (p_verdict, p_gate):
        p.add_argument(
            "--base",
            default=None,
            help="Branch the gate declaration must match (default: origin/main, then main).",
        )

    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
