#!/usr/bin/env bash
#
# PreToolUse guard: verify a declared `From:` against the state actually on disk.
#
# `plan_status_validate.sh` (PostToolUse) owns field presence and the legal-edge
# table. It cannot see the prior state — it reads the file *after* the write — so a
# writer that lies about `From:` passes there whenever the claimed edge is legal.
# This hook is the other half: it runs BEFORE the write, when the file on disk is
# still the prior state, and blocks a `From:` that contradicts it.
#
# Scope is deliberately narrow. It validates only a fragment that carries BOTH
# `From:` and `Status:` AND whose `Status:` differs from the one on disk. Anything
# else passes untouched. See the RESTATEMENT note in the Python block: `From:`
# persists in the doc after the write, so a fragment carrying both fields is the
# resting state of every settled doc, not the signature of a transition.

set -euo pipefail

source "$(dirname "$0")/lib.sh"

# Pre-write: a payload this hook cannot read must BLOCK, not pass. lib.sh's jq helpers
# abort the shell with a non-blocking code (jq exits 5 on a non-JSON payload) and an
# empty payload yields an empty path, which reads as "not a plan doc" below. Both are
# the check-that-cannot-run case, so this hook opts in to blocking here, in this file
# only; lib.sh is shared with hooks whose payload handling must not change.
# Valid JSON for a file that is not a plan doc (including `null` and `{}`) still
# passes silently below.
# A regex match, not `${_HOOK_INPUT//[[:space:]]/}`: on macOS bash 3.2 that global
# substitution is quadratic in the payload (measured 2026-12-23: 27 s for 8 KB, minutes
# for a whole-file Write of a plan doc), which hung the hook on every large write.
if ! [[ "$_HOOK_INPUT" =~ [^[:space:]] ]]; then
  block "plan_transition_validate: empty hook payload — the validator cannot tell which file is being written, so the write is blocked"
fi
path=$(claude_path 2>/dev/null) || block "plan_transition_validate: hook payload is not readable JSON — the validator cannot tell which file is being written, so the write is blocked"
[ -z "$path" ] && exit 0
echo "$path" | grep -q '/\.claude/docs/plans/.*\.md$' || exit 0
on_spike_branch "$path" && exit 0

# The fragment being written. Write carries .content, Edit carries .new_string;
# claude_content() coalesces both (verified against lib.sh:27).
fragment=$(claude_content 2>/dev/null) || block "plan_transition_validate: could not read the fragment from the hook payload for $path — write blocked"
# No `[ -z "$fragment" ] && exit 0` here any more: an Edit whose new_string is empty can
# DELETE the Status: line, so the Python block runs the status-removal check first and
# only then exits on an empty fragment (#93 FA-007).

# Deliberate divergence from plan_status_validate.sh:9, which exits 0 when the file
# does not exist. Here a missing file is the ORIGIN case, and an origin write that
# declares a `From:` is claiming a prior state that never existed — exactly the lie
# this hook exists to catch. The Python block reads the prior doc itself (bytes, so
# invalid UTF-8 or NUL cannot be mangled by a shell variable); a missing file is an
# empty prior there, not a skip.

# The Python block goes to a temp file rather than a heredoc inside `$(...)`.
# Same reason recorded at plan_status_validate.sh:14-18: command substitution
# processes backticks as legacy command substitution *before* the quoted heredoc
# protects them, which mangles the fence regexes below into a syntax error.
# Full template, not `mktemp -t <prefix>`: GNU mktemp (CI) rejects a template with no X's.
_py=$(mktemp "${TMPDIR:-/tmp}/plan_transition_validate.XXXXXX") || {
  log_event "plan_transition_validate" 2 "validator could not run (mktemp): $path"
  block "plan_transition_validate: the validator could not run (no temp file) for $path — write blocked"
}
_meta=$(mktemp "${TMPDIR:-/tmp}/plan_transition_meta.XXXXXX") || block "plan_transition_validate: the validator could not run (no temp file) for $path — write blocked"
_old=$(mktemp "${TMPDIR:-/tmp}/plan_transition_old.XXXXXX") || block "plan_transition_validate: the validator could not run (no temp file) for $path — write blocked"
_edits=$(mktemp "${TMPDIR:-/tmp}/plan_transition_edits.XXXXXX") || block "plan_transition_validate: the validator could not run (no temp file) for $path — write blocked"
trap 'rm -f "$_py" "$_meta" "$_old" "$_edits"' EXIT

