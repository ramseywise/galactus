#!/usr/bin/env bash
# End-to-end tests for plan_transition_validate.sh — the real hook, real JSON payloads
# on stdin, real files in a temp dir. House pattern, mirroring test_plan_status_validate.sh.
#
# This suite must fail in BOTH directions, and that is the point:
#
#   - Stub the hook to `exit 0` and cases 2 and 6 break — it cannot go green on a
#     guard that never fires.
#   - Remove the restatement branch and cases 13-17 break — it cannot go green on a
#     guard that fires too often.
#
# The second property is the one this file exists for. The original 12-case design
# constructed every fragment as a transition *event*, so a hook that blocked every
# settled doc in the repo would have passed all twelve. Cases 15-16 therefore read
# REAL corpus docs rather than fixtures: a fixture drifts, and drift here restores
# exactly the blind spot that let the defect through.

set -euo pipefail

HOOKS="$(cd "$(dirname "$0")/.." && pwd)"
HOOK="$HOOKS/plan_transition_validate.sh"
REPO="$(cd "$HOOKS/../.." && pwd)"

PASS=0
FAIL=0
pass() { echo "PASS: $1"; (( PASS++ )) || true; }
fail() { echo "FAIL: $1"; (( FAIL++ )) || true; }

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

# Redirect the ledger into the temp dir. This hook does not write edges, but it
# sources lib.sh, which resolves ledger paths at source time. A suite that can
# increment the operator's real transition count measures the test run.
export GALACTUS_TRANSITION_LOG="$TMP/plan-transitions.jsonl"
export CLAUDE_TELEMETRY_DIR="$TMP"
PLANS="$TMP/.claude/docs/plans"
mkdir -p "$PLANS"

LAST_RC=0
LAST_MSG=""

# run_pre <file-path> <prior-doc-content> <fragment> [shape]
#
# Two inputs where the old harness had one: the PRIOR doc goes to disk first, then
# the FRAGMENT is fed as the tool payload. That split is the whole difference
# between PostToolUse and PreToolUse — `prior` is observed, not declared.
# shape: "edit" (default, .new_string) or "write" (.content).
run_pre() {
  local p="$1" prior="$2" frag="$3" shape="${4:-edit}" err key
  err="$TMP/stderr.$$"
  if [ -n "$prior" ]; then printf '%b' "$prior" > "$p"; else rm -f "$p"; fi
  key="new_string"; [ "$shape" = "write" ] && key="content"
  # Payload to a file, then redirect — NOT a pipe. A hook that exits without
  # draining stdin gives the writing `printf` a SIGPIPE, and a pipeline reports the
  # LAST command's status, so `printf | bash "$HOOK"` yields 141 (SIGPIPE) instead
  # of the hook's own exit code. That masks every result: under an `exit 0` stub
  # this harness reported exit 1 for all 22 cases, including the ones that should
  # have passed. A redirect has no second process to fail.
  printf '{"tool_input":{"file_path":"%s","%s":%s}}' \
    "$p" "$key" "$(printf '%b' "$frag" | python3 -c 'import json,sys;print(json.dumps(sys.stdin.read()))')" \
    > "$TMP/payload.json"
  set +e
  bash "$HOOK" < "$TMP/payload.json" 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

# run_pre_file <file-path> <prior-file> <fragment-file> [shape] — corpus cases.
run_pre_file() {
  local p="$1" priorfile="$2" fragfile="$3" shape="${4:-edit}" err key
  err="$TMP/stderr.$$"
  cp "$priorfile" "$p"
  key="new_string"; [ "$shape" = "write" ] && key="content"
  # Redirect, not a pipe — see the SIGPIPE note in run_pre.
  printf '{"tool_input":{"file_path":"%s","%s":%s}}' \
    "$p" "$key" "$(python3 -c 'import json,sys;print(json.dumps(open(sys.argv[1]).read()))' "$fragfile")" \
    > "$TMP/payload.json"
  set +e
  bash "$HOOK" < "$TMP/payload.json" 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

# Payload builders for the post-edit-document gates (#93). run_pre only ever sends a
# fragment; these send what Claude Code really sends: Edit's old_string and MultiEdit's
# edits[], with a tool_name (or, with tool "-", none).
cat > "$TMP/mkpayload.py" <<'PYMK'
import json, sys
tool, path, shape = sys.argv[1], sys.argv[2], sys.argv[3]
rest = sys.argv[4:]
if shape == "edit":
    ti = {"file_path": path, "old_string": rest[0], "new_string": rest[1]}
elif shape == "multi":
    ti = {"file_path": path, "edits": [{"old_string": rest[i], "new_string": rest[i + 1]}
                                       for i in range(0, len(rest), 2)]}
else:
    ti = {"file_path": path, "content": rest[0]}
d = {"tool_input": ti}
if tool != "-":
    d["tool_name"] = tool
print(json.dumps(d))
PYMK

_fire() {
  local err="$TMP/stderr.$$"
  set +e
  bash "$HOOK" < "$TMP/payload.json" 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

# run_edit <path> <prior> <old_string> <new_string> [tool_name|-]
run_edit() {
  local p="$1" prior="$2"
  printf '%b' "$prior" > "$p"
  python3 -I "$TMP/mkpayload.py" "${5:-Edit}" "$p" edit "$(printf '%b' "$3")" "$(printf '%b' "$4")" > "$TMP/payload.json"
  _fire
}

# run_multi <path> <prior> <old1> <new1> [<old2> <new2> ...]
run_multi() {
  local p="$1" prior="$2"; shift 2
  printf '%b' "$prior" > "$p"
  local args=() a
  for a in "$@"; do args+=("$(printf '%b' "$a")"); done
  python3 -I "$TMP/mkpayload.py" MultiEdit "$p" multi "${args[@]}" > "$TMP/payload.json"
  _fire
}

# run_write <path> <prior> <content> [tool_name|-]
run_write() {
  local p="$1" prior="$2"
  if [ -n "$prior" ]; then printf '%b' "$prior" > "$p"; else rm -f "$p"; fi
  python3 -I "$TMP/mkpayload.py" "${4:-Write}" "$p" write "$(printf '%b' "$3")" > "$TMP/payload.json"
  _fire
}

assert_exit0()   { [ "$LAST_RC" -eq 0 ] && pass "exit 0 — $1" || fail "exit $LAST_RC (must be 0) — $1: $LAST_MSG"; }
assert_blocked() { [ "$LAST_RC" -eq 2 ] && pass "exit 2 (blocked) — $1" || fail "exit $LAST_RC (must be 2) — $1"; }

D="$PLANS/p.md"

echo "=== The core contract: truthful passes, the lie blocks ==="

# Case 1 — truthful single-fragment transition.
run_pre "$D" 'Status: IN_PROGRESS\nTrack: agent\n' 'Status: EXECUTED\nFrom: IN_PROGRESS\n'
assert_exit0 "case 1: truthful IN_PROGRESS -> EXECUTED"

# Case 2 — THE LIE. This is issue #14's "Done when": the doc is at PLANNED, the
# write claims it came from IN_PROGRESS. PostToolUse cannot catch this (the edge
# IN_PROGRESS -> EXECUTED is legal); only a pre-write observer can.
run_pre "$D" 'Status: PLANNED\nTrack: agent\n' 'Status: EXECUTED\nFrom: IN_PROGRESS\n'
assert_blocked "case 2: declares From: IN_PROGRESS but doc is at PLANNED"
case "$LAST_MSG" in
  *"on disk"*PLANNED*) pass "case 2: message names the observed state" ;;
  *) fail "case 2: message must name the observed state — got: $LAST_MSG" ;;
esac

echo "=== The fragment rule: partial fragments pass untouched ==="

# Case 3 — Status: without From:. Was the fragment rule's pass; since #93 (P93-F1) a
# status MOVE must carry From: in the same write, so this rejects and names the line to
# add. The paired accept is case 10 (the same move with From:).
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\n'
assert_blocked "case 3: Status: move without From: is rejected (P93-F1)"
case "$LAST_MSG" in *"From: PLANNED"*) pass "case 3: message names From: PLANNED" ;; *) fail "case 3: message must name From: PLANNED — $LAST_MSG" ;; esac
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "case 3b: the same move with From: passes"