# The post-edit document (CL-1) needs more than the fragment: the tool, Edit's old_string
# and MultiEdit's edits[]. They go to Python in temp files (not argv, not env: both are
# size-limited, and an old_string is arbitrarily long). The fragment stays on stdin.
claude_old_string > "$_old" 2>/dev/null || block "plan_transition_validate: could not read old_string from the hook payload for $path — write blocked"
claude_edits_json > "$_edits" 2>/dev/null || block "plan_transition_validate: could not read edits from the hook payload for $path — write blocked"
_has_old=$(claude_has_field old_string 2>/dev/null) || _has_old=false
_has_content=$(claude_has_field content 2>/dev/null) || _has_content=false
_replace_all=$(jq -r '.tool_input.replace_all // false' <<<"$_HOOK_INPUT" 2>/dev/null) || _replace_all=false
jq -n --arg tool "$(claude_tool 2>/dev/null || true)" --rawfile old "$_old" --slurpfile edits "$_edits" \
  --argjson has_old "$_has_old" --argjson has_content "$_has_content" --argjson replace_all "$_replace_all" \
  '{tool:$tool, has_old:$has_old, has_content:$has_content, old:$old, edits:$edits[0], replace_all:$replace_all}' \
  > "$_meta" 2>/dev/null || block "plan_transition_validate: could not describe the edit for $path — write blocked"
cat > "$_py" <<'PY'
import json
import os
import sys

# Fence filter, field regex, line splitting, BOM handling and the state vocabulary are
# shared with plan_status_validate.sh (plan_header.py): a transition validator that
# disagreed with the field validator about what a `Status:` line *is* would be a new
# class of defect — one hook blocking a write the other considers well-formed.
sys.path.insert(0, os.environ["PLAN_HEADER_DIR"])
from plan_header import (  # noqa: E402
    STATES, EditError, build_post_doc, decode, duplicate_issues, field_values,
    first_token, has_valid_describes, header_lines, reason_issue, review_ref_issue,
    split_lines, step_gate_exempt, step_mark_issues, unfenced,
)

path = sys.argv[1]
doc_name = os.path.basename(path)


def reject(title, *body):
    sys.stderr.write(f"\nplan_transition_validate: {title}\n\n")
    for ln in body:
        sys.stderr.write(f"  {ln}\n")
    sys.exit(10)


# The fragment arrives on stdin as bytes (not argv: it is arbitrarily long). Strict
# decode: invalid UTF-8 in what is about to be written is a rejection, not a crash.
try:
    fragment = decode(sys.stdin.buffer.read())
except UnicodeDecodeError as exc:
    reject(
        "the fragment is not valid UTF-8",
        doc_name,
        f"byte offset {exc.start} cannot be decoded, so the header cannot be read.",
    )

# The prior doc is only OBSERVED, never validated here, so decode it leniently: a
# strict decode would make a corrupt doc unfixable by a whole-file Write. A missing
# file is the ORIGIN case — an empty prior.
try:
    with open(path, "rb") as fh:
        prior_doc = decode(fh.read(), "replace")
except FileNotFoundError:
    prior_doc = ""


with open(os.environ["PLAN_EDIT_META"], encoding="utf-8") as fh:
    meta = json.load(fh)


def post_doc_or_reject():
    """The document as it will be after this write (CL-1). Fails closed."""
    try:
        return build_post_doc(meta, prior_doc, fragment)
    except EditError as exc:
        reject(
            f"{str(exc).replace('this doc', doc_name)} — write blocked",
            doc_name,
            "a check that cannot run does not pass: the gates read the document as it will be",
            "after the write, and this write cannot be applied to the doc on disk.",
        )


def header_has_status(text):
    return bool(field_values(header_lines(unfenced(split_lines(text))), "Status"))


# STATUS REMOVAL (FA-007, P93-F6). Placed before the empty-fragment exit below, so an
# Edit whose new_string is empty cannot delete the `Status:` line unseen. A candidate is
# a Write over a doc whose header had `Status:`, or an Edit/MultiEdit edit whose
# old_string carries an unfenced header `Status:` line (line-anchored, before the first
# `## ` heading of the old_string). A candidate is blocked only when the post-edit header
# has no `Status:`. An Edit that re-supplies `Status:` (a value change) is not caught.
_tool = meta.get("tool") or ""
_edits = meta.get("edits")
_is_write = _tool == "Write" or (not _tool and meta.get("has_content"))
_candidate = False
if _is_write:
    _candidate = header_has_status(prior_doc)
elif isinstance(_edits, list):
    _candidate = any(
        isinstance(e, dict) and header_has_status(e.get("old_string") or "") for e in _edits
    )
elif meta.get("has_old"):
    _candidate = header_has_status(meta.get("old") or "")
if _candidate and not header_has_status(post_doc_or_reject()):
    reject(
        "this write would remove the Status: line",
        doc_name,
        "the header carried `Status:` before the write and carries none after it.",
        "Change the value instead of deleting the line.",
    )

if not fragment:
    sys.exit(0)


def state_value(lines, name):
    vals = field_values(lines, name)
    return first_token(vals[0]) if vals else None


frag_lines = unfenced(split_lines(fragment))
prior_lines = unfenced(split_lines(prior_doc))

# One header field, one line: two Status:/From: lines in the fragment are ambiguous
# (first-match-wins would never read the second). Same rule as plan_status_validate.sh.
dups = duplicate_issues(frag_lines, ("Status", "From"))
if dups:
    reject("the fragment declares a header field more than once", doc_name, *[d.strip() for d in dups])

to = state_value(frag_lines, "Status")
declared = state_value(frag_lines, "From")

# Same canonical-token rule as plan_status_validate.sh: `planned` is not PLANNED.
for label, tok in (("Status", to), ("From", declared)):
    if tok is not None and tok not in STATES:
        reject(
            f"{label}: '{tok}' is not a canonical state",
            doc_name,
            f"expected one of: {', '.join(sorted(STATES))}",
        )

observed = state_value(prior_lines, "Status")

# ORIGIN WRITE: a new doc (no file / empty file), or one that had no `Status:` and is
# being given one. It must say what it describes. Existing docs being edited are NOT
# checked (about 60 predate the rule) — this is the only hook that can tell an origin
# from an edit, so the rule lives here and nowhere else. `Describes:` may sit in the
# fragment or already in the prior doc.
if not observed and (not prior_doc.strip() or to is not None):
    if not has_valid_describes(frag_lines + prior_lines):
        reject(
            "a new plan doc must carry a Describes: line",
            doc_name,
            "add `Describes: current`, `Describes: partly (<what differs>)` or",
            "`Describes: historical` to the header (CLAUDE.md, Routing).",
        )

# A STATUS MOVE NEEDS `From:` IN THE SAME WRITE (P93-F1). The legal-edge table
# (plan_status_validate.sh) runs only when `From:` is present, and the fragment rule below
# exits when it is missing, so a Status-only Edit `PLANNED -> COMPLETE` was never checked
# against any edge. Keyed on a genuine move, not on `From:` being present.
if observed and to and to != observed and declared is None:
    reject(
        f"a status move needs From: in the same edit (Status: {observed} -> {to})",
        doc_name,
        f"add `From: {observed}` in the same Edit/Write as `Status: {to}`.",
        "Every writer emits Status: and From: in one operation.",
    )

# THE FRAGMENT RULE. The single most load-bearing branch in this hook: it is what
# keeps the two-Edit `Status:`/`Review:` pair legal (plan_status_validate.sh:164
# permits it by design), and what keeps every prose edit untouched.
#
# PreToolUse sees an edit *fragment*, not the resulting file. A rule that fired on
# a fragment it cannot fully read would produce false rejects, and a false reject
# on a plan-doc write blocks the pipeline for every session in the repo.
#
# The gap this once left (a writer splitting `From:` and `Status:` across two Edits)
# is closed above: a move with no `From:` in the same write is rejected, so every
# writer must emit `Status:` and `From:` in one operation. What reaches the line below
# without a `From:` is no move at all (no Status:, or Status: unchanged).
if not to or not declared:
    sys.exit(0)


# ORIGIN. No file, or a file with no `Status:`, is an origin write. Declaring a
# `From:` there claims a prior state that never existed.
if not observed:
    sys.stderr.write(
        "\nplan_transition_validate: origin write declares a prior state\n\n"
        f"  {doc_name}\n"
        f"  declares  From: {declared}\n"
        "  but the doc has no prior Status: on disk — there is no state to come from.\n\n"
        "  An origin write (new doc, or one with no Status:) must not carry From:.\n"
    )
    sys.exit(10)

# RESTATEMENT. `From:` PERSISTS in the doc after the write — it is not consumed by
# the transition it records. Verified in the corpus: gal-17-customer-segmentation
# sits permanently at `Status: COMPLETE` / `From: EXECUTED`. So a fragment carrying
# both fields is the RESTING STATE of every settled doc, not an event.
#
# Without this branch, any Write of a settled doc (or any Edit spanning both lines)
# re-presents the already-consumed `From:` beside the already-current `Status:`,
# and the mismatch check below is then GUARANTEED to fire — because the transition
# already happened. Swept across the corpus: 3 of 14 docs false-rejected without
# this branch, 0 with it, and the blocked set grows as more docs acquire `From:`.
#
# Keyed on `to == observed`, NOT on `declared == prior's From:`. Both hold in the
# restatement case, but only this one is safe: a writer that lies about `From:`
# while leaving `Status:` unchanged has declared no edge, so there is nothing to
# catch; keying on the prior's `From:` would wrongly pass a genuine move whose
# prior doc happened to carry a matching value.
#
# MUST precede the mismatch check. The restatement case and the lying-From: case
# are distinguished ONLY by whether `to` moved.
if to == observed:
    sys.exit(0)