# Case 4 — the two-Edit Status:/Review: pair. plan_status_validate.sh:164 permits
# this by design, so the intermediate state is legal and must stay legal.
run_pre "$D" 'Status: PLANNED\n' 'Review: passed\n'
assert_exit0 "case 4: Review:-only Edit (the two-Edit pair)"

echo "=== Origin writes ==="

# Case 5 — no file on disk, no From: declared.
run_pre "$D" '' 'Status: RESEARCHED\nDescribes: current\n'
assert_exit0 "case 5: origin write with no From:"

# Case 6 — origin write DECLARING a prior state that never existed.
run_pre "$D" '' 'Status: PLANNED\nFrom: RESEARCHED\nDescribes: current\n'
assert_blocked "case 6: origin write declares From: RESEARCHED"
case "$LAST_MSG" in
  *"origin write declares a prior state"*) pass "case 6: message is the origin-From: one, not the Describes: one" ;;
  *) fail "case 6: wrong message — $LAST_MSG" ;;
esac

echo "=== Fenced content is not a declaration ==="

# Case 7 — a fenced example containing From: must not be read as declaring one.
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n\n```\nFrom: EXECUTED\n```\n'
assert_exit0 "case 7: From: inside a fence is not a declaration"
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\n\n```\nFrom: PLANNED\n```\n'
assert_blocked "case 7b: a fenced From: does not satisfy the same-write From: rule"

# Case 8 — the prior doc's real Status: follows a fenced decoy.
run_pre "$D" '```\nStatus: COMPLETE\n```\nStatus: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "case 8: fenced Status: in prior doc ignored, real one used"

echo "=== Tolerant field forms and both payload shapes ==="

# Case 9 — bold markers are the same declaration.
run_pre "$D" '**Status**: PLANNED\n' '**From**: PLANNED\n**Status**: REFINED\n'
assert_exit0 "case 9: bold **Status**: / **From**: forms"

# Case 10 — Write payload (.content) rather than Edit (.new_string). Step 2.
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n' write
assert_exit0 "case 10: Write payload shape (.content)"

# Case 10b — the lie must block through the Write shape too, or Step 2's
# coalescing is only half-verified.
run_pre "$D" 'Status: PLANNED\n' 'Status: EXECUTED\nFrom: IN_PROGRESS\n' write
assert_blocked "case 10b: the lie blocks through the Write shape"

echo "=== Path guard ==="

# Case 11 — a non-plan path is not this hook's business, even with a lying From:.
NONPLAN="$TMP/src-x.md"
run_pre "$NONPLAN" 'Status: PLANNED\n' 'Status: EXECUTED\nFrom: IN_PROGRESS\n'
assert_exit0 "case 11: non-plan path passes (path guard)"

echo "=== D10: the loop-back must survive ==="

# Case 12 — EXECUTED -> PLANNED is the edge the entire D10 measurement exists to
# count. A hook that rejected it would destroy the measurement rather than harden it.
run_edit "$D" 'Status: EXECUTED\n' 'Status: EXECUTED' 'Status: PLANNED\nFrom: EXECUTED\nReason: review found a gap\n'
assert_exit0 "case 12: EXECUTED -> PLANNED loop-back (D10), with a new Reason:"

echo "=== FA-001 regression: settled docs stay writable ==="

# Case 13 — a settled doc rewritten with its own unmodified front matter. `From:`
# persists after the write, so this pair is the RESTING STATE, not an event.
run_pre "$D" 'Status: COMPLETE\nFrom: EXECUTED\nReview: passed\n' \
             'Status: COMPLETE\nFrom: EXECUTED\nReview: passed\n'
assert_exit0 "case 13: settled doc restated verbatim (Edit)"

# Case 14 — same, as a Write payload. A full-file rewrite is the common shape here.
run_pre "$D" 'Status: COMPLETE\nFrom: EXECUTED\nReview: passed\n' \
             'Status: COMPLETE\nFrom: EXECUTED\nReview: passed\n' write
assert_exit0 "case 14: settled doc restated verbatim (Write)"

# Cases 15-16 — REAL corpus docs, not fixtures. These are the two docs that carry a
# persistent From:; both were false-rejected by the pre-revision logic.
#
# The corpus is a SEPARATE root from the hook. This file is vendored into every repo
# that carries the hook, but only some of those repos hold plan docs — the operator's
# `~/.claude` deliberately holds none. Defaulting the root to $REPO and hard-failing
# when it is absent would make the global copy permanently red for a corpus it is not
# supposed to have; skipping silently would restore the blind spot cases 15-16 exist
# to close. So: no corpus is an announced SKIP, an EMPTY corpus is a failure, and a
# corpus missing one of the two named docs is drift and still fails.
CORPUS_DIR="${PLAN_CORPUS_ROOT:-$REPO}/.claude/docs/plans"
CORPUS_A="$CORPUS_DIR/2026-08-14-gal-17-customer-segmentation.md"
CORPUS_B="$CORPUS_DIR/2026-08-14-orchestrator-design.md"

if [ ! -d "$CORPUS_DIR" ]; then
  echo "SKIP: cases 15-16 + corpus sweep — no plan corpus at $CORPUS_DIR"
  echo "      re-run with PLAN_CORPUS_ROOT=/path/to/a/repo to exercise them"
  CORPUS_DIR=""
fi

if [ -z "$CORPUS_DIR" ]; then
  :
elif [ -f "$CORPUS_A" ]; then
  head -12 "$CORPUS_A" > "$TMP/frag_a.md"
  run_pre_file "$D" "$CORPUS_A" "$TMP/frag_a.md"
  assert_exit0 "case 15: real gal-17 doc, own front matter as fragment"
else
  fail "case 15: corpus doc missing — $CORPUS_A"
fi

if [ -z "$CORPUS_DIR" ]; then
  :
elif [ -f "$CORPUS_B" ]; then
  head -12 "$CORPUS_B" > "$TMP/frag_b.md"
  run_pre_file "$D" "$CORPUS_B" "$TMP/frag_b.md"
  assert_exit0 "case 16: real orchestrator-design doc, own front matter as fragment"
else
  fail "case 16: corpus doc missing — $CORPUS_B"
fi