# MISMATCH — the lie. Reached only on a genuine move.
if declared != observed:
    sys.stderr.write(
        "\nplan_transition_validate: declared From: contradicts the doc on disk\n\n"
        f"  declares  From: {declared}\n"
        f"  on disk   Status: {observed}\n"
        f"  writing   Status: {to}\n\n"
        f"  The doc was at {observed} before this write, not {declared}.\n"
        f"  If the intended edge is {observed} -> {to}, write From: {observed}.\n"
        "  If it is not, the state this write assumes never happened.\n"
    )
    sys.exit(10)

# GATES ON THE POST-EDIT DOCUMENT (CL-1). Reached only on a truthful, genuine move
# (to != observed, From: matches disk). Each reads the document as it will be after the
# write, never fragment-union-prior.
gate_issues = []
if to == "COMPLETE":
    post_lines = unfenced(split_lines(post_doc_or_reject()))
    if not step_gate_exempt(post_lines):
        steps, unmarked = step_mark_issues(post_lines)
        if unmarked:
            gate_issues.append(
                "step marks are incomplete: unmarked step(s) " + ", ".join(unmarked)
                + " — mark each `Step <n> ✓ DONE — <date>` (under ## Execution log) or"
                " `Step <n> SKIPPED: <reason>`"
            )
    ref = review_ref_issue(post_lines, path)
    if ref:
        gate_issues.append(f"Review-ref: {ref}")
elif observed == "EXECUTED" and to == "PLANNED":
    post_lines = unfenced(split_lines(post_doc_or_reject()))
    why = reason_issue(post_lines, prior_lines)
    if why:
        gate_issues.append(f"Reason: {why}")
if gate_issues:
    reject(
        f"the move {observed} -> {to} is not ready",
        doc_name,
        *gate_issues,
    )

# Truthful move. Note this hook does NOT re-check the edge against LEGAL_EDGES:
# plan_status_validate.sh:215 already does that, on the resulting file. Duplicating
# the enforcement would mean two hooks blocking the same write for the same reason.
#
# Emit the verdict so the shell can drop a per-write observation token. Printed ONLY
# here — every skip path above exits without it, so a token can never stand for an
# edge this hook did not actually compare.
sys.stdout.write(f"verified\t{declared}\t{to}")
sys.exit(0)
PY

status=0
verdict=""
# `|| status=$?` on the *substitution*, not inside it — a `$(...)` runs in a
# subshell, so an assignment made in there is discarded when it exits. This exact
# bug made plan_status_validate.sh log every rejection as a pass.
# The fragment goes on stdin; Python reads the prior doc itself. `-I` keeps the temp
# file's directory and the cwd off sys.path (plan_header.py is added explicitly).
verdict=$(printf '%s' "$fragment" | PLAN_EDIT_META="$_meta" PLAN_HEADER_DIR="$(cd "$(dirname "$0")" && pwd)" python3 -I "$_py" "$path") || status=$?

if [ "$status" -eq 10 ]; then
  # Exit 2 is the blocking code for PreToolUse as well as PostToolUse: stderr is fed
  # back so the writer sees the reason. Matches lib.sh's block() convention.
  log_event "plan_transition_validate" 2 "reject: $path"
  exit 2
fi
# Only an explicit success code is a pass. A Python crash (exit 1) or a missing
# python3 (127) means the check did not run, and a pre-write hook that cannot run
# must block rather than widen access.
if [ "$status" -ne 0 ]; then
  log_event "plan_transition_validate" 2 "validator error rc=$status: $path"
  block "plan_transition_validate: the validator could not run (exit $status) for $path — write blocked. Check the hook install (python3, plan_header.py beside this hook)."
fi

# Drop a per-write token when — and only when — this run actually compared a
# declared `From:` against the observed state and they matched. `verdict` is
# "verified<TAB>from<TAB>to" on that path and empty on every skip path.
#
# PER-WRITE, NOT PER-SESSION. The obvious implementation is the TMPDIR sentinel
# `log_recorder_session` uses, and it is wrong: that sentinel LATCHES once per
# session (lib.sh:194, `[ -e "$sentinel" ] && return 0`), so it can only answer
# "did the observer run at some point," never "was THIS edge observed." One
# truthful write early in a session would stamp every later record as verified,
# including the split-Edit writes the fragment rule skipped without comparing
# anything — the exact laundering this field exists to prevent, occurring inside
# the mechanism built to prevent it.
#
# Keying on (session, doc, from, to) means a skipped or crashed check produces no
# token for that edge, so a record cannot inherit another write's credibility.
if [ -n "$verdict" ]; then
  IFS=$'\t' read -r v_kind v_from v_to <<<"$verdict"
  if [ "$v_kind" = "verified" ]; then
    write_observation_token "$path" "$v_from" "$v_to"
  fi
fi

log_event "plan_transition_validate" 0 "pass: $path"
exit 0