# Case 17 — branch ORDERING. The fragment declares a false From:, but Status: does
# not move, so no edge is asserted and there is nothing to catch. This is the one
# case that fails if the restatement branch is placed after the mismatch check.
run_pre "$D" 'Status: PLANNED\nFrom: RESEARCHED\n' 'Status: PLANNED\nFrom: EXECUTED\n'
assert_exit0 "case 17: false From: with no move (restatement precedes mismatch)"

echo "=== Whole-corpus sweep: no doc in the repo is false-rejected ==="

# The cheapest whole-system check, and the one that would have caught FA-001 with no
# reasoning at all. Every plan doc, fed its own front matter. Any block here is a
# false reject on a file already committed to the repo.
SWEPT=0
BLOCKED_DOCS=""
if [ -n "$CORPUS_DIR" ]; then
  for f in "$CORPUS_DIR"/*.md; do
    [ -f "$f" ] || continue
    head -12 "$f" > "$TMP/frag_sweep.md"
    run_pre_file "$D" "$f" "$TMP/frag_sweep.md"
    SWEPT=$(( SWEPT + 1 ))
    [ "$LAST_RC" -ne 0 ] && BLOCKED_DOCS="$BLOCKED_DOCS $(basename "$f")"
  done
fi
if [ -z "$CORPUS_DIR" ]; then
  :
elif [ "$SWEPT" -eq 0 ]; then
  # A corpus directory with no docs in it passes the loop trivially. That is the
  # vacuous green the sweep is least able to survive: it reads identically to
  # "every doc was checked" in the RESULT line.
  fail "corpus sweep: $CORPUS_DIR exists but holds no plan docs — sweep proved nothing"
elif [ -z "$BLOCKED_DOCS" ]; then
  pass "corpus sweep: $SWEPT docs, 0 false rejects"
else
  fail "corpus sweep: false-rejected —$BLOCKED_DOCS"
fi

echo "=== Step 7: LEGAL_EDGES drift between the two hooks ==="

# Open Question 5 accepted duplicating the table rather than sourcing a shared file
# (both hooks embed their Python as a heredoc; sharing means a third file in a
# permission-denied directory). That is only safe with a mechanical check, or the
# tables diverge the first time an edge is added and the error messages start
# disagreeing with the enforcement.
#
# Byte equality of the normalized block, not a semantic comparison: a divergence is
# a bug even if the two tables happen to describe the same set.
extract_edges() {
  sed -n '/^LEGAL_EDGES = {/,/^}/p' "$1" | tr -d ' \n'
}
a=$(extract_edges "$HOOKS/plan_status_validate.sh")
b=$(extract_edges "$HOOK")

# This hook deliberately does NOT carry LEGAL_EDGES: it never re-checks the edge
# (plan_status_validate.sh:215 owns that on the resulting file), so duplicating the
# table would be dead code that can drift. The drift test therefore asserts the
# table exists in exactly one place — which is a stronger guarantee than keeping
# two copies identical, and is why Open Question 5's concern does not apply.
if [ -n "$a" ]; then
  pass "drift: LEGAL_EDGES present in plan_status_validate.sh (the owner)"
else
  fail "drift: extractor found no LEGAL_EDGES in plan_status_validate.sh — sed range is wrong"
fi

if [ -z "$b" ]; then
  pass "drift: plan_transition_validate.sh carries no duplicate table (cannot diverge)"
else
  fail "drift: plan_transition_validate.sh now carries LEGAL_EDGES — two tables can diverge"
fi

echo "=== Malformed and conflicting documents (regression) ==="
# Every gap found in the first pass of this block has since been fixed and promoted to a
# counted assertion; a new unfixed gap should be added as a printed, uncounted KNOWN-GAP.

# run_raw <stdin-payload> — payloads that are not the usual shape.
run_raw() {
  local err="$TMP/stderr.$$"
  printf '%s' "$1" > "$TMP/payload.json"
  set +e
  bash "$HOOK" < "$TMP/payload.json" >/dev/null 2>"$err"
  LAST_RC=$?
  set -e
  LAST_MSG=$(cat "$err")
}

# -- Duplicate Status:/From: in the fragment: one header field, one line --------------------------
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nStatus: REFINED\nFrom: PLANNED\n'
assert_blocked "two identical Status: lines (one header field, one line)"
case "$LAST_MSG" in *"declared 2 times"*) pass "identical duplicate: message says so" ;; *) fail "identical duplicate message — $LAST_MSG" ;; esac

run_pre "$D" 'Status: PLANNED\n' 'Status: EXECUTED\nStatus: REFINED\nFrom: IN_PROGRESS\n'
assert_blocked "two conflicting Status: lines with a lying From:"

run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nStatus: COMPLETE\nFrom: PLANNED\n'
assert_blocked "two Status: lines, REFINED then COMPLETE"
case "$LAST_MSG" in *"conflicting values"*) pass "conflicting duplicate: message says conflicting" ;; *) fail "conflict message — $LAST_MSG" ;; esac

run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: READY\nFrom: PLANNED\n'
assert_blocked "two From: lines, first contradicts disk"

run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\nFrom: READY\n'
assert_blocked "two From: lines, truthful then lying"

run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\nFrom: PLANNED\n'
assert_blocked "two identical From: lines"

run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n\n## Notes\n**Status**: PLANNED -> READY\n'
assert_exit0 "a Status:-shaped line in the body, after a ## heading, is not a header duplicate"

# A duplicate inside a fence is an example, not a declaration.
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n\n```\nStatus: COMPLETE\nFrom: READY\n```\n'
assert_exit0 "a fenced second Status:/From: is not a duplicate"

# Duplicate Status: in the PRIOR doc: the first one is the observed state.
run_pre "$D" 'Status: PLANNED\nStatus: REFINED\n' 'Status: READY\nFrom: PLANNED\n'
assert_exit0 "prior doc with two Status: lines — first is the observed state"

# -- Case: the observed state must match exactly ---------------------------------------------
run_pre "$D" 'Status: planned\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_blocked "prior doc has a lowercase state, so From: PLANNED does not match disk"

# -- Casing: the fragment's tokens must be canonical, as in plan_status_validate.sh --------------
run_pre "$D" 'Status: PLANNED\n' 'Status: refined\nFrom: PLANNED\n'
assert_blocked "lowercase Status: in the fragment"
case "$LAST_MSG" in *"not a canonical state"*) pass "casing: message names the rule" ;; *) fail "casing message — $LAST_MSG" ;; esac
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: planned\n'
assert_blocked "lowercase From: in the fragment"
run_pre "$D" 'Status: PLANNED\n' 'Status: planned\n'
assert_blocked "lowercase Status: without From: (fragment rule does not excuse it)"
run_pre "$D" 'Status: PLANNED\n' 'Status: BOGUS\n'
assert_blocked "non-canonical Status: without From:"

# -- Quoted blocks are not declarations ----------------------------------------------------------
run_pre "$D" 'Status: PLANNED\n' '> Status: REFINED\n> From: EXECUTED\n'
assert_exit0 "quoted Status:/From: in the fragment is not a declaration"

run_pre "$D" '> Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_blocked "prior doc whose only Status: is quoted has no observed state (origin)"

run_pre "$D" '> Status: COMPLETE\nStatus: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "a quoted Status: before the real one does not become the observed state"

# -- CRLF -----------------------------------------------------------------------------------------
run_pre "$D" 'Status: PLANNED\r\n' 'Status: REFINED\r\nFrom: PLANNED\r\n'
assert_exit0 "CRLF prior doc and fragment, truthful"

run_pre "$D" 'Status: PLANNED\r\n' 'Status: EXECUTED\r\nFrom: IN_PROGRESS\r\n'
assert_blocked "CRLF, lying From: still blocks"

# -- Leading BOM ----------------------------------------------------------------------------------
# A BOM on line 1 hides that line from the field scan. On the prior doc that turns a
# settled doc into an "origin" (false reject); on the fragment it hides the whole
# declaration (a lying write passes). Both are wrong.
run_pre "$D" '\xef\xbb\xbfStatus: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "BOM on the prior doc: truthful From: is not rejected as an origin write"

run_pre "$D" 'Status: PLANNED\n' '\xef\xbb\xbfStatus: EXECUTED\nFrom: IN_PROGRESS\n' write
assert_blocked "BOM at the start of the fragment no longer hides a lying From:"
run_pre "$D" '\xef\xbb\xbfStatus: PLANNED\nDescribes: current\n' '\xef\xbb\xbfStatus: REFINED\nFrom: PLANNED\n' write
assert_exit0 "BOM on both prior doc and fragment, truthful"
run_pre "$D" '' '\xef\xbb\xbf# Plan\n\nStatus: PLANNED\nDescribes: current\n' write
assert_exit0 "BOM on a new doc: Describes: still found"

# -- Invalid UTF-8 in the prior doc is only observed, never a reason to block ------------------
run_pre "$D" 'Status: PLANNED\n\xff\xfe\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "invalid bytes in the prior doc: the observed Status: still read (a whole-file Write can repair it)"

# -- Status/From: after a heading rather than in the header ---------------------------------------
# No header concept: the whole unfenced text is scanned, matching plan_status_validate.sh.
run_pre "$D" 'Status: PLANNED\n' '## Section\nStatus: REFINED\nFrom: EXECUTED\n'
assert_blocked "declaration under a heading is still checked"

run_pre "$D" '# Plan\n\n## Section\nStatus: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "prior doc whose Status: sits under a heading is still the observed state"

# -- Empty inputs ------------------------------------------------------------------------------------
run_pre "$D" 'Status: PLANNED\n' ''
assert_exit0 "empty fragment"

: > "$TMP/empty.md"
printf 'Status: PLANNED\nFrom: RESEARCHED\nDescribes: current\n' > "$TMP/frag_origin.md"
run_pre_file "$D" "$TMP/empty.md" "$TMP/frag_origin.md" write
assert_blocked "origin write onto an EMPTY existing file declares From:"

# -- Origin writes ---------------------------------------------------------------------------------------
run_pre "$D" '# Plan\n\nprose only\n' 'Status: PLANNED\nFrom: RESEARCHED\nDescribes: current\n' write
assert_blocked "doc exists but has no Status: — From: is a claim about a state that never was"

run_pre "$D" '' 'Status: RESEARCH\nFrom: RESEARCH\nDescribes: current\n' write
assert_blocked "origin write with From: equal to its own Status"

# Deliberate, documented in the fragment-rule comment: From: without Status: is not an edge.
run_pre "$D" '' 'From: PLANNED\nDescribes: current\n' write
assert_exit0 "From:-only fragment on an origin write (fragment rule: not an edge)"

# -- Describes: only an ORIGIN write must carry it ---------------------------------------------
# An existing doc being edited is not checked (about 60 plans predate the rule).
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "existing doc without Describes: edited (truthful transition) passes"
run_pre "$D" 'Status: PLANNED\n' 'Some prose edit\n'
assert_exit0 "existing doc without Describes: gets a prose edit"
run_pre "$D" '' 'Status: PLANNED\n' write
assert_blocked "new doc without Describes: is blocked"
case "$LAST_MSG" in *"Describes:"*) pass "new doc: message names Describes:" ;; *) fail "Describes message — $LAST_MSG" ;; esac
run_pre "$D" '' '# Plan\n\nno header at all\n' write
assert_blocked "new doc with no header at all is blocked"
run_pre "$D" '' 'Status: PLANNED\nDescribes: current\n' write
assert_exit0 "new doc with Describes: current passes"
run_pre "$D" '' 'Status: PLANNED\nDescribes: partly (steps 3-4 differ)\n' write
assert_exit0 "new doc with Describes: partly (...) passes"
run_pre "$D" '' '**Status**: PLANNED\n**Describes**: historical\n' write
assert_exit0 "new doc with bold Describes: historical passes"
run_pre "$D" '' 'Status: PLANNED\nDescribes: nonsense\n' write
assert_blocked "new doc with an invalid Describes: value is blocked"
run_pre "$D" '' 'Status: PLANNED\nDescribes:\n' write
assert_blocked "new doc with an empty Describes: is blocked"
run_pre "$D" '' 'Status: PLANNED\n\n```\nDescribes: current\n```\n' write
assert_blocked "a fenced Describes: does not count"
run_pre "$D" '# Plan\n\nprose only\n' 'Status: PLANNED\n' write
assert_blocked "existing doc with no Status: being given one (origin) needs Describes:"
run_pre "$D" '# Plan\nDescribes: current\n' 'Status: PLANNED\n'
assert_exit0 "origin Edit: Describes: already in the prior doc counts"
run_pre "$D" '# Plan\n\nprose only\n' 'more prose, no Status\n'
assert_exit0 "existing Status-less doc, prose edit: not an origin write, not checked"

# -- The two parsers split lines differently -----------------------------------------------------------------
# This hook uses str.splitlines(), which also breaks on \x0b \x0c \x1c-\x1e \x85 \u2028
# \u2029; plan_status_validate.sh reads with readlines(), which breaks only on \n and \r.
# So a form feed mid-line makes this hook see a `From:` the other hook never sees.
# Since #93 a move with no From: line is rejected with "needs From:"; a From: line the
# hook wrongly saw (From: EXECUTED over a PLANNED doc) would say "contradicts the doc on
# disk" instead, so the message tells the two apart.
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nnote\x0cFrom: EXECUTED\n'
assert_blocked "form feed mid-line does not create a From: line (same split as the status hook)"
case "$LAST_MSG" in *"needs From"*) pass "form feed: the hook saw no From: line" ;; *) fail "form feed: wrong message — $LAST_MSG" ;; esac
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nnote\xc2\x85From: EXECUTED\nx\xe2\x80\xa8From: EXECUTED\ny\x0bFrom: EXECUTED\n'
assert_blocked "\\x85, \\u2028 and \\x0b mid-line do not create lines either"
case "$LAST_MSG" in *"needs From"*) pass "stray separators: the hook saw no From: line" ;; *) fail "stray separators: wrong message — $LAST_MSG" ;; esac
run_pre "$D" 'Status: PLANNED\n' 'Status: REFINED\nFrom: PLANNED\n'
assert_exit0 "control: the same header without the stray characters"

# -- Hook payloads that are not the usual shape ------------------------------------------------------------------
run_raw ''
assert_blocked "empty stdin payload (pre-write: cannot tell the file, so block)"
run_raw '   '
assert_blocked "whitespace-only stdin payload"
run_raw '{"tool_input":{}}'
assert_exit0 "payload with no file_path"
run_raw "{\"tool_input\":{\"new_string\":\"Status: EXECUTED\\nFrom: IN_PROGRESS\\n\"}}"
assert_exit0 "payload with a fragment but no file_path"
run_raw "{\"tool_input\":{\"file_path\":\"$D\"}}"
assert_exit0 "plan path with no fragment at all"
run_raw 'null'
assert_exit0 "JSON null payload"
run_raw 'this is not json'
assert_blocked "payload that is not JSON"
case "$LAST_MSG" in *"not readable JSON"*) pass "non-JSON payload: message says why" ;; *) fail "non-JSON message — $LAST_MSG" ;; esac
run_raw '42'
assert_blocked "JSON scalar payload (no tool_input to read)"
run_raw '{"tool_input":'
assert_blocked "truncated JSON payload"
run_raw "{\"tool_input\":{\"file_path\":\"$TMP/not-a-plan.md\",\"new_string\":\"Status: BOGUS\"}}"
assert_exit0 "valid JSON for a file that is not a plan doc still passes silently"

echo "=== A validator that cannot run blocks ==="
# Only an explicit success code is a pass. A directory at the plan path makes the
# embedded Python crash (exit 1); the shell must block, name the file, and say why.
mkdir -p "$PLANS/dir.md"
run_raw "{\"tool_input\":{\"file_path\":\"$PLANS/dir.md\",\"new_string\":\"Status: PLANNED\\n\"}}"
assert_blocked "python crash (plan path is a directory)"
case "$LAST_MSG" in
  *"could not run"*"dir.md"*) pass "crash: message says the validator could not run and names the file" ;;
  *) fail "crash message — $LAST_MSG" ;;
esac
rmdir "$PLANS/dir.md"

# A hook copied without plan_header.py must fail closed, not open.
NOHELPER="$TMP/nohelper"
mkdir -p "$NOHELPER"
cp "$HOOKS/plan_transition_validate.sh" "$HOOKS/lib.sh" "$NOHELPER/"
printf '{"tool_input":{"file_path":"%s","new_string":"Status: PLANNED\\n"}}' "$D" > "$TMP/payload.json"
set +e
bash "$NOHELPER/plan_transition_validate.sh" < "$TMP/payload.json" 2>"$TMP/stderr.$$"
LAST_RC=$?
set -e
LAST_MSG=$(cat "$TMP/stderr.$$")
assert_blocked "hook installed without plan_header.py"
case "$LAST_MSG" in *"could not run"*) pass "missing helper: message says the validator could not run" ;; *) fail "missing helper message — $LAST_MSG" ;; esac

# A whole-file Write of a large plan doc must not hang the hook. The empty-payload
# check once stripped whitespace with `${var//[[:space:]]/}`, which is quadratic on
# macOS bash 3.2: 27 s for an 8 KB payload (2026-12-23). 40 KB of prose, 10 s bound.
python3 - "$D" > "$TMP/big.json" <<'PYBIG'
import json, sys
print(json.dumps({"tool_input": {"file_path": sys.argv[1], "content": "Status: PLANNED\n" + "plain prose line\n" * 2500}}))
PYBIG
SECONDS=0
set +e
bash "$HOOKS/plan_transition_validate.sh" < "$TMP/big.json" 2>"$TMP/stderr.$$"
LAST_RC=$?
set -e
LAST_MSG=$(cat "$TMP/stderr.$$")
assert_exit0 "40 KB Write payload passes"
[ "$SECONDS" -le 10 ] && pass "40 KB Write payload handled in ${SECONDS}s (bound 10s)" || fail "40 KB Write payload took ${SECONDS}s (bound 10s)"

echo "=== #93: a status move needs From: in the same write (P93-F1) ==="
# The golden case: a Status-only Edit PLANNED -> COMPLETE with no From: used to skip every
# edge check (the status hook runs the table only when From: is present).
run_edit "$D" 'Status: PLANNED\n' 'Status: PLANNED' 'Status: COMPLETE'
assert_blocked "Status-only PLANNED -> COMPLETE with no From: (golden)"
case "$LAST_MSG" in *"From: PLANNED"*) pass "golden: message names the From: PLANNED to add" ;; *) fail "golden: message must name From: PLANNED — $LAST_MSG" ;; esac
run_edit "$D" 'Status: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n' 'Status: EXECUTED' 'Status: COMPLETE\nFrom: EXECUTED'
assert_exit0 "paired accept: the same move with From: EXECUTED over an EXECUTED prior"
run_edit "$D" 'Status: PLANNED\n' 'Status: PLANNED' 'Status: PLANNED'
assert_exit0 "a settled doc restated with no From: and unchanged Status: is no move"
run_edit "$D" 'Status: RESEARCH\n' 'Status: RESEARCH' 'Status: RESEARCHED'
assert_blocked "Status-only RESEARCH -> RESEARCHED rejects"
run_multi "$D" 'Status: RESEARCH\n' 'Status: RESEARCH' 'Status: RESEARCHED'
assert_blocked "a MultiEdit moving Status: with no From: rejects"
case "$LAST_MSG" in *"From: RESEARCH"*) pass "MultiEdit: message names From: RESEARCH" ;; *) fail "MultiEdit From-less message — $LAST_MSG" ;; esac

echo "=== #93: gates read the post-edit document (CL-1) ==="
HDR='Status: EXECUTED\nDate: 2026-12-26\nReview: passed\nReview-ref: self\n'
STEPS2='\n## Steps\n#### Step 1: a\n#### Step 2: b\n'
LOG2='\n## Execution log\n### Step 1 ✓ DONE — 2026-12-26\n### Step 2 ✓ DONE — 2026-12-26\n'
FULL="${HDR}${STEPS2}${LOG2}"
TO_COMPLETE='Status: COMPLETE\nFrom: EXECUTED'

run_edit "$D" "$FULL" 'Status: EXECUTED' "$TO_COMPLETE"
assert_exit0 "an Edit that only adds Status: COMPLETE and From: over a fully marked prior passes"

# An Edit that deletes a mark while setting COMPLETE: old_string spans the doc.
OLD_ALL="${FULL}"
NEW_NO2='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\nReview-ref: self\n'"${STEPS2}"'\n## Execution log\n### Step 1 ✓ DONE — 2026-12-26\n'
run_edit "$D" "$FULL" "$OLD_ALL" "$NEW_NO2"
assert_blocked "an Edit that deletes Step 2 ✓ DONE while setting COMPLETE rejects"
case "$LAST_MSG" in *"step marks are incomplete"*"2"*) pass "deleted mark: names Step 2" ;; *) fail "deleted mark message — $LAST_MSG" ;; esac

NEW_NOREF='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\n'"${STEPS2}${LOG2}"
run_edit "$D" "$FULL" "$OLD_ALL" "$NEW_NOREF"
assert_blocked "an Edit that deletes Review-ref: while setting COMPLETE rejects"
case "$LAST_MSG" in *"Review-ref"*) pass "deleted ref: message names Review-ref" ;; *) fail "deleted ref message — $LAST_MSG" ;; esac

run_multi "$D" "$FULL" 'Status: EXECUTED' "$TO_COMPLETE" '### Step 2 ✓ DONE — 2026-12-26' ''
assert_blocked "a MultiEdit that sets COMPLETE in edit 1 and deletes a mark in edit 2 rejects"
run_multi "$D" "$FULL" 'Status: EXECUTED' "$TO_COMPLETE"
assert_exit0 "a MultiEdit that adds Status: COMPLETE and From: EXECUTED over a fully marked prior passes"

run_edit "$D" "$FULL" 'Status: NOT_IN_THE_DOC' "$TO_COMPLETE"
assert_blocked "an Edit whose old_string is not in the doc rejects (fail closed)"
run_edit "$D" "${FULL}"'\n## Notes\nStatus: EXECUTED\n' 'Status: EXECUTED' "$TO_COMPLETE"
assert_blocked "an Edit whose old_string occurs twice rejects (fail closed)"
case "$LAST_MSG" in *"exactly once"*) pass "ambiguous old_string: message says exactly once" ;; *) fail "ambiguous old_string message — $LAST_MSG" ;; esac

CONTENT_STRIPPED='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\nReview-ref: self\n'"${STEPS2}"
run_write "$D" "$FULL" "$CONTENT_STRIPPED"
assert_blocked "a Write that strips all marks rejects even though the prior had them (FA-008)"
run_write "$D" "$FULL" 'Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\n'"${STEPS2}${LOG2}"
assert_blocked "a Write that strips Review-ref: rejects"
run_write "$D" "$FULL" 'Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\nReview-ref: self\n'"${STEPS2}${LOG2}"
assert_exit0 "a Write that keeps marks and the ref passes"

echo "=== #93: tool_name inference (CL-2c) ==="
run_write "$D" "$FULL" 'Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\nReview-ref: self\n'"${STEPS2}${LOG2}" -
assert_exit0 "no tool_name, content present: behaves as Write"
run_write "$D" "$FULL" "$CONTENT_STRIPPED" -
assert_blocked "no tool_name, content present: a stripped Write still rejects"
run_edit "$D" "$FULL" 'Status: EXECUTED' "$TO_COMPLETE" -
assert_exit0 "no tool_name, only old_string: behaves as Edit"
run_edit "$D" "$FULL" 'Status: NOT_IN_THE_DOC' "$TO_COMPLETE" -
assert_blocked "no tool_name, only old_string: a missing old_string still rejects"
printf '%b' "$FULL" > "$D"
run_raw "{\"tool_input\":{\"file_path\":\"$D\",\"new_string\":\"Status: COMPLETE\\nFrom: EXECUTED\\n\"}}"
assert_blocked "no tool_name, no content, no old_string, no edits, and a gate to run: fail closed"
case "$LAST_MSG" in *"cannot tell which tool wrote"*"write blocked"*) pass "(g): message says it cannot tell which tool wrote the doc" ;; *) fail "(g) message — $LAST_MSG" ;; esac
run_edit "$D" "$FULL" 'Status: EXECUTED' "$TO_COMPLETE" Bash
assert_blocked "an unexpected tool name on a plan doc rejects when a gate has to run"

echo "=== #93: step marks gate a move into COMPLETE ==="
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n'
# probe <label> <pass|reject> <body> [expected substring in the rejection]
probe() {
  local label="$1" expect="$2" body="$3" want="${4:-}"
  run_write "$D" 'Status: EXECUTED\n' "${PROBE_HDR}${body}"
  if [ "$expect" = pass ]; then
    assert_exit0 "marks: $label"
  else
    assert_blocked "marks: $label"
    if [ -n "$want" ]; then
      case "$LAST_MSG" in *"$want"*) pass "marks: $label — message has '$want'" ;; *) fail "marks: $label — message lacks '$want': $LAST_MSG" ;; esac
    fi
  fi
}
STEPS3="${STEPS2}"'#### Step 3: c\n'
probe "no step headings and no marks (light header)" pass '\n## Notes\nprose\n'
probe "all steps marked" pass "${STEPS2}${LOG2}"
probe "headings with zero marks" reject "${STEPS2}" "step marks are incomplete"
probe "### Step 1: heading with zero marks (P93-F3)" reject '\n## Plan\n### Step 1: a\n' "step marks are incomplete"
probe "#### Step 0 ✓ DONE — heading is its own mark" pass '\n## Steps\n#### Step 0 ✓ DONE — 2026-12-26\n'
probe "2 of 3 marked names the third" reject "${STEPS3}"'\n## Execution log\n### Step 1 ✓ DONE — d\n### Step 2 ✓ DONE — d\n' "step(s) 3"
probe "2 marked + 1 SKIPPED with a reason" pass "${STEPS3}"'\n## Execution log\n### Step 1 ✓ DONE — d\n### Step 2 ✓ DONE — d\nStep 3 SKIPPED: waits on sign-off\n'
probe "SKIPPED: with no reason" reject "${STEPS3}"'\n## Execution log\n### Step 1 ✓ DONE — d\n### Step 2 ✓ DONE — d\nStep 3 SKIPPED:\n' "step(s) 3"
probe "a Step 2 ✓ DONE inside a code fence does not count" reject "${STEPS2}"'\n## Execution log\n### Step 1 ✓ DONE — d\n```\n### Step 2 ✓ DONE — d\n```\n' "step(s) 2"
probe "### Step 2 HELD is not a mark" reject "${STEPS2}"'\n## Execution log\n### Step 1 DONE - d\n### Step 2 HELD\n' "step(s) 2"
probe "a bare DONE after the id marks (corpus shape)" pass "${STEPS2}"'\n## Execution log\n### Step 1 DONE - d\n### Step 2 DONE - d\n'
probe "Steps 1-2 ✓ DONE range alone marks both" pass "${STEPS2}"'\nSteps 1-2 ✓ DONE — 2026-12-26\n'
probe "Steps 1-3 done marks a #### Step 2b:" pass '\n## Steps\n#### Step 2b: x\n\nSteps 1-3 done in order\n'
probe "### Steps then ### Step 1:/### Step 2: with only Step 1 marked" reject '\n### Steps\n### Step 1: a\n### Step 2: b\n\n## Execution log\n### Step 1 ✓ DONE — d\n' "step(s) 2"
probe "- **Step 1** ✓ DONE marks" pass '\n## Steps\n#### Step 1: a\n\n- **Step 1** ✓ DONE\n'
probe "#### Step 1: a ✓ DONE — d marks itself" pass '\n## Steps\n#### Step 1: a ✓ DONE — d\n'
probe "#### Step 4: Ship DONE gate does not mark itself" reject '\n## Steps\n#### Step 4: Ship DONE gate\n' "step(s) 4"
probe "Step 2 HELD — until DONE does not mark" reject "${STEPS2}"'\n## Execution log\n### Step 1 ✓ DONE — d\nStep 2 HELD — until DONE\n' "step(s) 2"
probe "Step 2 HELD beats Steps 1-2 ✓ DONE" reject "${STEPS2}"'\nSteps 1-2 ✓ DONE — d\nStep 2 HELD\n' "step(s) 2"
probe "no Steps section, ## Step 1: heading and Step 1 SKIPPED: reason" pass '\n## Step 1: a\nStep 1 SKIPPED: reason\n'
probe "## Next step / ## Single Step review / ## Step back are not step headings" pass '\n## Next step\nx\n## Single Step review\nx\n## Step back\nx\n'

# The Execution-log marks of a real corpus shape: steps under ### Steps, marks under
# ## Execution log, Step 2's mark missing.
probe "#### steps under ### Steps with Execution-log marks, all present" pass '\n### Steps\n#### Step 1: a\n#### Step 2: b\n\n## Execution log\n### Step 1 DONE - d\n### Step 2 ✓ DONE — d\n'
probe "the same with Step 2's mark missing names Step 2" reject '\n### Steps\n#### Step 1: a\n#### Step 2: b\n\n## Execution log\n### Step 1 DONE - d\n' "step(s) 2"

# Review-ref is a header-field read: a body line does not count.
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\n'
probe "a Review-ref: line in the body does not satisfy the gate" reject '\n## Notes\nReview-ref: self\n' "Review-ref"
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n'

# Legacy exemption (P93-F2): the step rule only, by Date:.
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-25\nReview-ref: self\n'
probe "a plan dated before the gate landed, headings and zero marks, passes the step rule" pass "${STEPS2}"
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n'
probe "the same plan dated on the landing date rejects" reject "${STEPS2}" "step marks are incomplete"
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nReview-ref: self\n'
probe "the same plan with no Date: rejects" reject "${STEPS2}" "step marks are incomplete"
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: someday\nReview-ref: self\n'
probe "the same plan with an unparseable Date: rejects" reject "${STEPS2}" "step marks are incomplete"
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n'

# A settled, already-COMPLETE plan restated with its Status unchanged is no move.
run_edit "$D" 'Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview: passed\n'"${STEPS2}"'\nStep 1 ✓ DONE\n' 'Review: passed' 'Review: passed'
assert_exit0 "restating an already-COMPLETE partly marked plan (Status unchanged) passes"

echo "=== #93: Review-ref on COMPLETE ==="
mkdir -p "$TMP/notes"; : > "$TMP/notes/review.md"
refprobe() { # label expect ref-line
  PROBE_HDR="Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\n$3"
  probe "Review-ref: $1" "$2" '\n## Notes\nprose\n' "${4:-}"
}
refprobe "none" reject '' "Review-ref"
refprobe "self" pass 'Review-ref: self\n'
refprobe "an existing path" pass 'Review-ref: notes/review.md\n'
refprobe "a missing path" reject 'Review-ref: notes/nope.md\n' "does not exist"
refprobe "a run id" pass 'Review-ref: run-2026-12-26-abc\n'
refprobe "two tokens" reject 'Review-ref: self and more\n' "one token"
PROBE_HDR='Status: COMPLETE\nFrom: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n'

echo "=== #93: Reason on EXECUTED -> PLANNED ==="
run_edit "$D" 'Status: EXECUTED\n' 'Status: EXECUTED' 'Status: PLANNED\nFrom: EXECUTED'
assert_blocked "EXECUTED -> PLANNED with no Reason: rejects"
case "$LAST_MSG" in *"Reason:"*) pass "no Reason: message names Reason:" ;; *) fail "no Reason message — $LAST_MSG" ;; esac
run_edit "$D" 'Status: EXECUTED\n' 'Status: EXECUTED' 'Status: PLANNED\nFrom: EXECUTED\nReason: review found a gap'
assert_exit0 "EXECUTED -> PLANNED with a new Reason: passes"
run_edit "$D" 'Status: EXECUTED\nReason: first loop-back\n' 'Status: EXECUTED' 'Status: PLANNED\nFrom: EXECUTED'
assert_blocked "a Reason: already on disk and not added by the edit rejects (stale Reason)"
run_edit "$D" 'Status: EXECUTED\nReason: first loop-back\n' 'Status: EXECUTED' 'Status: PLANNED\nFrom: EXECUTED\nReason: second loop-back'
assert_exit0 "a second loop-back with its own new Reason: passes"
run_edit "$D" 'Status: EXECUTED\n' 'Status: EXECUTED' 'Status: PLANNED\nReason: x'
assert_blocked "EXECUTED -> PLANNED with Reason: but no From: is rejected by the From rule"
case "$LAST_MSG" in *"needs From"*) pass "no From: is rejected by the same-write rule, not the Reason gate" ;; *) fail "no-From message — $LAST_MSG" ;; esac
run_edit "$D" 'Status: PLANNED\n' 'Status: PLANNED' 'Status: REFINED\nFrom: PLANNED'
assert_exit0 "a move that is not EXECUTED -> PLANNED needs no Reason:"

echo "=== #93: Status removal (FA-007, P93-F6) ==="
run_edit "$D" 'Status: PLANNED\nDate: 2026-12-26\n\n## Body\nx\n' 'Status: PLANNED\nDate: 2026-12-26' 'Date: 2026-12-26'
assert_blocked "an Edit whose old_string has the header Status: and whose new_string has none is blocked"
case "$LAST_MSG" in *"remove the Status"*) pass "removal: message says so" ;; *) fail "removal message — $LAST_MSG" ;; esac
run_edit "$D" 'Status: PLANNED\n\n## Body\nx\n' 'Status: PLANNED' ''
assert_blocked "an Edit with an EMPTY new_string that deletes Status: is blocked (before the empty-fragment exit)"
run_multi "$D" 'Status: PLANNED\nDate: 2026-12-26\n' 'Status: PLANNED' '' 'Date: 2026-12-26' 'Date: 2026-12-27'
assert_blocked "a MultiEdit that deletes the Status: line is blocked"
run_write "$D" 'Status: PLANNED\n' ''
assert_blocked "a Write of empty content over a doc with Status: is blocked"
run_write "$D" 'Status: PLANNED\n' '# Plan\n\nprose only\n'
assert_blocked "a Write of Status-less content over a doc with Status: is blocked"
run_write "$D" 'Status: PLANNED\n' 'Status: PLANNED\n\nmore\n'
assert_exit0 "control: a Write that keeps Status: passes"
run_edit "$D" 'Status: PLANNED\n\n## Body\nThe Status: line is described here.\n' 'The Status: line is described here.' 'Reworded body prose.'
assert_exit0 "an Edit of body prose containing Status: mid-line passes"
run_edit "$D" 'Status: PLANNED\nFrom: RESEARCHED\n' 'Status: PLANNED' 'Status: PLANNED'
assert_exit0 "an Edit that re-supplies Status: (old and new both carry it) is not a removal"
run_edit "$D" 'Status: PLANNED\n\n## Body\nStatus: x\n' 'Status: x' 'gone'
assert_exit0 "a body line that merely looks like Status: is not a candidate"

echo "=== #93: MultiEdit reaches the hooks (CL-2) ==="
SETTINGS="$REPO/.claude/settings.json"
if [ -f "$SETTINGS" ]; then
  pre_m=$(jq -r '.hooks.PreToolUse[] | select(any(.hooks[]; .command | endswith("plan_transition_validate.sh"))) | .matcher' "$SETTINGS")
  post_m=$(jq -r '.hooks.PostToolUse[] | select(any(.hooks[]; .command | endswith("plan_status_validate.sh"))) | .matcher' "$SETTINGS")
  case "$pre_m" in *MultiEdit*) pass "settings.json: plan_transition_validate.sh matcher ($pre_m) covers MultiEdit" ;; *) fail "settings.json: PreToolUse matcher for plan_transition_validate.sh is '$pre_m'" ;; esac
  case "$post_m" in *MultiEdit*) pass "settings.json: plan_status_validate.sh matcher ($post_m) covers MultiEdit" ;; *) fail "settings.json: PostToolUse matcher for plan_status_validate.sh is '$post_m'" ;; esac
  # The other PostToolUse hooks on the old shared entry stay on Write|Edit.
  others=$(jq -r '.hooks.PostToolUse[] | select(any(.hooks[]; .command | endswith("docs_hygiene.sh"))) | .matcher' "$SETTINGS")
  [ "$others" = "Write|Edit" ] && pass "settings.json: docs_hygiene.sh stays on Write|Edit" || fail "settings.json: docs_hygiene.sh matcher changed to '$others'"
else
  echo "SKIP: settings.json checks — no $SETTINGS"
fi

echo "=== #93: writers emit From: in the same Edit as Status: (Step 3 (b)) ==="
for sk in proto-plan proto-research proto-refine proto-execute; do
  f="$REPO/.claude/skills/$sk/SKILL.md"
  if [ ! -f "$f" ]; then echo "SKIP: $sk text test — no $f"; continue; fi
  grep -qF 'in the same Edit as `Status:`' "$f" && pass "$sk/SKILL.md says From: goes in the same Edit as Status:" || fail "$sk/SKILL.md lacks the same-Edit From: rule"
done
f="$REPO/.claude/skills/proto-plan/SKILL.md"
if [ -f "$f" ]; then
  sed -n '/^### Normal exit/,/^2\. /p' "$f" | grep -q 'Reason:' && pass "proto-plan Normal exit mentions Reason:" || fail "proto-plan Normal exit does not mention Reason:"
  sed -n '/^### Normal exit/,/^2\. /p' "$f" | grep -q 'From:' && pass "proto-plan Normal exit mentions From:" || fail "proto-plan Normal exit does not mention From:"
fi
f="$REPO/.claude/skills/proto-review/SKILL.md"
if [ -f "$f" ]; then
  sed -n '/resolution path/,/Write all five lines/p' "$f" | grep -q '^Review-ref: self' && pass "proto-review resolve block writes Review-ref:" || fail "proto-review resolve block lacks Review-ref:"
fi

echo "=== #93: simulated EXECUTED -> COMPLETE corpus sweep (FA-002) ==="
# A restatement sweep exits at `to == observed` before any gate and proves nothing. This
# one builds, for every COMPLETE plan, a temp copy at EXECUTED (header Status: line
# replaced in Python, From: lines dropped) and sends the hook a real Edit payload. The
# temp tree contains /.claude/docs/plans/ (else the hook exits at its path guard and every
# plan "passes"), the ledger and telemetry go to the temp dir, every COMPLETE plan must be
# processed, a positive control must reject, and a reject must name a gate reason.
if [ -n "${CORPUS_DIR:-}" ] && [ -d "$CORPUS_DIR" ]; then
  sweep_out=$(python3 -I - "$CORPUS_DIR" "$HOOK" "$HOOKS" "$TMP" <<'PYSW'
import json, os, re, subprocess, sys, pathlib
corpus, hook, hooks, tmp = (pathlib.Path(a) for a in sys.argv[1:5])
sys.path.insert(0, str(hooks))
import plan_header as ph
tplans = tmp / "sweep" / ".claude" / "docs" / "plans"
tplans.mkdir(parents=True, exist_ok=True)
env = dict(os.environ, GALACTUS_TRANSITION_LOG=str(tmp / "sweep.jsonl"), CLAUDE_TELEMETRY_DIR=str(tmp))
HEAD = re.compile(r"^ {0,3}#{2,6}[ \t]")

def status_idx(lines):
    for i, ln in enumerate(lines):
        if HEAD.match(ln):
            return None
        if ln.startswith("Status:"):
            return i

def fire(name, prior, old, new):
    p = tplans / name
    assert "/.claude/docs/plans/" in str(p)
    p.write_text(prior)
    payload = {"tool_name": "Edit", "tool_input": {"file_path": str(p), "old_string": old, "new_string": new}}
    r = subprocess.run(["bash", str(hook)], input=json.dumps(payload), capture_output=True, text=True, env=env)
    return r.returncode, r.stderr

complete = []
for f in sorted(corpus.glob("*.md")):
    ls = f.read_text(errors="replace").split("\n")
    i = status_idx(ls)
    if i is not None and re.match(r"^Status:\s*COMPLETE\b", ls[i]):
        complete.append(f)
processed = stray = 0
for f in complete:
    ls = [l for l in f.read_text(errors="replace").split("\n") if not l.startswith("From:")]
    i = status_idx(ls)
    ls[i] = "Status: EXECUTED"
    prior = "\n".join(ls)
    old, new = "Status: EXECUTED\n", "Status: COMPLETE\nFrom: EXECUTED\n"
    if prior.count(old) != 1:
        old = old + ls[i + 1] + "\n"
        new = new + ls[i + 1] + "\n"
    assert prior.count(old) == 1, f.name
    rc, err = fire(f.name, prior, old, new)
    processed += 1
    if rc != 0 and "step marks are incomplete" not in err and "Review-ref:" not in err:
        stray += 1
        print("STRAY", f.name, err[:160])
ctl = "Status: EXECUTED\nDate: 2026-12-26\nReview-ref: self\n\n## Steps\n#### Step 1: a\n"
rc, err = fire("ctl.md", ctl, "Status: EXECUTED\n", "Status: COMPLETE\nFrom: EXECUTED\n")
print(f"processed={processed} of={len(complete)} stray={stray} control={int(rc == 2 and 'step marks are incomplete' in err)}")
# Corpus plans with the exemption off (CL-3): marks outside the Steps section are found.
for name, want in (("2026-12-26-pin-framework-behaviour", []), ("2026-12-26-reliability-contract", ["3"])):
    fs = list(corpus.glob(name + "*.md"))
    if fs:
        steps, un = ph.step_mark_issues(ph.unfenced(ph.split_lines(fs[0].read_text(errors="replace"))))
        print(f"corpus {name} {int(un == want)}")
PYSW
)
  echo "$sweep_out" | sed 's/^/    /'
  case "$sweep_out" in *STRAY*) fail "sweep: a COMPLETE plan was rejected for a reason that is not a gate" ;; *) pass "sweep: every reject names a gate reason" ;; esac
  n_done=$(sed -n 's/^processed=\([0-9]*\) of=\([0-9]*\).*/\1 \2/p' <<<"$sweep_out")
  set -- $n_done
  [ "${1:-0}" -gt 0 ] && [ "${1:-0}" = "${2:-x}" ] && pass "sweep: processed all $1 COMPLETE plans" || fail "sweep: processed '${n_done:-none}' (must be all, and > 0)"
  case "$sweep_out" in *"control=1"*) pass "sweep: the positive control rejects" ;; *) fail "sweep: the positive control did not reject, the sweep is invalid" ;; esac
  case "$sweep_out" in *"corpus 2026-12-26-pin-framework-behaviour 0"*|*"corpus 2026-12-26-reliability-contract 0"*) fail "sweep: marks outside the Steps section are not found in the two corpus plans" ;; *) pass "sweep: pin-framework passes and reliability-contract names Step 3 (marks outside Steps found)" ;; esac
else
  echo "SKIP: simulated corpus sweep — no plan corpus"
fi

echo
echo "RESULT: $PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
